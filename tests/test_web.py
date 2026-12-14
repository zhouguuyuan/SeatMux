"""Local API acceptance uses temporary state and synthetic CLIs, without real provider sign-in."""

import time

import pytest
from fastapi.testclient import TestClient

from seatmux.adapters.registry import AGENTS
from seatmux.models import Account
from seatmux.store import Store
from seatmux.web import create_app


@pytest.fixture
def web(tmp_path, monkeypatch):
    import seatmux.adapters.agy_isolation as isolation
    monkeypatch.setattr(isolation, 'available', lambda: True)
    monkeypatch.setattr(isolation, 'prepare_agy_launch', lambda a, argv, **kw: (argv, {}, str(tmp_path)))
    home = tmp_path / "state"
    app = create_app(home, port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client, home, app


def wait_job(client, key):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = client.get(f"/api/jobs/{key}").json()["job"]
        if result["status"] not in {"running", "queued"}:
            return result
        time.sleep(0.02)
    raise AssertionError("Local fake task did not finish within five seconds")


def test_api_needs_no_token_but_origin_host_and_browser_boundary_are_checked(web):
    client, _, _ = web
    assert client.get("/api/accounts").status_code == 200
    assert client.get("/api/accounts", headers={"X-SeatMux-Token": "obsolete"}).status_code == 200
    assert client.get("/api/accounts", headers={"Host": "attacker.invalid:8765"}).status_code == 403
    assert (
        client.get("/api/accounts", headers={"Origin": "https://attacker.invalid"}).status_code
        == 403
    )
    for site in ("cross-site", "same-site"):
        assert client.post(
            "/api/accounts", json={"agent": "codex"}, headers={"Sec-Fetch-Site": site}
        ).status_code == 403
    assert client.get(
        "/api/accounts", headers={"Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"}
    ).status_code == 200
    assert client.get(
        "/api/accounts", headers={"Host": "localhost:8765", "Origin": "http://localhost:8765"}
    ).status_code == 200
    assert client.get(
        "/api/accounts", headers={"Host": "localhost:8765", "Origin": "http://127.0.0.1:8765"}
    ).status_code == 403
    assert client.get("/api/health").json()["app"] == "seatmux"
    response = client.get("/api/accounts")
    assert response.status_code == 200 and response.json() == {"accounts": []}
    assert response.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert (
        client.post(
            "/api/accounts", content="{}", headers={"Content-Type": "text/plain"}
        ).status_code
        == 415
    )
    assert (
        client.post(
            "/api/accounts", json={"agent": "codex", "password": "must-not-be-accepted"}
        ).status_code
        == 422
    )


def test_dynamic_crud_more_than_five_accounts_and_no_credentials_delete(web):
    client, home, _ = web
    names = []
    for index in range(7):
        response = client.post(
            "/api/accounts", json={"agent": "codex", "label": f"Work account {index}"}
        )
        assert response.status_code == 201, response.text
        names.append(response.json()["account"]["name"])
    assert len(set(names)) == 7
    assert len(client.get("/api/accounts").json()["accounts"]) == 7
    selected = names[-1]
    before = client.get("/api/accounts").json()["accounts"][-1]
    # Deliberate Unicode payload: account labels must round-trip without HTML execution.
    response = client.patch(
        f"/api/accounts/{selected}", json={"label": "中文名称 <img onerror=alert(1)>"}
    )
    assert response.status_code == 200
    assert response.json()["account"]["name"] == selected
    assert response.json()["account"]["profile"] == str(home / "profiles" / selected)
    assert (
        client.patch(f"/api/accounts/{selected}", json={"enabled": False}).json()["account"][
            "enabled"
        ]
        is False
    )
    profile = home / "profiles" / selected
    profile.mkdir(parents=True)
    marker = profile / "synthetic-not-oauth"
    marker.write_text("preserve")
    assert (
        client.request("DELETE", f"/api/accounts/{selected}", json={"confirmed": False}).status_code
        == 400
    )
    response = client.request("DELETE", f"/api/accounts/{selected}", json={"confirmed": True})
    assert response.json()["credentials_preserved"] is True
    assert marker.read_text() == "preserve"
    assert len(client.get("/api/accounts").json()["accounts"]) == 6
    assert before["identity"] == "unverified"


def test_unsupported_isolation_never_becomes_current_silently(web):
    client, _, _ = web
    response = client.post("/api/accounts", json={"agent": "gemini", "label": "Isolated"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unknown_agent"
    assert client.get("/api/accounts").json()["accounts"] == []
    assert (
        client.post("/api/accounts", json={"agent": "gemini", "mode": "current"}).status_code == 400
    )
    assert (
        client.post("/api/accounts", json={"agent": "cc", "mode": "current"}).status_code == 400
    )
    assert (
        client.post("/api/accounts", json={"agent": "cc", "mode": "managed"}).status_code == 201
    )


def test_static_serving_does_not_expose_state(web):
    client, _, _ = web
    html = client.get("/")
    assert html.status_code == 200 and "Connect account" in html.text
    assert client.get("/app.js").status_code == 200
    assert client.get("/style.css").status_code == 200
    assert client.get("/state.sqlite3").status_code == 404
    assert client.get("/..%2Fstate.sqlite3").status_code == 404


@pytest.mark.parametrize("agent", [name for name in AGENTS if name != "antigravity"])
def test_login_opens_only_fixed_official_cli_argv_and_never_marks_authenticated(
    web, monkeypatch, agent
):
    client, _, app = web
    import seatmux.web as module

    monkeypatch.setenv("DISPLAY", ":synthetic")
    monkeypatch.setattr(module.shutil, "which", lambda _: "/usr/bin/xdg-terminal-exec")
    monkeypatch.setattr(module, "resolve_executable", lambda *a: "/usr/bin/true")
    seen = []

    class Process:
        def __init__(self, argv, **kwargs):
            seen.append((argv, kwargs))

        def poll(self):
            return 0

    monkeypatch.setattr(module.subprocess, "Popen", Process)
    spec = AGENTS[agent]
    account = client.post(
        "/api/accounts",
        json={
            "agent": agent,
            "mode": "managed" if spec.profile_supported else "current",
            "label": "Never enters a shell",
        },
    ).json()["account"]
    endpoint = f"/api/accounts/{account['name']}/login"
    for field in ("oauth_code", "password", "token", "api_key"):
        assert client.post(endpoint, json={field: "not-accepted"}).status_code == 422
    assert seen == []
    response = client.post(endpoint, json={"mode": "terminal"}).json()
    assert response["status"] == "terminal_requested"
    assert response["login_hint"] == spec.login_hint and response["login_hint"]
    assert response["login_url"] == spec.login_url and response["login_url"].startswith("https://")
    assert seen[0][0][-3:] == ["accounts", "login", account["name"]]
    assert seen[0][1].get("shell", False) is False
    assert "successful authentication" in response["message"]  # The message must explicitly disclaim successful authentication.
    row = client.get("/api/accounts").json()["accounts"][0]
    assert row["identity"] == "unverified"
    assert not app.state.jobs.rows


@pytest.mark.parametrize("agent", [name for name in AGENTS if name != "antigravity"])
def test_login_without_desktop_returns_same_command_and_provider_steps(web, monkeypatch, agent):
    import shlex

    import seatmux.web as module

    client, home, _ = web
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(module, "resolve_executable", lambda *a: "/usr/bin/true")

    def forbidden(*args, **kwargs):
        raise AssertionError("Without a desktop, do not start sign-in processes or browsers")

    monkeypatch.setattr(module.subprocess, "Popen", forbidden)
    account = client.post("/api/accounts", json={"agent": agent, "mode": "managed"}).json()[
        "account"
    ]
    response = client.post(f"/api/accounts/{account['name']}/login", json={"mode": "terminal"})
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "terminal_unavailable"
    assert result["login_hint"] == AGENTS[agent].login_hint
    assert result["login_url"] == AGENTS[agent].login_url
    assert shlex.split(result["command"]) == module.login_command(
        home, Account(account["name"], agent, profile=account['profile'])
    )
    assert "does not prove successful authentication" in result["message"]


def test_quota_run_and_full_result_use_shared_operations(web, fake_agent, tmp_path):
    client, home, _ = web
    # This case exercises the synthetic CLI and shared operations without fabricating official HTTP credentials.
    assert client.patch('/api/settings', json={'quota_transport': 'cli'}).status_code == 200
    store = Store(home)
    from seatmux.adapters.agy_isolation import validate_profile
    from seatmux.operations import register_account
    for agent, name in (('agy', 'quota'), ('cc', 'fixture')):
        account = register_account(store, agent, name=name, executable=fake_agent)
        validate_profile(account, home, create=True)
    store.close()
    response = client.post(
        "/api/quota/refresh", json={"agent": "agy", "account": "quota", "group": "gemini"}
    )
    assert response.status_code == 202, response.text
    job = wait_job(client, response.json()["job"]["id"])
    assert job["status"] == "success" and job["result"]["snapshots"][0]["available"]
    response = client.post(
        "/api/runs",
        json={
            "agent": "cc",
            "account": "fixture",
            "prompt": "synthetic result",
            "cwd": str(tmp_path),
            "timeout": 2.0,
        },
    )
    assert response.status_code == 202, response.text
    job = wait_job(client, response.json()["job"]["id"])
    assert job["result"]["response"] == "synthetic result"
    assert job["status"] == "success"
    assert all("result" not in entry for entry in client.get("/api/jobs").json()["jobs"])
    with StoreContext(home) as store:
        assert not store.inflight()


class StoreContext:
    def __init__(self, home):
        self.store = Store(home)

    def __enter__(self):
        return self.store

    def __exit__(self, *args):
        self.store.close()


@pytest.mark.parametrize("kind", ["run", "quota"])
def test_cancel_and_server_shutdown_release_leases(web, tmp_path, kind):
    client, home, _ = web
    if kind == 'quota':
        assert client.patch('/api/settings', json={'quota_transport': 'cli'}).status_code == 200
    binary = tmp_path / "slow-fake"
    marker = tmp_path / "started"
    binary.write_text(
        f"#!/usr/bin/python3\nimport time\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\ntime.sleep(30)\n"
    )
    binary.chmod(0o700)
    agent = 'claude' if kind == 'run' else 'antigravity'
    with StoreContext(home) as store:
        from seatmux.adapters.agy_isolation import validate_profile
        from seatmux.operations import register_account
        account = register_account(store, agent, name='slow', executable=str(binary))
        validate_profile(account, home, create=True)
    endpoint = "/api/runs" if kind == "run" else "/api/quota/refresh"
    payload = {"agent": agent, "account": "slow"}
    payload.update(
        {"prompt": "synthetic", "cwd": str(tmp_path), "timeout": 10.0}
        if kind == "run"
        else {"group": "gemini"}
    )
    response = client.post(endpoint, json=payload)
    key = response.json()["job"]["id"]
    deadline = time.monotonic() + 3
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.exists()
    assert (
        client.request("DELETE", "/api/accounts/slow", json={"confirmed": True}).status_code == 409
    )
    response = client.post(f"/api/jobs/{key}/cancel", json={})
    assert response.json()["job"]["status"] == "cancelled"
    with StoreContext(home) as store:
        assert not store.inflight()
    # Let lifespan own the second cancellation; close TestClient separately to exercise actual shutdown.
    marker.unlink()
    client.post(endpoint, json=payload)
    deadline = time.monotonic() + 3
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.exists()
    client.__exit__(None, None, None)
    with StoreContext(home) as store:
        assert not store.inflight()


def test_auto_quota_refresh_only_stale_and_manual_forces_refresh(web, monkeypatch):
    from seatmux import operations
    from seatmux.models import QuotaSnapshot, QuotaWindow

    client, home, _ = web
    accounts = [client.post("/api/accounts", json={"agent": "agy", "label": label}).json()["account"]
                for label in ("Zero quota", "Recent failure", "Expired", "Not queried", "Disabled")]
    names = [row["name"] for row in accounts]
    with StoreContext(home) as store:
        store.save_quota(QuotaSnapshot(names[0], "gemini", (QuotaWindow("weekly", 0),)))
        store.save_quota(QuotaSnapshot(names[1], "gemini", error="auth_required"))
        store.save_quota(QuotaSnapshot(names[2], "gemini", observed_at=time.time() - 121,
                                      error="quota_unavailable"))
        store.set_enabled(names[4], False)
    called = []

    async def query(spec, account, group, cwd, **kwargs):
        called.append(account.name)
        return QuotaSnapshot(account.name, group, (QuotaWindow("weekly", 0.75),))

    monkeypatch.setattr(operations, "query_quota", query)
    payload = {"agent": "agy", "group": "gemini", "only_stale": True}
    response = client.post("/api/quota/refresh", json=payload)
    job = wait_job(client, response.json()["job"]["id"])
    assert job["status"] == "success"
    assert set(called) == {names[2], names[3]}
    assert all(row["fresh"] for row in job["result"]["snapshots"])
    # When all entries are fresh, an empty collection must not mean refresh all.
    again = client.post("/api/quota/refresh", json=payload)
    assert wait_job(client, again.json()["job"]["id"])["result"]["snapshots"] == []
    assert len(called) == 2
    manual = client.post("/api/quota/refresh", json={"agent": "agy", "group": "gemini"})
    assert wait_job(client, manual.json()["job"]["id"])["status"] == "success"
    assert set(called[2:]) == set(names[:4])
    with StoreContext(home) as store:
        assert not store.inflight()


def test_accounts_expose_unknown_and_error_cache_freshness_truthfully(web):
    from seatmux.models import QuotaSnapshot

    client, home, _ = web
    account = client.post("/api/accounts", json={"agent": "agy"}).json()["account"]
    quota = client.get("/api/accounts").json()["accounts"][0]["quotas"][0]
    assert quota["error"] == "not_measured" and quota["fresh"] is False
    assert quota["available"] is False and quota["observed_at"] == 0
    with StoreContext(home) as store:
        store.save_quota(QuotaSnapshot(account["name"], "gemini", error="auth_required"))
    quota = client.get("/api/accounts").json()["accounts"][0]["quotas"][0]
    assert quota["fresh"] is True and quota["available"] is False


def test_context_offers_safe_default_workspace_and_no_credentials(web, tmp_path, monkeypatch):
    from pathlib import Path

    client, home, _ = web
    workspace = tmp_path / "project"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    context = client.get("/api/context").json()
    assert context == {"cwd": str(workspace),
                       "default_models": {"antigravity": "gemini-4-hydrogen-medium"}}
    for unsafe in (Path("/"), Path.home(), home, home.parent):
        monkeypatch.chdir(unsafe)
        assert client.get("/api/context").json()["cwd"] is None
