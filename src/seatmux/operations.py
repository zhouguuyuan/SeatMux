"""CLI与本机前端共用的账号、配额和执行操作；不处理认证秘密。"""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from dataclasses import asdict, replace
from pathlib import Path

from seatmux.adapters.native import execute_native, query_quota
from seatmux.adapters.registry import AGENTS, get_agent
from seatmux.models import Account, QuotaSnapshot, RunRequest, RunResult, SeatMuxError, model_group
from seatmux.runtime import build_environment, official_command
from seatmux.selector import select_account
from seatmux.store import Store


def isolation_kind(spec, *, current=False):
    if current:
        return "default-session"
    if spec.name == "antigravity":
        from seatmux.adapters.agy_isolation import available

        return "linux-os-sandbox" if available() else "unavailable"
    return "native-selector" if spec.profile_supported and spec.profile_env else "unverified"


def managed_supported(spec):
    return isolation_kind(spec) in {"native-selector", "linux-os-sandbox"}


def protected_paths(store):
    return (store.home, *(Path(a.profile) for a in store.accounts() if a.profile))


def register_account(
    store,
    agent,
    *,
    name=None,
    label="",
    profile=None,
    executable=None,
    mode="managed",
    max_parallel=1,
    allowed_env=(),
    require_supported=False,
):
    spec = get_agent(agent)
    if mode != "managed":
        raise SeatMuxError("oauth_profile_required", "只支持独立managed OAuth账号，不再新增current绑定。")
    if allowed_env:
        raise SeatMuxError("oauth_env_forbidden", "OAuth-only不接受认证环境放行。")
    if max_parallel != 1:
        raise SeatMuxError("invalid_parallel_limit", "每个OAuth profile仅支持一个原生进程。")
    if require_supported and mode == "managed" and not managed_supported(spec):
        raise SeatMuxError(
            "auth_isolation_unavailable", "该Agent独立认证隔离未验证；不能把多个别名当多个账号"
        )
    if mode == "current" and profile:
        raise SeatMuxError("invalid_arguments", "current与profile互斥", 2)
    name = name or f"{'agy' if spec.name == 'antigravity' else spec.name}-{uuid.uuid4().hex[:12]}"
    target = (
        None
        if mode == "current"
        else str(Path(profile or store.home / "profiles" / name).expanduser().absolute())
    )
    account = Account(
        name, spec.name, target, executable, True, max_parallel, tuple(allowed_env), mode, label
    )
    from seatmux.adapters.agy_isolation import _validate_profile_shape

    _validate_profile_shape(account, store.home)
    store.add_account(account)
    return store.account(name)


def account_rows(store):
    inflight = store.inflight()
    rows = []
    from seatmux.verification import public_verification

    for account in store.accounts():
        spec = AGENTS.get(account.agent)
        snapshots = []
        for group in ("gemini", "3p") if account.agent == "antigravity" else ():
            q = store.quota(account.name, group) or QuotaSnapshot(
                account.name, group, error="not_measured"
            )
            snapshots.append(dict(asdict(q), available=q.available()))
        rows.append(
            dict(
                asdict(account),
                inflight=inflight.get(account.name, 0),
                profile_isolation=(
                    isolation_kind(spec, current=account.mode == "current") if spec else "unsupported"
                ),
                supported=spec is not None,
                oauth_supported=bool(spec and account.mode == "managed" and not account.allowed_env),
                identity="unverified",
                verification=public_verification(store.verification(account.name)),
                quotas=snapshots,
            )
        )
    return rows


class QuotaPool:
    """当前事件循环的额度预算与在途查询；共享查询拥有独立连接和消费者生命周期。"""

    def __init__(self, home, concurrency=3):
        if isinstance(concurrency, bool) or not isinstance(concurrency, int) or not 1 <= concurrency <= 8:
            raise ValueError("额度并发数必须为1–8的整数")
        self.home = Path(home)
        self.concurrency = concurrency
        self.semaphore = asyncio.Semaphore(concurrency)
        self.pending = {}
        self.closed = False

    async def query(self, spec, account, group, protected):
        if self.closed:
            raise SeatMuxError("service_stopping", "额度查询服务正在关闭")
        key = (account.name, group)
        entry = self.pending.get(key)
        if entry is None:
            entry = {"task": asyncio.create_task(
                self._query(spec, account, group, protected), name=f"seatmux.quota.{account.name}"
            ), "waiters": 0}
            self.pending[key] = entry
        entry["waiters"] += 1
        try:
            # 一个页面取消等待，不应杀掉其他任务仍在使用的官方查询。
            return await asyncio.shield(entry["task"])
        finally:
            entry["waiters"] -= 1
            if entry["waiters"] == 0:
                if self.pending.get(key) is entry:
                    self.pending.pop(key)
                if not entry["task"].done():
                    entry["task"].cancel()
                await asyncio.gather(entry["task"], return_exceptions=True)

    async def _query(self, spec, account, group, protected):
        async with self.semaphore:
            store = Store(self.home)
            lease = None
            try:
                try:
                    if spec.quota_supported:
                        _, lease = store.reserve(spec.name, group, account.name)
                    snapshot = await query_quota(
                        spec, account, group, str(Path.cwd()),
                        state_home=self.home, protected_paths=protected,
                    )
                except SeatMuxError as exc:
                    snapshot = QuotaSnapshot(account.name, group, error=exc.code)
                    if exc.code == "account_busy":
                        return snapshot  # 忙碌是本次未探测，不覆盖上次真实快照。
                except Exception:
                    snapshot = QuotaSnapshot(account.name, group, error="quota_probe_failed")
                finally:
                    if lease is not None:
                        store.release(lease)
                store.save_quota(snapshot)
                return snapshot
            finally:
                store.close()

    async def close(self):
        self.closed = True
        tasks = [entry["task"] for entry in self.pending.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.pending.clear()


async def refresh_quotas(store, spec, group, names=None, *, pool=None, on_progress=None):
    if spec.name == "antigravity" and group not in {"gemini", "3p"}:
        raise SeatMuxError("unknown_quota_group", "Antigravity配额组必须为gemini或3p")
    if names:
        for name in names:
            if store.account(name).agent != spec.name:
                raise SeatMuxError("account_agent_mismatch", "账号不属于所选Agent")
    accounts = [a for a in store.accounts(spec.name)
                if (not names or a.name in names) and (a.enabled or names)]
    snapshots = [None] * len(accounts)
    items = [{"account": a.name, "status": "queued", "error": None} for a in accounts]

    def report():
        if on_progress is not None:
            on_progress({
                "total": len(items),
                "completed": sum(item["status"] in {"success", "error", "skipped"} for item in items),
                "succeeded": sum(item["status"] == "success" for item in items),
                "failed": sum(item["status"] in {"error", "skipped"} for item in items),
                "items": [dict(item) for item in items],
            })

    owned = pool is None
    pool = pool or QuotaPool(store.home)
    protected = protected_paths(store)
    work = iter(enumerate(accounts))

    async def worker():
        for index, account in work:
            items[index]["status"] = "running"
            report()
            snapshot = await pool.query(spec, account, group, protected)
            snapshots[index] = snapshot
            available = snapshot.available()
            items[index].update(
                status="skipped" if snapshot.error == "account_busy" else
                "success" if available else "error",
                error=snapshot.error, available=available,
            )
            report()

    try:
        report()
        async with asyncio.TaskGroup() as tasks:
            for _ in range(min(pool.concurrency, len(accounts))):
                tasks.create_task(worker())
    finally:
        if owned:
            await pool.close()
    return snapshots


async def run_request(store, request: RunRequest, *, quota_pool=None):
    spec = get_agent(request.agent)
    if not math.isfinite(request.timeout) or request.timeout <= 0:
        raise SeatMuxError("invalid_timeout", "timeout必须是有限正数", 2)
    cwd = Path(request.cwd).expanduser().absolute()
    if not cwd.is_dir():
        raise SeatMuxError("invalid_cwd", "工作目录不存在", 2)
    if not request.prompt.strip():
        raise SeatMuxError("prompt_required", "任务不能为空", 2)
    request = replace(request, agent=spec.name, cwd=str(cwd))
    if request.account == "auto":
        group = model_group(spec.name, request.model)
        if spec.quota_supported:
            stale = {
                a.name
                for a in store.accounts(spec.name)
                if a.enabled
                and (
                    store.quota(a.name, group) is None or not store.quota(a.name, group).available()
                )
            }
            if stale:
                await refresh_quotas(store, spec, group, stale, pool=quota_pool)
    account, lease = select_account(store, request)
    result = None
    started = time.monotonic()
    try:
        async with asyncio.timeout(request.timeout):
            if spec.backend == "native":
                from seatmux.verification import oauth_accepted, probe_account

                verification = await probe_account(
                    spec, account, state_home=store.home, protected_paths=protected_paths(store),
                    cwd=request.cwd, timeout=min(20.0, request.timeout),
                )
                store.save_verification(account.name, verification)
                if not oauth_accepted(verification):
                    result = RunResult(agent=spec.name, account=account.name, model=request.model,
                                       error=verification["error"],
                                       duration_seconds=time.monotonic() - started)
                    return result
                result = await execute_native(
                    spec, account, request, state_home=store.home,
                    protected_paths=protected_paths(store),
                )
            else:
                from seatmux.adapters.acp import execute_acp

                result = await execute_acp(
                    official_command(spec, account, spec.run_args), request, account,
                    build_environment(spec, account), state_home=store.home,
                    protected_paths=protected_paths(store),
                )
    except TimeoutError:
        result = RunResult(agent=spec.name, account=account.name, model=request.model,
                           status="timeout", error={"code": "timeout", "message": "任务总时限已到。"},
                           duration_seconds=time.monotonic() - started)
    except asyncio.CancelledError:
        # 已获取租约的执行尝试应留下取消摘要，但不臆测官方退出码或保存正文。
        result = RunResult(
            agent=spec.name, account=account.name, model=request.model, status="cancelled",
            duration_seconds=time.monotonic() - started,
        )
        raise
    finally:
        store.release(lease, result)
    return result
