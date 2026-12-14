"""History and system APIs use temporary databases, never real accounts or credentials."""

import json

import pytest
from fastapi.testclient import TestClient

from seatmux.models import Account, RunResult, SeatMuxError
from seatmux.store import Store
from seatmux.web import create_app

FIELDS = {"account", "agent", "model", "status", "native_exit_code", "duration", "finished"}


def seed(store):
    for index in range(25):
        store.db.execute(
            "INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)",
            (
                f"synthetic-{index:02d}",
                f"account-{index % 3}",
                "antigravity" if index % 2 else "codex",
                "synthetic-model",
                "error" if index % 3 == 0 else "success",
                1 if index % 3 == 0 else 0,
                0.5,
                1000 + index // 2,
            ),
        )


def test_history_stable_pagination_filters_and_no_body(tmp_path):
    store = Store(tmp_path / "state")
    try:
        assert store.run_history() == {"runs": [], "total": 0, "page": 1, "page_size": 20}
        seed(store)
        first = store.run_history(page_size=6)
        second = store.run_history(page=2, page_size=6)
        assert first["total"] == 25 and len(first["runs"]) == 6
        assert first["runs"][0]["finished"] == 1012
        assert first["runs"] == store.run_history(page_size=6)["runs"]
        assert first["runs"][-1] != second["runs"][0]
        filtered = store.run_history(agent="antigravity", account="account-0", status="error")
        assert filtered["total"] == 4
        assert all(set(row) == FIELDS for row in filtered["runs"])
        assert store.run_history(account="' OR 1=1 --")["total"] == 0
        assert store.run_history(page=100)["runs"] == []
    finally:
        store.close()


@pytest.mark.parametrize(
    "kwargs",
    [{"page": 0}, {"page": True}, {"page_size": 101}, {"page_size": -1}, {"page": 1_000_001}],
)
def test_history_bounds(tmp_path, kwargs):
    store = Store(tmp_path)
    try:
        with pytest.raises(SeatMuxError, match="page"):
            store.run_history(**kwargs)
    finally:
        store.close()


def test_history_retains_summary_after_account_removal_not_response(tmp_path):
    store = Store(tmp_path)
    try:
        store.add_account(Account("one", "codex", profile=str(tmp_path / 'profiles' / 'one')))
        _, lease = store.reserve("codex", "default", "one")
        store.release(
            lease, RunResult("codex", "one", status="success", response="PRIVATE_BODY_SENTINEL")
        )
        store.remove_account("one")
        row = store.run_history()["runs"][0]
        assert row["account"] == "one" and set(row) == FIELDS
        assert "PRIVATE_BODY_SENTINEL" not in "\n".join(store.db.iterdump())
    finally:
        store.close()


def test_history_and_system_api_are_loopback_bounded_and_minimal(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://demo:synthetic-proxy-secret@proxy.invalid:7890/private")
    home = tmp_path / "state"
    store = Store(home)
    seed(store)
    store.close()
    app = create_app(home, port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        for endpoint in ("/api/history", "/api/system"):
            assert client.get(endpoint).status_code == 200
            assert (
                client.get(endpoint, headers={"Origin": "https://other.invalid"}).status_code == 403
            )
        result = client.get("/api/history", params={"agent": "agy", "page_size": 3}).json()
        assert result["total"] == 12 and len(result["runs"]) == 3
        assert all(row["agent"] == "antigravity" and set(row) == FIELDS for row in result["runs"])
        assert (
            client.get("/api/history", params={"account": "deleted-account"}).json()["total"] == 0
        )
        for params in (
            {"page": 0},
            {"page_size": 101},
            {"page": "no"},
            {"page": "1.5"},
            {"status": "bogus"},
            {"account": "x" * 65},
        ):
            assert client.get("/api/history", params=params).status_code == 422
        system = client.get("/api/system").json()
        assert set(system) == {"version", "listen", "security", "history_fields", "deployment"}
        deployment = system["deployment"]
        assert set(deployment) == {
            "mode", "unit", "install_method", "running_version", "installed_version",
            "version_mismatch", "listen", "exposure", "data_home", "service_manager",
            "proxy", "commands",
        }
        assert deployment["data_home"] == str(home)
        assert deployment["exposure"] == "loopback"
        assert deployment["proxy"]["HTTP_PROXY"] == "http://***@proxy.invalid:7890"
        assert set(system["history_fields"]) == FIELDS
        assert system["listen"] == "http://127.0.0.1:8765"
        assert system["security"]["official_cli_auth"] is True
        assert system["security"]["credential_import"] is False
        assert system["security"]["response_persisted"] is False
        payload = json.dumps(system)
        # The local deployment panel exposes state paths, but must never expose authentication content or proxy secrets.
        assert "token" not in payload.lower()
        assert "synthetic-proxy-secret" not in payload and "proxy.invalid:7890/private" not in payload
