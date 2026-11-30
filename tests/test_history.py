"""历史与系统接口仅使用临时库，不读取真实账号或凭证。"""

import json

import pytest
from fastapi.testclient import TestClient

from seatmux.models import Account, RunResult, SeatMuxError
from seatmux.store import Store
from seatmux.web import create_app

TOKEN = "synthetic-history-token"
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
        with pytest.raises(SeatMuxError, match="页码"):
            store.run_history(**kwargs)
    finally:
        store.close()


def test_history_retains_summary_after_account_removal_not_response(tmp_path):
    store = Store(tmp_path)
    try:
        store.add_account(Account("one", "codex", mode="current"))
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


def test_history_and_system_api_are_authenticated_bounded_and_minimal(tmp_path):
    home = tmp_path / "state"
    store = Store(home)
    seed(store)
    store.close()
    app = create_app(home, token=TOKEN, port=8765)
    with TestClient(
        app, base_url="http://127.0.0.1:8765", headers={"X-SeatMux-Token": TOKEN}
    ) as client:
        for endpoint in ("/api/history", "/api/system"):
            assert client.get(endpoint, headers={"X-SeatMux-Token": ""}).status_code == 401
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
        assert set(system) == {"version", "listen", "security", "history_fields"}
        assert set(system["history_fields"]) == FIELDS
        assert system["listen"] == "http://127.0.0.1:8765"
        assert system["security"]["official_cli_auth"] is True
        assert system["security"]["credential_import"] is False
        assert system["security"]["response_persisted"] is False
        payload = json.dumps(system)
        assert TOKEN not in payload and str(home) not in payload
