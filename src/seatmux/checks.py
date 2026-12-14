"""Bounded check budget and shared waiting; holds no authentication secrets."""

from __future__ import annotations

import asyncio

from seatmux.models import SeatMuxError


class CheckBudget:
    def __init__(self, limit):
        self.limit = limit
        self.running = 0
        self.condition = asyncio.Condition()

    async def resize(self, limit):
        async with self.condition:
            self.limit = limit
            self.condition.notify_all()

    async def __aenter__(self):
        async with self.condition:
            await self.condition.wait_for(lambda: self.running < self.limit)
            self.running += 1

    async def __aexit__(self, *args):
        async with self.condition:
            self.running -= 1
            self.condition.notify_all()


class SharedChecks:
    def __init__(self, budget):
        self.semaphore = budget
        self.pending = {}
        self.tasks = set()
        self.closed = False

    @property
    def concurrency(self):
        return self.semaphore.limit

    async def call(self, key, revision, operation):
        if self.closed:
            raise SeatMuxError("service_stopping", "Check service is shutting down")
        entry = self.pending.get(key)
        if entry is None or entry["revision"] != revision:
            entry = {"task": asyncio.create_task(operation()), "waiters": 0, "revision": revision}
            self.pending[key] = entry
            self.tasks.add(entry["task"])
            entry["task"].add_done_callback(self.tasks.discard)
        entry["waiters"] += 1
        try:
            return await asyncio.shield(entry["task"])
        finally:
            entry["waiters"] -= 1
            if entry["waiters"] == 0:
                if self.pending.get(key) is entry:
                    self.pending.pop(key)
                if not entry["task"].done():
                    entry["task"].cancel()
                await asyncio.gather(entry["task"], return_exceptions=True)

    async def close(self):
        self.closed = True
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.pending.clear()
