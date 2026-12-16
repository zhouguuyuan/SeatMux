import asyncio
import time
from types import SimpleNamespace

import pytest

from seatmux import operations
from seatmux.adapters.registry import get_agent
from seatmux.models import Account, QuotaSnapshot, QuotaWindow, RunRequest, RunResult, SeatMuxError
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


def test_account_rows_batch_read_keeps_groups_and_missing_values(quota_store, monkeypatch):
    store = quota_store
    for group in ("3p", "gemini"):
        store.save_quota(snapshot("seat1", group))
    store.save_quota(snapshot("seat2", "3p"))
    calls = []
    monkeypatch.setattr(operations, "isolation_kind", lambda spec, **kw: calls.append(spec.name) or "test")
    queries = []
    store.db.set_trace_callback(queries.append)
    rows = operations.account_rows(store)
    store.db.set_trace_callback(None)
    assert len([sql for sql in queries if sql.lstrip().upper().startswith("SELECT")]) == 3
    assert calls == ["antigravity"]
    assert [r["name"] for r in rows] == [f"seat{i}" for i in range(6)]
    assert [q["group"] for q in rows[1]["quotas"]] == ["gemini", "3p"]
    assert all(q["available"] for q in rows[1]["quotas"])
    assert rows[2]["quotas"][0]["error"] == "not_measured"
    assert rows[2]["quotas"][1]["available"]
    assert all(q["error"] == "not_measured" for q in rows[0]["quotas"])
    store.invalidate_auth("seat1")
    assert all(q["error"] == "not_measured" for q in operations.account_rows(store)[1]["quotas"])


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
    _, lease = quota_store.reserve("antigravity", "auth", "seat0")
    old = quota_store.quota("seat0", "gemini")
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
        while pool.pending[("seat0", "usage")]["waiters"] < 2:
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


@pytest.mark.parametrize("state,expected_calls", [
    ("error", []), ("zero", []), ("expired_error", ["seat0"]),
    ("reset", ["seat0"]), ("unknown", ["seat0"]),
])
async def test_auto_refresh_uses_freshness_not_availability(
    quota_store, monkeypatch, state, expected_calls,
):
    for account in quota_store.accounts():
        quota_store.save_quota(snapshot(account.name))
    now = time.time()
    candidate = {
        "error": QuotaSnapshot("seat0", "gemini", error="auth_required"),
        "zero": QuotaSnapshot("seat0", "gemini", (QuotaWindow("weekly", 0),)),
        "expired_error": QuotaSnapshot("seat0", "gemini", observed_at=now - 121,
                                      error="quota_unavailable"),
        "reset": QuotaSnapshot("seat0", "gemini", (QuotaWindow("weekly", 0, now - 1),)),
        "unknown": QuotaSnapshot("seat0", "gemini"),
    }[state]
    # This parameterization establishes the initial cache; stale-result overwrites have separate regression coverage.
    quota_store.db.execute("DELETE FROM quotas WHERE account='seat0'")
    quota_store.save_quota(candidate)
    called = []

    async def query(spec, account, group, cwd, **kwargs):
        called.append(account.name)
        return snapshot(account.name, group)

    monkeypatch.setattr(operations, "query_quota", query)
    monkeypatch.setattr("seatmux.selector.validate_account", lambda *args, **kwargs: None)
    request = RunRequest("agy", "Test", "gemini-test", cwd=str(quota_store.home))
    for _ in range(2):
        _, _, selected, lease = await operations.reserve_request(quota_store, request)
        try:
            if state in {"error", "zero"}:
                assert selected.name != "seat0"
        finally:
            quota_store.release(lease)
    assert called == expected_calls
    assert not quota_store.inflight()


async def test_manual_refresh_bypasses_fresh_error_cache(quota_store, monkeypatch):
    quota_store.save_quota(QuotaSnapshot("seat0", "gemini", error="auth_required"))
    called = []

    async def query(spec, account, group, cwd, **kwargs):
        called.append(account.name)
        return snapshot(account.name, group)

    monkeypatch.setattr(operations, "query_quota", query)
    rows = await operations.refresh_quotas(quota_store, get_agent("agy"), "gemini", {"seat0"})
    assert called == ["seat0"] and rows[0].available()
    assert quota_store.quota("seat0", "gemini").error is None
    assert not quota_store.inflight()


async def test_run_timeout_includes_quota_and_releases_probe_leases(quota_store, monkeypatch):
    entered = asyncio.Event()
    active = 0

    async def query(*args, **kwargs):
        nonlocal active
        active += 1
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            active -= 1

    def unexpected_selection(*args):
        pytest.fail("After refresh timeout, do not select an account or start a task")

    monkeypatch.setattr(operations, "query_quota", query)
    monkeypatch.setattr(operations, "select_account", unexpected_selection)
    request = RunRequest("agy", "Test", "gemini-test", cwd=str(quota_store.home), timeout=0.1)
    started = time.monotonic()
    with pytest.raises(SeatMuxError) as exc:
        await operations.run_request(quota_store, request)
    assert exc.value.code == "timeout" and entered.is_set()
    assert time.monotonic() - started < 1
    assert active == 0 and not quota_store.inflight()


async def test_run_passes_original_deadline_and_preserves_adapter_diagnostics(quota_store, monkeypatch):
    from seatmux.adapters import acp

    original_reserve = operations.reserve_request
    quota_store.save_quota(snapshot("seat0"))
    monkeypatch.setattr("seatmux.selector.validate_account", lambda *args, **kwargs: None)
    monkeypatch.setattr(operations, "official_command", lambda *args: ["fake"])
    monkeypatch.setattr(operations, "build_environment", lambda *args: {})

    async def delayed_reserve(*args, **kwargs):
        await asyncio.sleep(0.05)
        return await original_reserve(*args, **kwargs)

    async def execute(argv, request, account, env, *, deadline, **kwargs):
        remaining = deadline - asyncio.get_running_loop().time()
        assert 0 < remaining < request.timeout - 0.04
        return RunResult(agent=request.agent, account=account.name, status="timeout",
                         error={"code": "timeout", "message": "Synthetic timeout"}, protocol="acp",
                         auth_method="oauth-personal", native_exit_code=-15,
                         process_cleanup="terminated")

    # Pin the account to avoid unrelated quota refresh; delay the same reserve_request entry point.
    monkeypatch.setattr(operations, "reserve_request", delayed_reserve)
    monkeypatch.setattr(acp, "execute_acp", execute)
    request = RunRequest("agy", "Test", "gemini-test", "seat0", str(quota_store.home), 0.5)
    result = await operations.run_request(quota_store, request)
    assert result.status == "timeout" and result.protocol == "acp"
    assert result.auth_method == "oauth-personal" and result.native_exit_code == -15
    assert result.process_cleanup == "terminated" and result.duration_seconds >= 0.05
    assert not quota_store.inflight()


async def test_native_probe_consumes_task_budget(quota_store, monkeypatch):
    from seatmux import verification

    account = quota_store.account("seat0")

    async def reserve(store, request, **kwargs):
        _, lease = store.reserve("antigravity", "default", "seat0")
        return SimpleNamespace(name="antigravity", backend="native"), request, account, lease

    async def probe(*args, timeout, **kwargs):
        assert timeout <= 0.05
        await asyncio.sleep(0.06)
        return {"error": {"code": "timeout"}}

    async def unexpected_execute(*args, **kwargs):
        pytest.fail("Do not execute after authentication exhausts the budget")

    monkeypatch.setattr(operations, "reserve_request", reserve)
    monkeypatch.setattr(verification, "probe_account", probe)
    monkeypatch.setattr(operations, "execute_native", unexpected_execute)
    request = RunRequest("agy", "Test", "gemini-test", "seat0", str(quota_store.home), 0.05)
    result = await operations.run_request(quota_store, request)
    assert result.status == "timeout" and result.account == "seat0"
    assert result.native_exit_code is None and not quota_store.inflight()
