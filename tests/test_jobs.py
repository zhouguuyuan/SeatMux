import asyncio

import pytest

from seatmux.models import Account, SeatMuxError
from seatmux.store import Store
from seatmux.web import Jobs


async def finish_jobs(jobs):
    while jobs.tasks:
        await asyncio.gather(*list(jobs.tasks.values()), return_exceptions=True)


async def success(store):
    return {"status": "success", "response": "Result shown only in details"}


async def test_three_jobs_overlap_and_queue_is_fifo(tmp_path):
    jobs = Jobs(tmp_path, max_running=3, max_queued=2)
    gate = asyncio.Event()
    started = asyncio.Event()
    order = []

    def operation(index):
        async def run(store):
            order.append(index)
            if len(order) == 3:
                started.set()
            await gate.wait()
            return {"status": "success"}
        return run

    try:
        rows = [jobs.start("run", operation(index)) for index in range(5)]
        await asyncio.wait_for(started.wait(), 2)
        assert jobs.counts == {"running": 3, "queued": 2}
        assert order == [0, 1, 2]
        assert [row["status"] for row in rows] == ["running"] * 3 + ["queued"] * 2
        assert "started_at" not in rows[3]
        with pytest.raises(SeatMuxError) as error:
            jobs.start("run", success)
        assert error.value.code == "queue_full"
        gate.set()
        await finish_jobs(jobs)
        assert order == list(range(5))
        assert all(row["status"] == "success" for row in rows)
        assert all(row["finished_at"] >= row["started_at"] >= row["created_at"] for row in rows)
        assert jobs.counts == {"running": 0, "queued": 0}
    finally:
        await jobs.close()


async def test_cancel_queued_never_calls_operation(tmp_path):
    jobs = Jobs(tmp_path, max_running=1)
    gate = asyncio.Event()
    invoked = False

    async def blocker(store):
        await gate.wait()
        return {"status": "success"}

    async def forbidden(store):
        nonlocal invoked
        invoked = True
        return {"status": "success"}

    try:
        first = jobs.start("run", blocker)
        second = jobs.start("run", forbidden)
        await jobs.cancel(second["id"])
        assert second["status"] == "cancelled" and "started_at" not in second
        assert jobs.counts["queued"] == 0
        gate.set()
        await finish_jobs(jobs)
        assert first["status"] == "success" and not invoked
        assert not jobs.operations
    finally:
        await jobs.close()


async def test_cancel_before_first_schedule_frees_slot(tmp_path):
    jobs = Jobs(tmp_path, max_running=1)
    try:
        first = jobs.start("run", success)
        second = jobs.start("run", success)
        await jobs.cancel(first["id"])
        await finish_jobs(jobs)
        assert first["status"] == "cancelled"
        assert second["status"] == "success"
        assert not jobs.tasks and not jobs.pending
    finally:
        await jobs.close()


async def test_cancel_one_running_job_preserves_other_lease(tmp_path):
    with_store = Store(tmp_path)
    for name in ("first", "second"):
        with_store.add_account(Account(name, "codex", profile=str(tmp_path / name)))
    with_store.close()
    jobs = Jobs(tmp_path)
    ready = {name: asyncio.Event() for name in ("first", "second")}
    gates = {name: asyncio.Event() for name in ready}

    def operation(name):
        async def run(store):
            _, lease = store.reserve("codex", "test", name)
            try:
                ready[name].set()
                await gates[name].wait()
                return {"status": "success"}
            finally:
                store.release(lease)
        return run

    try:
        first = jobs.start("run", operation("first"))
        second = jobs.start("run", operation("second"))
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in ready.values())), 2)
        await jobs.cancel(first["id"])
        store = Store(tmp_path)
        try:
            assert store.inflight() == {"second": 1}
        finally:
            store.close()
        assert second["status"] == "running"
        gates["second"].set()
        await finish_jobs(jobs)
        assert second["status"] == "success"
    finally:
        await jobs.close()


async def test_duplicate_refresh_reuses_job_even_when_queue_full(tmp_path):
    jobs = Jobs(tmp_path, max_running=1, max_queued=0)
    gate = asyncio.Event()

    async def probe(store):
        await gate.wait()
        return {"snapshots": [{"available": True}]}

    try:
        first = jobs.start("quota", probe, dedupe=("agy", "gemini", "one"))
        duplicate = jobs.start("quota", probe, dedupe=("agy", "gemini", "one"))
        assert duplicate is first
        assert jobs.counts == {"running": 1, "queued": 0}
        gate.set()
        await finish_jobs(jobs)
        next_row = jobs.start("quota", probe, dedupe=("agy", "gemini", "one"))
        assert next_row["id"] != first["id"]
        await finish_jobs(jobs)
    finally:
        await jobs.close()


async def test_retention_prunes_completed_not_old_active_job(tmp_path):
    jobs = Jobs(tmp_path, retention=2)
    gate = asyncio.Event()

    async def slow(store):
        await gate.wait()
        return {"status": "success"}

    try:
        active = jobs.start("run", slow)
        completed = []
        for _ in range(5):
            row = jobs.start("run", success)
            await jobs.tasks[row["id"]]
            completed.append(row)
        assert active["id"] in jobs.rows
        assert len(jobs.rows) == 3
        assert all(row["id"] in jobs.rows for row in completed[-2:])
        assert completed[0]["id"] not in jobs.rows
    finally:
        await jobs.close()


async def test_shutdown_cancels_running_and_queued_without_starting_queue(tmp_path):
    jobs = Jobs(tmp_path, max_running=1)
    started = asyncio.Event()
    invoked = []

    async def blocker(store):
        started.set()
        await asyncio.Event().wait()

    async def queued(store):
        invoked.append(True)
        return {"status": "success"}

    first = jobs.start("run", blocker)
    second = jobs.start("run", queued)
    await asyncio.wait_for(started.wait(), 2)
    await jobs.close()
    assert first["status"] == second["status"] == "cancelled"
    assert not invoked and not jobs.tasks and not jobs.operations and not jobs.dedup
    with pytest.raises(SeatMuxError) as error:
        jobs.start("run", success)
    assert error.value.code == "service_stopping"


async def test_concurrent_cancel_requests_do_not_interrupt_cleanup(tmp_path):
    jobs = Jobs(tmp_path)
    ready = asyncio.Event()
    cleaning = asyncio.Event()
    release = asyncio.Event()
    cleaned = False

    async def operation(store):
        nonlocal cleaned
        ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release.wait()
            cleaned = True

    try:
        row = jobs.start("run", operation)
        await asyncio.wait_for(ready.wait(), 2)
        first = asyncio.create_task(jobs.cancel(row["id"]))
        await asyncio.wait_for(cleaning.wait(), 2)
        second = asyncio.create_task(jobs.cancel(row["id"]))
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), 2)
        assert cleaned and row["status"] == "cancelled"
        assert not jobs.tasks
    finally:
        release.set()
        await jobs.close()


async def test_operation_failure_does_not_block_next_job(tmp_path):
    jobs = Jobs(tmp_path, max_running=1)

    async def fail(store):
        raise SeatMuxError("synthetic_failure", "Synthetic error")

    try:
        first = jobs.start("run", fail)
        second = jobs.start("run", success)
        await finish_jobs(jobs)
        assert first["status"] == "error"
        assert first["error"]["code"] == "synthetic_failure"
        assert second["status"] == "success"
    finally:
        await jobs.close()
