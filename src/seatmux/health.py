"""Server-side due checks; they keep running after the page closes, and failures never trigger interactive sign-in."""

from __future__ import annotations

import asyncio
import time

from seatmux.adapters.registry import AGENTS
from seatmux.models import SeatMuxError
from seatmux.operations import protected_paths
from seatmux.store import Store
from seatmux.verification import public_verification


class HealthMonitor:
    def __init__(self, home, quotas, verifications, configure):
        self.home, self.quotas, self.verifications = home, quotas, verifications
        self.configure = configure
        self.task = None
        self.wakeup = asyncio.Event()
        self.running = {}
        self.next_check = {}
        self.failures = {}
        self.epochs = {}
        self.last_error = None

    def start(self):
        self.task = asyncio.create_task(self._loop(), name="seatmux.health")

    def public(self, name):
        return {"running": [key[1] for key in self.running if key[0] == name],
                "next_check_at": min((value for key, value in self.next_check.items()
                                      if key[0] == name), default=None)}

    async def _loop(self):
        while True:
            try:
                config = await self.configure()
                # Return the cache first so service startup does not immediately contend for every account.
                try:
                    await asyncio.wait_for(self.wakeup.wait(), config["health_interval"])
                except TimeoutError:
                    pass
                self.wakeup.clear()
                await self.tick()
                self.last_error = None
            except SeatMuxError as exc:
                self.last_error = exc.code
            except Exception:
                self.last_error = "health_check_failed"
            if self.last_error:
                await asyncio.sleep(30)

    async def tick(self):
        now = time.time()
        store = Store(self.home)
        try:
            accounts = store.accounts()
            protected = protected_paths(store)
            config = await self.configure()
            capacity = config["check_parallelism"] + config["check_queue_limit"]
            known = {account.name for account in accounts}
            for key in list(self.next_check):
                if key[0] not in known:
                    self.next_check.pop(key, None)
                    self.failures.pop(key, None)
            for name in list(self.epochs):
                if name not in known:
                    self.epochs.pop(name, None)
            for account in accounts:
                epoch = store.auth_epoch(account.name)
                if self.epochs.get(account.name) != epoch:
                    for kind in ("verify", "gemini", "3p"):
                        key = (account.name, kind)
                        self.next_check.pop(key, None)
                        self.failures.pop(key, None)
                        if key in self.running:
                            self.running[key].cancel()
                    self.epochs[account.name] = epoch
                spec = AGENTS.get(account.agent)
                if not spec or not account.enabled or account.mode != "managed" or account.allowed_env:
                    continue
                verification = public_verification(store.verification(account.name))
                due = []
                if not verification.get("fresh") or verification.get("status") == "error":
                    due.append("verify")
                error = (verification.get("error") or {}).get("code")
                if spec.quota_supported and error not in {"auth_required", "profile_missing"}:
                    for group in ("gemini", "3p"):
                        quota = store.quota(account.name, group)
                        if (quota is None or not quota.is_fresh(now)
                                or quota.error not in {None, "quota_group_unavailable"}):
                            due.append(group)
                for kind in due:
                    key = (account.name, kind)
                    if (key in self.running or now < self.next_check.get(key, 0)
                            or len(self.running) >= capacity):
                        continue
                    self.running[key] = asyncio.create_task(
                        self._check(key, spec, account, protected), name=f"seatmux.health.{kind}")
        finally:
            store.close()

    async def _check(self, key, spec, account, protected):
        error = None
        try:
            if key[1] == "verify":
                result = await self.verifications.query(account.name)
                error = (result.get("error") or {}).get("code")
                delay = result.get("ttl", 300)
            else:
                result = await self.quotas.query(spec, account, key[1], protected)
                error, delay = result.error, result.ttl
        except asyncio.CancelledError:
            raise
        except SeatMuxError as exc:
            error, delay = exc.code, 30
        except Exception:
            error, delay = "check_failed", 30
        finally:
            self.running.pop(key, None)
        if error:
            count = min(self.failures.get(key, 0) + 1, 6)
            self.failures[key] = count
            delay = 15 if error == "account_busy" else min(900, 30 * 2 ** (count - 1))
        else:
            self.failures.pop(key, None)
        self.next_check[key] = time.time() + delay

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        tasks = list(self.running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.running.clear()
