import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from seatmux.models import RunResult
from seatmux.operations import register_account
from seatmux.store import Store
from seatmux.web import create_app


@pytest.mark.parametrize("agent", ["cc", "codex"])
def test_single_http_task_selects_account_and_returns_terminal_result(tmp_path, fake_agent, agent):
    home, project = tmp_path / "state", tmp_path / "project"
    project.mkdir()
    store = Store(home)
    account = register_account(store, agent, executable=fake_agent)
    from pathlib import Path
    Path(account.profile).mkdir(parents=True, mode=0o700)
    store.close()
    app = create_app(home, port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.post("/v1/tasks", json={"agent": agent, "prompt": "one request", "cwd": str(project)})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] == "success" and result["response"] == "one request"
        assert result["account"] == account.name and "job" not in result
        failed = client.post("/v1/tasks", json={"agent": agent, "prompt": "FAIL_NATIVE", "cwd": str(project)})
        assert failed.status_code == 502 and failed.json()["native_exit_code"] == 23
    store = Store(home)
    assert store.db.execute("select count(*) from runs").fetchone()[0] == 2
    assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
    assert store.db.execute("select count(*) from quotas").fetchone()[0] == 0
    store.close()


@pytest.mark.parametrize("path,payload", [
    ("/v1/tasks", {"prompt": "secret", "cwd": "/", "account": "cannot-force"}),
    ("/v1/tasks", {"prompt": "secret", "cwd": "/", "timeout": True}),
    ("/v1/chat/completions", {"model": "cc/model", "messages": [{"role": "user", "content": "secret"}]}),
    ("/v1/chat/completions", {"model": "agy/model", "messages": [{"role": "user", "content": "secret"}], "max_tokens": 10}),
])
def test_bad_inputs_rejected_before_dispatch_without_echo(tmp_path, monkeypatch, path, payload):
    from seatmux import gateway

    async def forbidden(*args, **kwargs):
        pytest.fail("Rejected input must not start a task")

    monkeypatch.setattr(gateway, "run_request", forbidden)
    monkeypatch.setattr(gateway, "execute_model", forbidden)
    app = create_app(tmp_path / "state", port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.post(path, json=payload)
        assert response.status_code == 400
        assert "secret" not in response.text
        assert not app.state.jobs.rows


def test_gateway_uses_same_host_origin_and_body_boundary(tmp_path):
    with TestClient(create_app(tmp_path / "state", port=8765), base_url="http://127.0.0.1:8765") as client:
        assert client.post("/v1/tasks", json={}, headers={"Origin": "http://evil.test"}).status_code == 403
        assert client.post("/v1/tasks", content="{}", headers={"content-type": "text/plain"}).status_code == 415
        assert client.post("/v1/tasks", content="{" + "x" * (2 * 1024 * 1024),
                           headers={"content-type": "application/json"}).status_code == 413
        assert client.post("/v1/tasks", content='{"prompt":"hidden",',
                           headers={"content-type": "application/json"}).status_code == 400
        assert client.post("/v1/tasks", json={}, headers={"Host": "evil.test:8765"}).status_code == 403


@pytest.mark.asyncio
async def test_gateway_queue_wait_is_inside_deadline_and_never_dispatches(tmp_path, monkeypatch):
    from seatmux import gateway

    app = create_app(tmp_path / "state", port=8765)
    jobs = app.state.jobs
    jobs.max_running = 1
    occupied = asyncio.Event()

    async def blocker(store):
        occupied.set()
        await asyncio.Event().wait()

    async def forbidden(*args, **kwargs):
        pytest.fail("Expired queued work must not run")

    monkeypatch.setattr(gateway, "run_request", forbidden)
    jobs.start("run", blocker)
    await occupied.wait()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1:8765") as client:
            response = await client.post("/v1/tasks", json={"prompt": "task", "cwd": str(tmp_path), "timeout": .02})
        assert response.status_code == 504
        assert jobs.counts == {"running": 1, "queued": 0}
    finally:
        await jobs.close()


@pytest.mark.asyncio
async def test_disconnected_consumer_cancels_only_owned_job(tmp_path):
    from seatmux.gateway import wait_request
    from seatmux.web import Jobs

    jobs = Jobs(tmp_path / "state")
    cleaned, entered = asyncio.Event(), asyncio.Event()

    async def own(store):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    async def other(store):
        return RunResult("claude", "other", status="success").to_dict()

    class Request:
        async def receive(self):
            await entered.wait()
            return {"type": "http.disconnect"}

    key = jobs.start("run", own)["id"]
    other_key = jobs.start("run", other)["id"]
    with pytest.raises(Exception, match="disconnected"):
        await wait_request(Request(), jobs, key, asyncio.get_running_loop().time() + 1)
    assert cleaned.is_set()
    assert (await jobs.wait(other_key))["status"] == "success"
    await jobs.close()
