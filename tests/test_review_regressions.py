"""Regression coverage for quota, verification timestamps, and ACP acknowledgement boundaries using synthetic state."""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from seatmux import operations
from seatmux.adapters.acp import _configure_model, _ModelUnsupported
from seatmux.adapters.registry import get_agent
from seatmux.models import Account, QuotaSnapshot, QuotaWindow, SeatMuxError
from seatmux.store import Store
from seatmux.verification import snapshot

pytest_plugins = ["test_web"]


@pytest.fixture
def account_store(tmp_path):
    store = Store(tmp_path / "state")
    account = Account("one", "antigravity", profile=str(tmp_path / "profile"))
    store.add_account(account)
    try:
        yield store, account
    finally:
        store.close()


async def test_coalesced_group_failures_keep_original_error_and_update_both_caches(account_store, monkeypatch):
    store, account = account_store
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = 0
    for group, fraction in (("gemini", .8), ("3p", .2)):
        store.save_quota(QuotaSnapshot(account.name, group, (QuotaWindow("weekly", fraction),)))

    async def query(*args, **kwargs):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        raise SeatMuxError("profile_missing", "Synthetic missing profile")

    monkeypatch.setattr(operations, "query_quota", query)
    pool = operations.QuotaPool(store.home)
    first = asyncio.create_task(pool.query(get_agent("agy"), account, "gemini", ()))
    second = None
    try:
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(pool.query(get_agent("agy"), account, "3p", ()))

        async def joined():
            while pool.pending[(account.name, "usage")]["waiters"] != 2:
                await asyncio.sleep(0)

        await asyncio.wait_for(joined(), 1)
        release.set()
        results = await asyncio.gather(first, second)
        assert calls == 1
        assert [row.error for row in results] == ["profile_missing", "profile_missing"]
        for group, fraction in (("gemini", .8), ("3p", .2)):
            cached = store.quota(account.name, group)
            assert cached.check_error == "profile_missing"
            assert cached.windows[0].remaining == fraction
        assert not store.inflight()
    finally:
        for task in (first, second):
            if task is not None:
                task.cancel()
        await asyncio.gather(*(task for task in (first, second) if task is not None), return_exceptions=True)
        await pool.close()


async def test_single_group_success_does_not_invent_sibling_balance(account_store, monkeypatch):
    store, account = account_store

    async def query(spec, selected, group, *args, **kwargs):
        return QuotaSnapshot(selected.name, group, (QuotaWindow("weekly", .9),))

    monkeypatch.setattr(operations, "query_quota", query)
    pool = operations.QuotaPool(store.home)
    try:
        result = await pool.query(get_agent("agy"), account, "gemini", ())
        assert result.error is None
        assert store.quota(account.name, "3p") is None
    finally:
        await pool.close()


def test_verification_unknown_timestamp_cannot_replace_newer_known_result(account_store):
    store, account = account_store
    assert store.save_verification(account.name, snapshot()) is True
    known = snapshot("authenticated", checked_at=200, auth_method="oauth-personal")
    assert store.save_verification(account.name, known) is True
    assert store.save_verification(account.name, snapshot()) is False
    assert store.save_verification(account.name, snapshot(checked_at=199)) is False
    assert store.verification(account.name) == known
    newer = snapshot(checked_at=201)
    assert store.save_verification(account.name, newer) is True
    assert store.verification(account.name) == newer


@pytest.mark.parametrize("ack", [None, SimpleNamespace(), SimpleNamespace(config_options=None)])
async def test_missing_configuration_ack_is_explicitly_unsupported_not_type_error(ack):
    def option(ident, category, value):
        return SimpleNamespace(id=ident, category=category, options=[SimpleNamespace(value=value)], current_value=value)

    session = SimpleNamespace(session_id="test", config_options=[
        option("model", "model", "gemini-4-hydrogen"), option("thought", "thought_level", "medium")])

    class Connection:
        async def set_config_option(self, *args):
            return ack

    with pytest.raises(_ModelUnsupported, match="not confirmed"):
        await _configure_model(Connection(), session, "gemini-4-hydrogen-medium", "antigravity")


def test_manual_refresh_is_not_deduplicated_into_active_stale_only_refresh(web, monkeypatch):
    client, _, _ = web
    account = client.post("/api/accounts", json={"agent": "agy"}).json()["account"]
    entered = threading.Event()

    async def refresh(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("seatmux.web.refresh_quotas", refresh)
    payload = {"agent": "agy", "account": account["name"], "group": "gemini", "only_stale": True}
    first = client.post("/api/quota/refresh", json=payload).json()["job"]["id"]
    jobs = {first}
    try:
        assert entered.wait(1)
        duplicate = client.post("/api/quota/refresh", json=payload).json()["job"]["id"]
        assert duplicate == first
        manual = client.post("/api/quota/refresh", json={**payload, "only_stale": False}).json()["job"]["id"]
        jobs.add(manual)
        assert manual != first
    finally:
        for key in jobs:
            assert client.post(f"/api/jobs/{key}/cancel", json={}).status_code == 200
