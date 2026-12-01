"""CLI与本机前端共用的账号、配额和执行操作；不处理认证秘密。"""

from __future__ import annotations

import math
import uuid
from dataclasses import asdict, replace
from pathlib import Path

from seatmux.adapters.native import execute_native, query_quota
from seatmux.adapters.registry import get_agent, resolve_executable
from seatmux.models import Account, QuotaSnapshot, RunRequest, SeatMuxError, model_group
from seatmux.runtime import build_environment
from seatmux.selector import select_account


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
    if mode not in {"managed", "current"}:
        raise SeatMuxError("invalid_account_mode", "账号模式必须为managed或current")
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
    if spec.name == "antigravity" and mode == "managed":
        if max_parallel != 1:
            raise SeatMuxError("invalid_parallel_limit", "agy隔离profile的max-parallel必须为1")
        if Path(target).resolve() != (store.home / "profiles" / name).resolve():
            raise SeatMuxError(
                "invalid_profile", "agy独立账号必须使用SeatMux专属profiles/账号名目录"
            )
    store.add_account(account)
    return store.account(name)


def account_rows(store):
    inflight = store.inflight()
    rows = []
    for account in store.accounts():
        spec = get_agent(account.agent)
        snapshots = []
        for group in ("gemini", "3p") if spec.name == "antigravity" else ():
            q = store.quota(account.name, group) or QuotaSnapshot(
                account.name, group, error="not_measured"
            )
            snapshots.append(dict(asdict(q), available=q.available()))
        rows.append(
            dict(
                asdict(account),
                inflight=inflight.get(account.name, 0),
                profile_isolation=isolation_kind(spec, current=account.mode == "current"),
                identity="unverified",
                quotas=snapshots,
            )
        )
    return rows


async def refresh_quotas(store, spec, group, names=None):
    if spec.name == "antigravity" and group not in {"gemini", "3p"}:
        raise SeatMuxError("unknown_quota_group", "Antigravity配额组必须为gemini或3p")
    if names:
        for name in names:
            if store.account(name).agent != spec.name:
                raise SeatMuxError("account_agent_mismatch", "账号不属于所选Agent")
    snapshots = []
    protected = protected_paths(store)
    for account in store.accounts(spec.name):
        if names and account.name not in names:
            continue
        if not account.enabled and not names:
            continue
        lease = None
        try:
            if spec.quota_supported:
                _, lease = store.reserve(spec.name, group, account.name)
            snapshot = await query_quota(
                spec,
                account,
                group,
                str(Path.cwd()),
                state_home=store.home,
                protected_paths=protected,
            )
        except SeatMuxError as exc:
            snapshot = QuotaSnapshot(account.name, group, error=exc.code)
            if exc.code == "account_busy":
                snapshots.append(snapshot)
                continue
        finally:
            if lease is not None:
                store.release(lease)
        store.save_quota(snapshot)
        snapshots.append(snapshot)
    return snapshots


async def run_request(store, request: RunRequest):
    spec = get_agent(request.agent)
    if (request.workspace_include or request.workspace_exclude) and (
        spec.name != "antigravity" or spec.backend != "native"
    ):
        raise SeatMuxError(
            "workspace_options_unsupported", "工作区include/exclude只支持Linux/bwrap managed agy"
        )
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
                await refresh_quotas(store, spec, group, stale)
    account, lease = select_account(store, request)
    result = None
    try:
        if spec.backend == "native":
            result = await execute_native(
                spec,
                account,
                request,
                state_home=store.home,
                protected_paths=protected_paths(store),
            )
        else:
            from seatmux.adapters.acp import execute_acp

            result = await execute_acp(
                [resolve_executable(spec, account), *spec.run_args],
                request,
                account,
                build_environment(spec, account),
            )
    finally:
        store.release(lease, result)
    return result
