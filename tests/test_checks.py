"""Falsifiable regressions for separate check/generation pools, shared quota, and periodic lifecycle."""
import asyncio
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from seatmux.adapters.registry import get_agent
from seatmux.checks import CheckBudget
from seatmux.health import HealthMonitor
from seatmux.models import Account, QuotaSnapshot, QuotaWindow, SeatMuxError
from seatmux.operations import QuotaPool
from seatmux.settings import read_settings, update_settings
from seatmux.store import Store
from seatmux.verification import VerificationPool, snapshot
from seatmux.web import Jobs, create_app


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "state")
    store.add_account(Account("one", "antigravity", str(tmp_path / "profile"), max_parallel=1))
    yield store
    store.close()


def test_observers_do_not_consume_task_slots_and_login_still_exclusive(store):
    leases = []
    try:
        for group, purpose in (("gemini", "run"), ("auth-check", "observe"), ("gemini", "observe")):
            _, lease = store.reserve("antigravity", group, "one", purpose=purpose)
            leases.append(lease)
        with pytest.raises(SeatMuxError, match="concurrency limit"):
            store.reserve("antigravity", "gemini", "one")
        with pytest.raises(SeatMuxError):
            store.reserve("antigravity", "auth", "one")
    finally:
        for lease in leases:
            store.release(lease)
    _, lease = store.reserve("antigravity", "auth", "one")
    try:
        with pytest.raises(SeatMuxError):
            store.reserve("antigravity", "auth-check", "one", purpose="observe")
    finally:
        store.release(lease)


def test_epoch_prevents_old_results_and_failure_keeps_last_observation(store):
    epoch = store.auth_epoch("one")
    good = QuotaSnapshot("one", "gemini", (QuotaWindow("weekly", .7),))
    assert store.save_quota(good, epoch=epoch)
    failure = QuotaSnapshot("one", "gemini", error="timeout")
    assert store.save_quota(failure, epoch=epoch)
    saved = store.quota("one", "gemini")
    assert saved.windows == good.windows and saved.observed_at == good.observed_at
    assert saved.error == saved.check_error == "timeout" and not saved.available()
    assert not store.save_quota(replace(good, observed_at=good.observed_at - 1), epoch=epoch)
    store.invalidate_auth("one")
    assert not store.save_quota(good, epoch=epoch)
    assert not store.save_verification("one", snapshot("authenticated", checked_at=time.time()), epoch=epoch)
    assert store.quota("one", "gemini") is None
    epoch = store.auth_epoch("one")
    store.set_enabled("one", False)
    assert not store.save_quota(good, epoch=epoch)


async def test_eight_generation_requests_overlap_while_checks_run(store):
    jobs = Jobs(store.home, max_running=8)
    jobs.check_running = 2
    release, entered = asyncio.Event(), asyncio.Event()
    active = 0

    async def generation(_):
        nonlocal active
        active += 1
        if active == 8:
            entered.set()
        await release.wait()
        return {"status": "success"}

    try:
        rows = [jobs.start("run", generation) for _ in range(8)]
        await asyncio.wait_for(entered.wait(), 2)
        assert all(row["status"] == "running" for row in rows)

        async def check(_):
            return {"verification": snapshot("authenticated", checked_at=time.time(),
                                               auth_method="oauth-personal")}

        checked = jobs.start("verify", check)
        await asyncio.wait_for(jobs.wait(checked["id"]), 2)
        assert checked["status"] == "success" and active == 8
        jobs.max_running = 1
        queued = jobs.start("run", generation)
        assert queued["status"] == "queued"
        release.set()
        await asyncio.gather(*(jobs.wait(row["id"]) for row in rows), jobs.wait(queued["id"]))
    finally:
        await jobs.close()


async def test_two_groups_share_one_official_usage_process(store, monkeypatch):
    from seatmux import operations
    calls = 0
    entered, release = asyncio.Event(), asyncio.Event()

    async def query(spec, account, group, cwd, *, on_snapshot, **kwargs):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        rows = {key: QuotaSnapshot(account.name, key, (QuotaWindow("weekly", 0),))
                for key in ("gemini", "3p")}
        for row in rows.values():
            on_snapshot(row)
        return rows[group]

    monkeypatch.setattr(operations, "query_quota", query)
    pool = QuotaPool(store.home)
    tasks = [asyncio.create_task(pool.query(get_agent("agy"), store.account("one"), key, ()))
             for key in ("gemini", "3p")]
    try:
        await entered.wait()
        await asyncio.sleep(0)
        release.set()
        rows = await asyncio.gather(*tasks)
        assert calls == 1 and [row.group for row in rows] == ["gemini", "3p"]
        assert all(row.error is None and row.headroom == 0 for row in rows)
        assert store.quota("one", "3p").windows
    finally:
        await pool.close()


async def test_verification_singleflight_cancel_and_epoch(store, monkeypatch):
    import seatmux.verification as verification
    calls = 0
    entered, release = asyncio.Event(), asyncio.Event()

    async def probe(spec, account, **kwargs):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return snapshot("authenticated", checked_at=time.time(), auth_method="oauth-personal")

    monkeypatch.setattr(verification, "validate_account", lambda *a, **k: None)
    monkeypatch.setattr(verification, "probe_account", probe)
    pool = VerificationPool(store.home, CheckBudget(2))
    tasks = [asyncio.create_task(pool.query("one")) for _ in range(2)]
    try:
        await entered.wait()
        await asyncio.sleep(0)
        tasks[0].cancel()
        await asyncio.gather(tasks[0], return_exceptions=True)
        assert calls == 1 and not tasks[1].done()
        store.set_enabled("one", False)
        release.set()
        await tasks[1]
        assert store.verification("one") is None
    finally:
        await pool.close()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert not store.inflight()


async def test_health_without_browser_both_groups_backoff_and_stop(store):
    calls = []

    class Verifications:
        async def query(self, name):
            calls.append("verify")
            return snapshot("error", checked_at=time.time(), error="timeout")

    class Quotas:
        async def query(self, spec, account, group, protected):
            calls.append(group)
            return QuotaSnapshot(account.name, group, (QuotaWindow("weekly", .5),))

    async def configure():
        return {"health_interval": .01, "check_parallelism": 3, "check_queue_limit": 4}

    monitor = HealthMonitor(store.home, Quotas(), Verifications(), configure)
    monitor.start()
    try:
        async with asyncio.timeout(2):
            while len(calls) < 3:
                await asyncio.sleep(.01)
        assert sorted(calls) == ["3p", "gemini", "verify"]
        await monitor.tick()
        assert len(calls) == 3
        assert monitor.next_check[("one", "verify")] > time.time()
    finally:
        await monitor.close()
    count = len(calls)
    await asyncio.sleep(.03)
    assert len(calls) == count and not monitor.running


async def test_shutdown_cancels_old_and_new_revisions():
    from seatmux.checks import SharedChecks

    pool = SharedChecks(CheckBudget(2))
    entered = asyncio.Queue()

    async def wait():
        await entered.put(True)
        await asyncio.Event().wait()

    first = asyncio.create_task(pool.call("one", 1, wait))
    await entered.get()
    second = asyncio.create_task(pool.call("one", 2, wait))
    await entered.get()
    await pool.close()
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(result, asyncio.CancelledError) for result in results)
    assert not pool.pending and not pool.tasks


async def test_unauthenticated_skips_periodic_quota(store):
    store.save_verification("one", snapshot("unauthenticated", checked_at=time.time(), error="auth_required"))

    async def configure():
        return {"check_parallelism": 2, "check_queue_limit": 4}

    monitor = HealthMonitor(store.home, None, None, configure)
    await monitor.tick()
    assert not monitor.running


def test_lifespan_periodic_check_without_frontend_requests(store, monkeypatch):
    import seatmux.verification as verification
    import seatmux.web as web

    calls = []

    async def probe(spec, account, **kwargs):
        calls.append("verify")
        return snapshot("authenticated", checked_at=time.time(), auth_method="oauth-personal")

    async def quota(spec, account, group, cwd, *, on_snapshot, **kwargs):
        calls.append("usage")
        rows = {key: QuotaSnapshot(account.name, key, (QuotaWindow("weekly", .4),))
                for key in ("gemini", "3p")}
        for row in rows.values():
            on_snapshot(row)
        return rows[group]

    from seatmux import operations
    monkeypatch.setattr(verification, "validate_account", lambda *a, **k: None)
    monkeypatch.setattr(verification, "probe_account", probe)
    monkeypatch.setattr(operations, "query_quota", quota)
    update_settings(store.home, {"health_interval": 1})
    with TestClient(web.create_app(store.home, port=8765), base_url="http://127.0.0.1:8765"):
        # Without GET/POST or a browser, the real lifespan background loop must still refresh.
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if len(calls) >= 2 and store.quota("one", "3p") is not None:
                break
            time.sleep(.02)
        assert sorted(calls) == ["usage", "verify"]
        assert store.verification("one")["status"] == "authenticated"
        assert store.quota("one", "3p").available()
    assert not store.inflight()


def test_settings_persist_and_api_account_limit(store):
    update_settings(store.home, {"task_parallelism": 17, "check_parallelism": 12})
    assert read_settings(store.home)["task_parallelism"] == 17
    with TestClient(create_app(store.home, port=8765), base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/settings").json()["settings"]["check_parallelism"] == 12
        result = client.patch("/api/settings", json={"task_parallelism": 9})
        assert result.status_code == 200 and result.json()["settings"]["task_parallelism"] == 9
        assert client.patch("/api/settings", json={"check_parallelism": True}).status_code == 422
        assert client.patch("/api/settings", json={"health_interval": 0}).status_code == 422
        result = client.patch("/api/accounts/one", json={"max_parallel": 0})
        assert result.status_code == 200 and result.json()["account"]["max_parallel"] == 0
    assert read_settings(store.home)["task_parallelism"] == 9
