import asyncio

import pytest

from seatmux import operations
from seatmux.adapters.registry import get_agent
from seatmux.models import Account, QuotaSnapshot, QuotaWindow
from seatmux.store import Store


@pytest.fixture
def quota_store(tmp_path):
    store = Store(tmp_path / "state")
    for index in range(6):
        store.add_account(Account(f"seat{index}", "antigravity", profile=str(tmp_path / f"p{index}")))
    yield store
    store.close()


def snapshot(account, group="gemini"):
    return QuotaSnapshot(account, group, (QuotaWindow("weekly", 0.8),))


async def test_refresh_has_bounded_overlap_stable_order_and_progress(quota_store, monkeypatch):
    entered = [asyncio.Event() for _ in range(6)]
    gates = [asyncio.Event() for _ in range(6)]
    finished = [asyncio.Event() for _ in range(6)]
    active = peak = 0
    completion_order = []
    progress = []

    async def query(spec, account, group, cwd, **kwargs):
        nonlocal active, peak
        index = int(account.name[-1])
        active += 1
        peak = max(peak, active)
        entered[index].set()
        try:
            await gates[index].wait()
            completion_order.append(account.name)
            return snapshot(account.name, group)
        finally:
            active -= 1
            finished[index].set()

    monkeypatch.setattr(operations, "query_quota", query)
    task = asyncio.create_task(operations.refresh_quotas(
        quota_store, get_agent("agy"), "gemini", on_progress=progress.append,
    ))
    try:
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in entered[:3])), 2)
        assert peak == 3 and not entered[3].is_set()
        gates[2].set()
        await asyncio.wait_for(finished[2].wait(), 2)
        for gate in gates:
            gate.set()
        results = await asyncio.wait_for(task, 2)
        assert peak == 3
        assert completion_order[0] == "seat2"
        assert [row.account for row in results] == [f"seat{index}" for index in range(6)]
        assert progress[0]["completed"] == 0
        assert progress[-1]["completed"] == progress[-1]["succeeded"] == 6
        assert progress[-1]["failed"] == 0
        assert not quota_store.inflight()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_busy_preserves_previous_snapshot_and_other_accounts_continue(quota_store, monkeypatch):
    old = snapshot("seat0")
    quota_store.save_quota(old)
    _, lease = quota_store.reserve("antigravity", "gemini", "seat0")
    called = []

    async def query(spec, account, group, cwd, **kwargs):
        called.append(account.name)
        return snapshot(account.name, group)

    monkeypatch.setattr(operations, "query_quota", query)
    try:
        rows = await operations.refresh_quotas(quota_store, get_agent("agy"), "gemini")
        assert rows[0].error == "account_busy" and "seat0" not in called
        assert all(row.available() for row in rows[1:])
        assert quota_store.quota("seat0", "gemini") == old
    finally:
        quota_store.release(lease)


async def test_unknown_failure_is_per_account_not_batch_failure(quota_store, monkeypatch):
    async def query(spec, account, group, cwd, **kwargs):
        if account.name == "seat0":
            raise ValueError("synthetic probe failure")
        return snapshot(account.name, group)

    monkeypatch.setattr(operations, "query_quota", query)
    rows = await operations.refresh_quotas(quota_store, get_agent("agy"), "gemini")
    assert rows[0].error == "quota_probe_failed"
    assert len(rows) == 6 and all(row.available() for row in rows[1:])
    assert not quota_store.inflight()


async def test_shared_query_survives_one_consumer_cancel(quota_store, monkeypatch):
    started = asyncio.Event()
    gate = asyncio.Event()
    calls = 0

    async def query(spec, account, group, cwd, **kwargs):
        nonlocal calls
        calls += 1
        started.set()
        await gate.wait()
        return snapshot(account.name, group)

    monkeypatch.setattr(operations, "query_quota", query)
    pool = operations.QuotaPool(quota_store.home)
    first = asyncio.create_task(operations.refresh_quotas(
        quota_store, get_agent("agy"), "gemini", {"seat0"}, pool=pool,
    ))
    await asyncio.wait_for(started.wait(), 2)
    other_store = Store(quota_store.home)
    second = asyncio.create_task(operations.refresh_quotas(
        other_store, get_agent("agy"), "gemini", {"seat0"}, pool=pool,
    ))

    async def joined():
        while pool.pending[("seat0", "gemini")]["waiters"] < 2:
            await asyncio.sleep(0)

    try:
        await asyncio.wait_for(joined(), 2)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert quota_store.inflight() == {"seat0": 1}
        gate.set()
        rows = await asyncio.wait_for(second, 2)
        assert calls == 1 and rows[0].available()
        assert not quota_store.inflight()
    finally:
        first.cancel()
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)
        await pool.close()
        other_store.close()


async def test_last_consumer_cancel_releases_lease(quota_store, monkeypatch):
    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def query(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    monkeypatch.setattr(operations, "query_quota", query)
    pool = operations.QuotaPool(quota_store.home)
    task = asyncio.create_task(operations.refresh_quotas(
        quota_store, get_agent("agy"), "gemini", pool=pool,
    ))
    try:
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned.is_set()
        assert not quota_store.inflight() and not pool.pending
    finally:
        await pool.close()


async def test_pool_budget_is_shared_by_batches(quota_store, monkeypatch):
    gate = asyncio.Event()
    full = asyncio.Event()
    active = peak = 0

    async def query(spec, account, group, cwd, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 2:
            full.set()
        try:
            await gate.wait()
            return snapshot(account.name, group)
        finally:
            active -= 1

    monkeypatch.setattr(operations, "query_quota", query)
    pool = operations.QuotaPool(quota_store.home, concurrency=2)
    tasks = [asyncio.create_task(operations.refresh_quotas(
        quota_store, get_agent("agy"), "gemini", names, pool=pool,
    )) for names in ({"seat0", "seat1", "seat2"}, {"seat3", "seat4", "seat5"})]
    try:
        await asyncio.wait_for(full.wait(), 2)
        assert peak == 2
        gate.set()
        batches = await asyncio.wait_for(asyncio.gather(*tasks), 2)
        assert peak == 2 and sum(map(len, batches)) == 6
        assert not quota_store.inflight()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await pool.close()
