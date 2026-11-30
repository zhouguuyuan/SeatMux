"""本机API验收，只使用临时状态和自建fake，不登录真实厂商账号。"""

import time

import pytest
from fastapi.testclient import TestClient

from seatmux.models import Account
from seatmux.store import Store
from seatmux.web import create_app

TOKEN = "synthetic-local-test-token"


@pytest.fixture
def web(tmp_path):
    home = tmp_path / "state"
    app = create_app(home, token=TOKEN, port=8765)
    with TestClient(
        app, base_url="http://127.0.0.1:8765", headers={"X-SeatMux-Token": TOKEN}
    ) as client:
        yield client, home, app


def wait_job(client, key):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = client.get(f"/api/jobs/{key}").json()["job"]
        if result["status"] != "running":
            return result
        time.sleep(0.02)
    raise AssertionError("本地fake任务未在5秒内完成")


def test_api_is_authenticated_and_origin_host_checked(web):
    client, _, _ = web
    assert client.get("/api/accounts", headers={"X-SeatMux-Token": "wrong"}).status_code == 401
    assert client.get("/api/accounts", headers={"Host": "attacker.invalid:8765"}).status_code == 403
    assert (
        client.get("/api/accounts", headers={"Origin": "https://attacker.invalid"}).status_code
        == 403
    )
    assert client.get("/api/accounts", headers={"X-SeatMux-Token": ""}).status_code == 401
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
            "/api/accounts", json={"agent": "codex", "label": f"工作账号 {index}"}
        )
        assert response.status_code == 201, response.text
        names.append(response.json()["account"]["name"])
    assert len(set(names)) == 7
    assert len(client.get("/api/accounts").json()["accounts"]) == 7
    selected = names[-1]
    before = client.get("/api/accounts").json()["accounts"][-1]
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
    response = client.post("/api/accounts", json={"agent": "gemini", "label": "独立"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "auth_isolation_unavailable"
    assert client.get("/api/accounts").json()["accounts"] == []
    assert (
        client.post("/api/accounts", json={"agent": "gemini", "mode": "current"}).status_code == 201
    )
    assert (
        client.post("/api/accounts", json={"agent": "gemini", "mode": "current"}).status_code == 409
    )


def test_static_serving_does_not_expose_state(web):
    client, _, _ = web
    html = client.get("/")
    assert html.status_code == 200 and "添加账号" in html.text
    assert client.get("/app.js").status_code == 200
    assert client.get("/style.css").status_code == 200
    assert client.get("/state.sqlite3").status_code == 404
    assert client.get("/..%2Fstate.sqlite3").status_code == 404


def test_login_opens_only_fixed_official_cli_argv_and_never_marks_authenticated(web, monkeypatch):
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
    account = client.post("/api/accounts", json={"agent": "codex", "label": "不进入shell"}).json()[
        "account"
    ]
    endpoint = f"/api/accounts/{account['name']}/login"
    assert client.post(endpoint, json={"oauth_code": "not-accepted"}).status_code == 422
    assert seen == []
    response = client.post(endpoint, json={}).json()
    assert response["status"] == "terminal_requested"
    assert seen[0][0][-3:] == ["accounts", "login", account["name"]]
    assert seen[0][1].get("shell", False) is False
    assert "认证已成功" in response["message"]  # 消息必须明确“不表示认证已成功”。
    row = client.get("/api/accounts").json()["accounts"][0]
    assert row["identity"] == "unverified"
    assert not app.state.jobs.rows


def test_quota_run_and_full_result_use_shared_operations(web, fake_agent, tmp_path):
    client, home, _ = web
    store = Store(home)
    store.add_account(Account("fixture", "antigravity", executable=fake_agent, mode="current"))
    store.close()
    response = client.post(
        "/api/quota/refresh", json={"agent": "agy", "account": "fixture", "group": "gemini"}
    )
    assert response.status_code == 202, response.text
    job = wait_job(client, response.json()["job"]["id"])
    assert job["status"] == "success" and job["result"]["snapshots"][0]["available"]
    response = client.post(
        "/api/runs",
        json={
            "agent": "agy",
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
    binary = tmp_path / "slow-fake"
    marker = tmp_path / "started"
    binary.write_text(
        f"#!/usr/bin/python3\nimport time\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\ntime.sleep(30)\n"
    )
    binary.chmod(0o700)
    with StoreContext(home) as store:
        store.add_account(Account("slow", "antigravity", executable=str(binary), mode="current"))
    endpoint = "/api/runs" if kind == "run" else "/api/quota/refresh"
    payload = {"agent": "agy", "account": "slow"}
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
    # 第二次让lifespan负责取消；这里单独关闭TestClient上下文以验证真实退出路径。
    marker.unlink()
    client.post(endpoint, json=payload)
    deadline = time.monotonic() + 3
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.exists()
    client.__exit__(None, None, None)
    with StoreContext(home) as store:
        assert not store.inflight()
