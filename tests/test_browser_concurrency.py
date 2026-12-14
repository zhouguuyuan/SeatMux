"""Exercise multitask interaction through a real local service with controlled quota and synthetic CLIs only."""

import asyncio
import os
import signal
import sys
from pathlib import Path

import pytest

from seatmux.models import Account
from seatmux.store import Store

pytestmark = pytest.mark.skipif(
    not os.environ.get("SEATMUX_BROWSER"), reason="Provide local Chromium; no browser download"
)


async def test_concurrent_workspace_progress_polling_and_accessibility(tmp_path):
    from playwright.async_api import async_playwright, expect

    home = tmp_path / "state"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    binary = tmp_path / "synthetic-codex"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys, time\nfrom pathlib import Path\n"
        "if sys.argv[-2:]==['login','status']:\n    print('Logged in using ChatGPT',file=sys.stderr)\n    raise SystemExit(0)\n"
        "name = Path(os.environ['CODEX_HOME']).name\n"
        "cwd = Path.cwd()\n"
        "(cwd / ('started-' + name)).write_text(str(os.getpid()))\n"
        "prompt = sys.stdin.read()\n"
        "while not (cwd / ('release-' + name)).exists(): time.sleep(.03)\n"
        "print(json.dumps({'type': 'item.completed', 'item': "
        "{'type': 'agent_message', 'text': 'Synthetic CLI output: ' + prompt}}))\n"
        "print(json.dumps({'type': 'turn.completed', 'usage': "
        "{'input_tokens': 12, 'output_tokens': 4}}))\n"
    )
    binary.chmod(0o700)
    store = Store(home)
    try:
        for index in range(6):
            name = f"quota{index}"
            store.add_account(Account(
                name, "antigravity", profile=str(home / "profiles" / name),
                label=f"Demo quota account {index + 1}",
            ))
        for index in range(3):
            name = f"code{index}"
            profile = home / 'profiles' / name
            profile.mkdir(parents=True, mode=0o700)
            store.add_account(Account(
                name, "codex", profile=str(profile), executable=str(binary),
                label=f"Demo development account {index + 1}",
            ))
    finally:
        store.close()
    from seatmux.settings import update_settings
    # Use two explicit generation slots to test queueing; quota has a separate budget and does not consume generation slots.
    update_settings(home, {"task_parallelism": 2, "health_interval": 3600})
    # Patches exist only in this isolated subprocess, without application edits or provider connections.
    source = (
        "import asyncio, sys\nfrom pathlib import Path\n"
        "from seatmux import operations\n"
        "from seatmux.models import QuotaSnapshot, QuotaWindow\n"
        "from seatmux.web import serve\n"
        "workspace = Path(sys.argv[2])\n"
        "async def query(spec, account, group, cwd, **kwargs):\n"
        "    (workspace / ('probe-' + account.name)).touch()\n"
        "    while not (workspace / ('release-' + account.name)).exists():\n"
        "        await asyncio.sleep(.03)\n"
        "    return QuotaSnapshot(account.name, group, "
        "(QuotaWindow('5h', .72), QuotaWindow('weekly', .43)), source='synthetic-fixture')\n"
        "operations.query_quota = query\n"
        "try:\n    serve(sys.argv[1], port=0, open_browser=False)\n"
        "except KeyboardInterrupt:\n    pass\n"
    )
    env = dict(os.environ, HOME=str(tmp_path / "user-home"))
    server = await asyncio.create_subprocess_exec(
        sys.executable, "-c", source, str(home), str(workspace),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True, env=env,
    )
    stderr_task = asyncio.create_task(server.stderr.read())
    browser = None
    try:
        line = (await asyncio.wait_for(server.stdout.readline(), 10)).decode()
        assert "http://127.0.0.1:" in line, line
        url = line[line.index("http://127.0.0.1:"):].strip()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=os.environ["SEATMUX_BROWSER"], headless=True,
            )
            context = await browser.new_context(viewport={"width": 1440, "height": 1060})
            await context.grant_permissions(["clipboard-read", "clipboard-write"])
            page = await context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(url)
            await expect(page.locator("#account-count")).to_have_text("9")

            async def navigate(route):
                await page.locator(f'nav a[href="#/{route}"]').click()
                await expect(page.locator(f"#view-{route}")).to_be_visible()

            await navigate('system')
            await expect(page.locator('#setting-task_parallelism')).to_have_value('2')
            await expect(page.locator('#setting-quota_transport')).to_have_value('auto')
            await page.locator('#setting-quota_transport').select_option('cli')
            await page.locator('#setting-task_parallelism').fill('9')
            await page.locator('#settings-form button').click()
            await expect(page.locator('#settings-status')).to_contain_text('Settings saved')
            saved = (await (await page.request.get(url + 'api/settings')).json())['settings']
            assert saved['task_parallelism'] == 9 and saved['quota_transport'] == 'cli'
            await page.locator('#setting-quota_transport').select_option('auto')
            await page.locator('#setting-task_parallelism').fill('2')
            async with page.expect_response(lambda r: '/api/settings' in r.url and r.request.method == 'PATCH'):
                await page.locator('#settings-form button').click()
            # Simulate updated static files with an old running backend; do not send unsupported settings to the old API.
            async def legacy_settings(route):
                if route.request.method != 'GET':
                    await route.continue_()
                    return
                response = await route.fetch()
                data = await response.json()
                data['settings'].pop('quota_transport', None)
                await route.fulfill(response=response, json=data)

            await page.route('**/api/settings', legacy_settings)
            await page.reload()
            await expect(page.locator('#setting-task_parallelism')).to_have_value('2')
            await expect(page.locator('#setting-quota_transport')).to_be_hidden()
            await expect(page.locator('#setting-quota_transport')).to_be_disabled()
            async with page.expect_response(lambda r: '/api/settings' in r.url and r.request.method == 'PATCH') as legacy_saved:
                await page.locator('#settings-form button').click()
            legacy_response = await legacy_saved.value
            assert legacy_response.status == 200
            assert 'quota_transport' not in legacy_response.request.post_data_json
            await page.unroute('**/api/settings', legacy_settings)
            await page.reload()
            await expect(page.locator('#setting-quota_transport')).to_be_visible()
            await expect(page.locator('#setting-quota_transport')).to_have_value('auto')
            await expect(page.locator('#run-agent option')).to_have_count(3)
            assert await page.locator('#run-agent option[value="gemini"]').count() == 0
            await navigate("accounts")
            await page.locator('#account-search').fill('Demo development account 1')
            async with page.expect_response(lambda r: '/api/accounts/code0/verify' in r.url and r.request.method == 'POST'):
                await page.locator('.verify-action').click()
            await expect(page.locator('.verification-note')).to_contain_text('Official OAuth verified')
            await page.locator('.account-check').check()
            async with page.expect_response(lambda r: '/api/accounts/code0/verify' in r.url and r.request.method == 'POST'):
                await page.locator('#batch-verify').click()
            await expect(page.locator('#batch-results')).to_contain_text('Submitted')
            await page.locator('#clear-account-selection').click()
            await page.locator('#account-search').fill('')
            await navigate("quota")
            # The browser no longer owns automatic refresh; refresh manually here, with separate server-periodic-check coverage.
            await page.locator('#refresh-quota-all').click()
            await expect(page.locator('#quota-busy-note')).to_contain_text('0/6')
            jobs = (await (await page.request.get(url + 'api/jobs')).json())['jobs']
            quota_id = next(job['id'] for job in jobs if job['kind'] == 'quota')
            for _ in range(100):
                if len(list(workspace.glob('probe-quota*'))) == 3:
                    break
                await asyncio.sleep(.03)
            assert len(list(workspace.glob('probe-quota*'))) == 3
            await expect(page.locator('#quota-grid')).not_to_contain_text('0%')
            # Navigation and search work while refresh is pending.
            await navigate("accounts")
            await page.locator("#account-search").fill("Demo development")
            await expect(page.locator("#account-grid .account-card")).to_have_count(3)
            await page.locator("#account-search").fill("")
            await navigate("run")
            await page.locator("#run-agent").select_option("codex")
            if not await page.locator('#run-advanced').evaluate('node => node.open'):
                await page.locator('#run-advanced summary').click()
            await page.locator("#run-cwd").fill(str(workspace))
            await page.locator("#run-prompt").fill("HOLD_SYNTHETIC")

            async def submit(account):
                await page.locator("#run-account").select_option(account)
                async with page.expect_response(
                    lambda response: response.url.endswith("/api/runs")
                    and response.request.method == "POST"
                ) as response:
                    await page.locator('#run-form button[type="submit"]').click()
                data = await (await response.value).json()
                assert "job" in data, data
                return data["job"]["id"]

            first, second, queued = await submit("code0"), await submit("code1"), await submit("code2")
            first_card = page.locator(f'[data-job-id="{first}"]')
            second_card = page.locator(f'[data-job-id="{second}"]')
            queued_card = page.locator(f'[data-job-id="{queued}"]')
            await expect(first_card.locator(".job-result")).to_have_text("Running")
            await expect(second_card.locator(".job-result")).to_have_text("Running")
            await expect(queued_card.locator(".job-result")).to_have_text("Queued")
            jobs = (await (await page.request.get(url + 'api/jobs')).json())['jobs']
            assert sum(job['status'] == 'running' for job in jobs) == 3
            assert sum(job['status'] == 'queued' for job in jobs) == 1
            await queued_card.locator(".cancel-job").click()
            await expect(queued_card.locator(".job-result")).to_have_text("Cancelled")
            assert not (workspace / "started-code2").exists()
            await first_card.locator(".cancel-job").click()
            await expect(first_card.locator(".job-result")).to_have_text("Cancelled")
            await expect(second_card.locator(".job-result")).to_have_text("Running")
            pid = int((workspace / "started-code1").read_text())
            assert Path(f"/proc/{pid}").exists()

            # Release the first batch while three items wait; the page must show real intermediate progress.
            for index in range(3):
                (workspace / f"release-quota{index}").touch()
            await navigate('quota')
            await expect(page.locator('#quota-busy-note')).to_contain_text('3/6')
            for index in range(3):
                card = page.locator(f'#quota-grid [data-account="quota{index}"]')
                await expect(card).to_contain_text('72%')
                await expect(card).to_contain_text('43%')
            for index in range(3, 6):
                await expect(page.locator(f'#quota-grid [data-account="quota{index}"]')).not_to_contain_text('72%')
            screenshots = Path(os.environ.get('SEATMUX_SCREENSHOTS', str(tmp_path)))
            screenshots.mkdir(parents=True, exist_ok=True)
            for name in ('quota-partial-synthetic.png', 'ux-quota-progress.png'):
                await page.screenshot(path=str(screenshots / name), full_page=True)
            for index in range(3, 6):
                (workspace / f'release-quota{index}').touch()
            await expect(page.locator('#quota-busy-note')).not_to_be_visible(timeout=10000)
            await expect(page.locator('#quota-grid .quota-value').filter(has_text='72%')).to_have_count(6)
            assert (await (await page.request.get(url + 'api/jobs/' + quota_id)).json())['job']['status'] == 'success'
            await navigate('run')

            # Even when a GET exceeds the polling interval, allow only one in-flight task-summary request.
            active = peak = calls = 0

            async def slow_jobs(route):
                nonlocal active, peak, calls
                active += 1
                peak = max(peak, active)
                calls += 1
                try:
                    response = await route.fetch()
                    await asyncio.sleep(1.1)
                    await route.fulfill(response=response)
                finally:
                    active -= 1

            await page.route("**/api/jobs", slow_jobs)
            await page.locator("#refresh-all").click()
            await page.wait_for_timeout(3500)
            assert calls >= 2 and peak == 1
            await page.unroute_all(behavior="wait")
            # Bodies remain in current memory; search, navigation, and polling must preserve edits.
            await expect(page.locator("#run-prompt")).to_have_value("HOLD_SYNTHETIC")
            (workspace / "release-code1").touch()
            await expect(second_card.locator(".job-result")).to_have_text("Completed", timeout=10000)
            await second_card.locator('.open-reply').click()
            await expect(page.locator('#run-result-body')).to_contain_text('Synthetic CLI output')
            await page.locator('#run-copy').click()
            assert 'HOLD_SYNTHETIC' in await page.evaluate('navigator.clipboard.readText()')
            await page.locator('#run-prompt').fill('Another draft')
            await page.locator('#run-retry').click()
            await expect(page.locator('#run-prompt')).to_have_value('HOLD_SYNTHETIC')
            assert await page.locator('#job-list .job-card').count() == 3
            assert "HOLD_SYNTHETIC" not in await page.evaluate(
                "JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage)])"
            )
            # Documentation screenshots use synthetic demo data; forms omit machine-specific temporary absolute paths.
            await page.locator("#run-cwd").fill("/path/to/your-project")
            await expect(page.locator('#run-cwd-summary')).to_have_text('/path/to/your-project')
            await page.locator('#run-advanced summary').click()
            await page.locator("#run-prompt").fill("Review the project tests and build, then summarize issues to address.")
            await page.locator("#toast-region").evaluate("node => node.replaceChildren()")
            screenshots = Path(os.environ.get("SEATMUX_SCREENSHOTS", str(tmp_path)))
            screenshots.mkdir(parents=True, exist_ok=True)

            async def capture(name):
                await page.evaluate("document.activeElement.blur(); window.scrollTo(0, 0)")
                await page.screenshot(path=str(screenshots / name), full_page=True, animations="disabled")

            await capture("tasks-dark.png")
            await capture("ux-workbench-dark.png")
            await navigate('quota')
            await capture('quota-dark.png')
            await navigate("accounts")
            await capture("accounts-dark.png")
            await navigate('system')
            await capture('system-dark.png')
            await page.locator("#theme-toggle").click()
            await navigate("run")
            await capture("tasks-light.png")
            await capture("ux-workbench-light.png")
            await navigate("history")
            await expect(page.locator("#history-table-body tr")).to_have_count(2)
            await page.set_viewport_size({"width": 390, "height": 844})
            await expect(page.locator("#sidebar-open")).to_have_attribute("aria-expanded", "false")
            await page.locator("#sidebar-open").click()
            await expect(page.locator("#sidebar-open")).to_have_attribute("aria-expanded", "true")
            await page.keyboard.press("Escape")
            await expect(page.locator("#sidebar-open")).to_be_focused()
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            await page.screenshot(path=str(screenshots / "history-mobile.png"), full_page=True, animations="disabled")
            await page.locator("#sidebar-open").click()
            await navigate("run")
            await capture("ux-mobile.png")
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, errors
            await browser.close()
            browser = None
    finally:
        if browser is not None:
            await browser.close()
        if server.returncode is None:
            server.send_signal(signal.SIGINT)
            try:
                await asyncio.wait_for(server.wait(), 10)
            except TimeoutError:
                os.killpg(server.pid, signal.SIGKILL)
                await server.wait()
        stderr = (await stderr_task).decode(errors="replace")
        assert not stderr, stderr
        store = Store(home)
        try:
            assert not store.inflight()
        finally:
            store.close()
