"""Regressions for lost authentication responses and duplicate terminal requests, without real providers."""

import asyncio
import sys

import pytest
from fastapi.testclient import TestClient

from seatmux.models import Account
from seatmux.store import Store
from seatmux.web import Jobs, create_app, open_login


def test_browser_login_can_be_recovered_without_another_process(tmp_path):
    home = tmp_path / "state"
    binary = tmp_path / "fake-codex"
    binary.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    binary.chmod(0o700)
    account = Account("recovery", "codex", profile=str(home / "profiles" / "recovery"),
                      executable=str(binary))
    store = Store(home)
    try:
        store.add_account(account)
    finally:
        store.close()
    app = create_app(home, port=8765)
    endpoint = "/api/accounts/recovery/login"
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get(endpoint).json() == {"session": None}
        first = client.post(endpoint, json={}).json()["session"]
        recovered = client.get(endpoint).json()["session"]
        repeated = client.post(endpoint, json={}).json()["session"]
        assert first["id"] == recovered["id"] == repeated["id"]
        assert len(app.state.logins.tasks) == 1
        store = Store(home)
        try:
            assert store.inflight() == {"recovery": 1}
        finally:
            store.close()
        assert client.post(endpoint, json={"mode": "terminal"}).status_code == 409
        assert client.post(f"/api/logins/{first['id']}/cancel", json={}).status_code == 200
        assert client.get(endpoint).json() == {"session": None}
        next_session = client.post(endpoint, json={}).json()["session"]
        assert next_session["id"] != first["id"]
        assert client.post(f"/api/logins/{next_session['id']}/cancel", json={}).status_code == 200
        assert client.get("/api/accounts/missing/login").status_code == 404
        store = Store(home)
        try:
            _, lease = store.reserve("codex", "auth", "recovery")
            assert client.get(endpoint).json() == {"session": None}
            assert client.post(endpoint, json={}).status_code == 409
            store.release(lease)
        finally:
            store.close()


@pytest.mark.asyncio
async def test_terminal_launcher_is_deduplicated_even_during_startup(tmp_path, monkeypatch):
    import seatmux.web as module

    monkeypatch.setenv("DISPLAY", ":synthetic")
    monkeypatch.setattr(module.shutil, "which", lambda _: "/usr/bin/xdg-terminal-exec")
    monkeypatch.setattr(module, "resolve_executable", lambda *args: "/usr/bin/true")
    launched = []

    class Process:
        code = None

        def __init__(self, *args, **kwargs):
            launched.append(self)

        def poll(self):
            return self.code

    monkeypatch.setattr(module.subprocess, "Popen", Process)
    jobs = Jobs(tmp_path / "state")
    account = Account("terminal", "codex", profile=str(tmp_path / "profile"))
    first_task = asyncio.create_task(open_login(jobs.home, account, jobs))
    await asyncio.sleep(0)
    repeated = await open_login(jobs.home, account, jobs)
    first = await first_task
    assert repeated == first
    assert first["status"] == "terminal_requested"
    assert len(launched) == 1
    launched[0].code = 1
    third = await open_login(jobs.home, account, jobs)
    assert third["status"] == "terminal_requested"
    assert len(launched) == 2
