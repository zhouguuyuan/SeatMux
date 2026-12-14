"""Browser recovery regression uses local static assets and a synthetic API, never providers or real accounts."""

import asyncio
import functools
import os
import threading
from collections import Counter
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import pytest_asyncio

pytestmark = pytest.mark.skipif(
    not os.environ.get("SEATMUX_BROWSER"), reason="Provide existing Chromium; no automatic download"
)


@pytest.fixture
def static_url():
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    root = Path(__file__).parents[1] / "src" / "seatmux" / "static"
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(root))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive()


class Api:
    def __init__(self):
        self.calls = Counter()
        self.jobs = []
        self.details = {}
        self.handlers = {}
        self.submissions = []

    async def route(self, route):
        path = urlsplit(route.request.url).path
        self.calls[path] += 1
        handler = self.handlers.get(path)
        if handler:
            await handler(route)
            return
        if path == "/api/agents":
            data = {"agents": [{"name": "codex", "managed_supported": True,
                                "profile_isolation": "managed", "quota_supported": False}]}
        elif path == "/api/accounts":
            data = {"accounts": [{"name": "fixture", "agent": "codex", "enabled": True,
                                  "mode": "managed", "label": "Synthetic account"}]}
        elif path == "/api/context":
            data = {"cwd": "/synthetic/workspace", "default_models": {"codex": "default-test"}}
        elif path == "/api/jobs":
            data = {"jobs": self.jobs, "counts": {"running": 0, "queued": 0}}
        elif path.startswith("/api/jobs/"):
            job = self.details.get(path.removeprefix("/api/jobs/"))
            if job is None:
                await route.fulfill(status=404, json={"error": {"code": "not_found", "message": "Task not found"}})
                return
            data = {"job": job}
        else:
            data = {}
        await route.fulfill(json=data)

    @staticmethod
    def job(key="fast", status="success", response=None):
        job = {"id": key, "kind": "run", "agent": "codex", "account": "fixture",
               "created_at": 1700000000, "status": status}
        if response is not None:
            job["result"] = {"status": status, "response": response, "native_exit_code": 0}
        return job

    async def accept(self, route):
        self.submissions.append(route.request.post_data_json)
        job = self.jobs[0]
        await route.fulfill(json={"job": job})


@pytest_asyncio.fixture
async def ui(static_url):
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.environ["SEATMUX_BROWSER"], headless=True
        )
        page = await browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        api = Api()
        await page.route("**/api/**", api.route)
        try:
            yield page, api, static_url
        finally:
            await browser.close()
            assert not errors, errors


async def refresh(page):
    async with page.expect_response(lambda r: urlsplit(r.url).path == "/api/jobs"):
        await page.locator("#refresh-all").click()


async def send(page, prompt="Synthetic input"):
    from playwright.async_api import expect

    await expect(page.locator("#run-agent")).to_have_value("codex")
    await page.locator("#run-prompt").fill(prompt)
    async with page.expect_response(lambda r: urlsplit(r.url).path == "/api/runs"):
        await page.locator('#run-form button[type="submit"]').click()


async def test_initial_failure_recovers_without_reload_or_overwriting_edits(ui):
    from playwright.async_api import expect

    page, api, url = ui
    recovering = False

    async def initial_failure(route):
        if not recovering:
            await route.abort("failed")
        else:
            path = urlsplit(route.request.url).path
            handler = api.handlers.pop(path)
            try:
                await api.route(route)
            finally:
                api.handlers[path] = handler

    for path in ("/api/agents", "/api/accounts", "/api/context"):
        api.handlers[path] = initial_failure
    await page.goto(url)
    await expect(page.locator("#connection-label")).to_contain_text("connect")
    await page.locator("#run-advanced").evaluate("node => node.open = true")
    await page.locator("#run-cwd").fill("/my/new-workspace")
    await page.locator("#run-model").fill("my-new-model")
    await page.locator("#run-prompt").fill("Recovery must preserve input")
    recovering = True
    # Trigger only the existing background observation path, without full refresh or reload.
    await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    await expect(page.locator("#run-agent")).to_have_value("codex")
    await expect(page.locator("#run-account option[value=fixture]")).to_have_count(1)
    await expect(page.locator("#connection-label")).to_have_text("Connected locally")
    await expect(page.locator("#run-cwd")).to_have_value("/my/new-workspace")
    await expect(page.locator("#run-model")).to_have_value("my-new-model")
    await expect(page.locator("#run-prompt")).to_have_value("Recovery must preserve input")
    before = api.calls["/api/context"]
    await refresh(page)
    await expect(page.locator("#connection-label")).to_have_text("Connected locally")
    assert api.calls["/api/context"] == before


@pytest.mark.parametrize("inline", [False, True])
async def test_fast_terminal_job_retries_detail_then_stops_reading(ui, inline):
    from playwright.async_api import expect

    page, api, url = ui
    api.handlers["/api/runs"] = api.accept
    await page.goto(url)
    api.jobs = [api.job()]
    api.details["fast"] = api.job(response="Instantly completed reply")
    if inline:
        api.jobs = [api.details["fast"]]

    async def fail_once(route):
        api.handlers.pop("/api/jobs/fast")
        await route.abort("failed")

    if not inline:
        api.handlers["/api/jobs/fast"] = fail_once
    await send(page)
    await expect(page.locator("#run-result-body")).to_have_text("Instantly completed reply", timeout=10000)
    await expect(page.locator("#run-copy")).to_be_visible()
    before = api.calls["/api/jobs/fast"]
    await refresh(page)
    await refresh(page)
    assert api.calls["/api/jobs/fast"] == before
    assert len(api.submissions) == 1


async def test_selected_job_tracks_queue_running_and_disappearance(ui):
    from playwright.async_api import expect

    page, api, url = ui
    api.handlers["/api/runs"] = api.accept
    await page.goto(url)
    api.jobs = [api.job(status="queued")]
    api.details["fast"] = api.jobs[0]
    await send(page)
    await expect(page.locator("#run-result-status")).to_have_text("Queued")
    api.jobs = [api.job(status="running")]
    api.details["fast"] = api.jobs[0]
    await refresh(page)
    await expect(page.locator("#run-result-status")).to_have_text("Running")
    api.jobs = []
    api.details.clear()
    await refresh(page)
    await expect(page.locator("#run-stop")).not_to_be_visible()
    await expect(page.locator("#run-result-body")).to_contain_text("unavailable")
    await expect(page.locator("#run-prompt")).to_have_value("Synthetic input")


async def test_late_detail_cannot_overwrite_new_submission(ui):
    from playwright.async_api import expect

    page, api, url = ui
    old = api.job("old", response="Old reply must not overwrite")
    api.jobs = [api.job("old")]
    api.details["old"] = old
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(route):
        started.set()
        await release.wait()
        await route.fulfill(json={"job": old})

    api.handlers["/api/jobs/old"] = delayed
    api.handlers["/api/runs"] = api.accept
    await page.goto(url)
    await page.locator(".open-reply").click()
    await asyncio.wait_for(started.wait(), 3)
    api.jobs = [api.job("new", status="queued"), api.job("old")]
    api.details["new"] = api.jobs[0]
    await send(page, "New input")
    await expect(page.locator("#run-result-status")).to_have_text("Queued")
    async with page.expect_response(lambda r: urlsplit(r.url).path == "/api/jobs/old") as late:
        release.set()
    await (await late.value).finished()
    # After the old read finishes during a same-page refresh, the panel must still belong to the new request.
    await refresh(page)
    await expect(page.locator("#run-result-body")).not_to_contain_text("Old reply must not overwrite")
    await expect(page.locator("#run-result-status")).to_have_text("Queued")
    await expect(page.locator("#run-prompt")).to_have_value("New input")


@pytest.mark.parametrize("failure", ["network", "invalid_json", "server_error", "missing_job"])
async def test_uncertain_submission_is_not_replayed(ui, failure):
    from playwright.async_api import expect

    page, api, url = ui

    async def uncertain(route):
        api.submissions.append(route.request.post_data_json)
        if failure == "network":
            await route.abort("failed")
        elif failure == "invalid_json":
            await route.fulfill(content_type="application/json", body="not json")
        elif failure == "server_error":
            await route.fulfill(status=503, json={"error": {"code": "unavailable", "message": "Temporarily unavailable"}})
        else:
            await route.fulfill(json={})

    api.handlers["/api/runs"] = uncertain
    await page.goto(url)
    await expect(page.locator("#run-agent")).to_have_value("codex")
    await page.locator("#run-prompt").fill("Input that must not be replayed automatically")
    await page.locator('#run-form button[type="submit"]').click()
    await expect(page.locator("#run-result-title")).to_have_text("Submission unconfirmed")
    await expect(page.locator("#run-result-meta")).to_contain_text("resending may execute the task twice")
    await expect(page.locator("#run-prompt")).to_have_value("Input that must not be replayed automatically")
    await expect(page.locator("#run-stop")).not_to_be_visible()
    await refresh(page)
    assert len(api.submissions) == 1
    # Explicit input rejection still allows editing without restoring stale input.
    async def rejected(route):
        await route.fulfill(status=400, json={"error": {"code": "bad_input", "message": "Synthetic input rejected"}})

    api.handlers["/api/runs"] = rejected
    await send(page, "Explicitly rejected input")
    await expect(page.locator("#run-result-title")).to_have_text("Submission failed")
    await page.locator("#run-prompt").fill("Temporary edit")
    await page.locator("#run-retry").click()
    await expect(page.locator("#run-prompt")).to_have_value("Explicitly rejected input")
    assert await page.evaluate("Object.keys(localStorage).every(k => !k.includes('draft'))")
