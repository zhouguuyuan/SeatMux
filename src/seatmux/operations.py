"""Account, quota, and execution operations shared by the CLI and local frontend; no authentication secrets are handled."""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from dataclasses import asdict, replace
from pathlib import Path

from seatmux.adapters.native import execute_native, query_quota
from seatmux.adapters.registry import AGENTS, get_agent
from seatmux.checks import CheckBudget, SharedChecks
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
    max_parallel=None,
    allowed_env=(),
    require_supported=False,
):
    spec = get_agent(agent)
    if mode != "managed":
        raise SeatMuxError("oauth_profile_required", "Only independent managed OAuth accounts are supported; new current bindings are no longer added.")
    if allowed_env:
        raise SeatMuxError("oauth_env_forbidden", "OAuth-only does not accept authentication environment overrides.")
    if max_parallel is None:
        max_parallel = 0 if spec.name == "antigravity" else 1
    if require_supported and mode == "managed" and not managed_supported(spec):
        raise SeatMuxError(
            "auth_isolation_unavailable", "Independent authentication isolation for this agent is unverified; multiple aliases cannot count as multiple accounts"
        )
    if mode == "current" and profile:
        raise SeatMuxError("invalid_arguments", "current and profile are mutually exclusive", 2)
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

    isolation = {}
    for account, verification, quotas in store.account_snapshots():
        spec = AGENTS.get(account.agent)
        key = account.agent, account.mode
        if key not in isolation:
            isolation[key] = isolation_kind(spec, current=account.mode == "current") if spec else "unsupported"
        snapshots = []
        for group in ("gemini", "3p") if account.agent == "antigravity" else ():
            q = quotas.get(group) or QuotaSnapshot(
                account.name, group, observed_at=0.0, ttl=0.0, error="not_measured"
            )
            snapshots.append(dict(asdict(q), available=q.available(), fresh=q.is_fresh()))
        rows.append(
            dict(
                asdict(account),
                inflight=inflight.get(account.name, 0),
                profile_isolation=isolation[key],
                supported=spec is not None,
                oauth_supported=bool(spec and account.mode == "managed" and not account.allowed_env),
                identity="unverified",
                verification=public_verification(verification),
                quotas=snapshots,
            )
        )
    return rows


class QuotaPool(SharedChecks):
    """Shared check budget; quota checks use no generation slot, while active sign-in remains exclusive."""

    def __init__(self, home, concurrency=None, *, budget=None):
        self.home = Path(home)
        if concurrency is None:
            from seatmux.settings import read_settings
            concurrency = read_settings(home)["check_parallelism"]
        if type(concurrency) is not int or concurrency < 1:
            raise ValueError("quota concurrency must be a positive integer")
        super().__init__(budget or CheckBudget(concurrency))

    async def query(self, spec, account, group, protected):
        store = Store(self.home)
        try:
            epoch = store.auth_epoch(account.name)
        finally:
            store.close()
        results = await self.call((account.name, "usage"), epoch,
                                  lambda: self._query(spec, account, group, protected, epoch))
        return results.get(group) or QuotaSnapshot(account.name, group, error="quota_unavailable")

    async def _query(self, spec, account, group, protected, epoch):
        async with self.semaphore:
            store = Store(self.home)
            lease = None
            observed = {}
            started = time.time()
            try:
                try:
                    if store.auth_epoch(account.name) != epoch:
                        raise SeatMuxError("account_changed", "Account state changed; query again")
                    if spec.quota_supported:
                        _, lease = store.reserve(spec.name, group, account.name, purpose="observe")
                    snapshot = await query_quota(
                        spec, account, group, str(Path.cwd()),
                        state_home=self.home, protected_paths=protected,
                        on_snapshot=lambda item: observed.update({item.group: item}),
                    )
                except SeatMuxError as exc:
                    snapshot = QuotaSnapshot(account.name, group, error=exc.code)
                    if exc.code == "account_busy":
                        return {item: replace(snapshot, group=item) for item in ("gemini", "3p")}
                except Exception:
                    snapshot = QuotaSnapshot(account.name, group, error="quota_probe_failed")
                if not observed and spec.name == "antigravity" and snapshot.error:
                    for item in ("gemini", "3p"):
                        observed[item] = replace(snapshot, group=item)
                else:
                    observed.setdefault(group, snapshot)
                results = {}
                for item, value in observed.items():
                    value = replace(value, checked_at=started, observed_at=min(value.observed_at, started))
                    saved = store.save_quota(value, epoch=epoch)
                    results[item] = (store.quota(account.name, item) or value) if saved else replace(
                        value, error="account_changed", check_error="account_changed")
                return results
            finally:
                if lease is not None:
                    store.release(lease)
                store.close()


async def refresh_quotas(store, spec, group, names=None, *, pool=None, on_progress=None):
    if spec.name == "antigravity" and group not in {"gemini", "3p"}:
        raise SeatMuxError("unknown_quota_group", "Antigravity quota group must be gemini or 3p")
    if names:
        for name in names:
            if store.account(name).agent != spec.name:
                raise SeatMuxError("account_agent_mismatch", "Account does not belong to the selected agent")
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
                "success" if snapshot.error is None and snapshot.windows else "error",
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


async def reserve_request(store, request: RunRequest, *, quota_pool=None, require_quota=True, exclude=()):
    """Tasks and interactive model sessions share official refresh and atomic leases; no separate selector exists."""
    spec = get_agent(request.agent)
    if (request.workspace_include or request.workspace_exclude) and (
        spec.name != "antigravity" or spec.backend not in {"native", "acp"}
    ):
        raise SeatMuxError(
            "workspace_options_unsupported", "Workspace include/exclude is supported only for Linux/bwrap managed agy"
        )
    if not math.isfinite(request.timeout) or request.timeout <= 0:
        raise SeatMuxError("invalid_timeout", "timeout must be a finite positive number", 2)
    cwd = Path(request.cwd).expanduser().absolute()
    if not cwd.is_dir():
        raise SeatMuxError("invalid_cwd", "Working directory does not exist", 2)
    if not request.prompt.strip():
        raise SeatMuxError("prompt_required", "Task cannot be empty", 2)
    request = replace(request, agent=spec.name, cwd=str(cwd))
    if request.account == "auto":
        group = model_group(spec.name, request.model)
        if spec.quota_supported:
            now = time.time()
            stale = set()
            for candidate in store.accounts(spec.name):
                if not candidate.enabled:
                    continue
                snapshot = store.quota(candidate.name, group)
                if snapshot is None or not snapshot.is_fresh(now):
                    stale.add(candidate.name)
            if stale:
                await refresh_quotas(store, spec, group, stale, pool=quota_pool)
    account, lease = select_account(
        store, request, require_quota=require_quota or spec.quota_supported, exclude=exclude,
    )
    return spec, request, account, lease


async def _reserve_gateway(store, request, quota_pool, deadline):
    """Only the preparation phase examines accounts; business execution never enters this loop."""
    from seatmux.verification import oauth_accepted, probe_account

    spec = get_agent(request.agent)
    if spec.quota_supported or spec.backend != "native":
        return await reserve_request(store, request, quota_pool=quota_pool)
    rejected = {}
    configuration_errors = {"invalid_profile", "profile_missing", "oauth_config_conflict", "agent_not_installed"}
    while True:
        try:
            spec, prepared, account, lease = await reserve_request(
                store, request, quota_pool=quota_pool, require_quota=False, exclude=rejected,
            )
        except SeatMuxError as exc:
            name = getattr(exc, "account_name", None)
            if name is not None and name not in rejected and exc.code in configuration_errors:
                rejected[name] = exc.code
                continue
            if rejected and exc.code == "no_eligible_account":
                reasons = ", ".join(f"{name}: {reason}" for name, reason in rejected.items())
                raise SeatMuxError("no_available_account", "Official authentication verification found no usable account: " + reasons) from exc
            raise
        accepted = False
        try:
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError
            verification = await probe_account(
                spec, account, state_home=store.home, protected_paths=protected_paths(store),
                cwd=prepared.cwd, timeout=min(20.0, deadline - asyncio.get_running_loop().time()),
            )
            store.save_verification(account.name, verification)
            accepted = oauth_accepted(verification)
            if accepted:
                return spec, prepared, account, lease
            rejected[account.name] = (verification.get("error") or {}).get("code", "auth_unknown")
        except SeatMuxError as exc:
            if exc.code not in configuration_errors:
                raise
            # Verification has not delivered the business prompt; a missing account-specific CLI must not block other valid candidates.
            rejected[account.name] = exc.code
        finally:
            if not accepted:
                store.release(lease)


async def run_request(store, request: RunRequest, *, quota_pool=None, gateway=False,
                      permission_handler=None):
    if not math.isfinite(request.timeout) or request.timeout <= 0:
        raise SeatMuxError("invalid_timeout", "timeout must be a finite positive number", 2)
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + request.timeout
    try:
        async with asyncio.timeout_at(deadline):
            if gateway:
                spec, request, account, lease = await _reserve_gateway(store, request, quota_pool, deadline)
            else:
                spec, request, account, lease = await reserve_request(
                    store, request, quota_pool=quota_pool,
                )
    except TimeoutError as exc:
        # No execution account yet; follow the error path and never fabricate an account=auto task result.
        raise SeatMuxError("timeout", "Task deadline reached before account selection finished.") from exc
    result = None
    try:
        if loop.time() >= deadline:
            raise TimeoutError
        if spec.backend == "native":
            from seatmux.verification import oauth_accepted, probe_account

            verification = None
            if not gateway:
                verification = await probe_account(
                    spec, account, state_home=store.home, protected_paths=protected_paths(store),
                    cwd=request.cwd, timeout=min(20.0, deadline - loop.time()),
                )
                store.save_verification(account.name, verification)
            if loop.time() >= deadline or ((verification or {}).get("error") or {}).get("code") == "timeout":
                raise TimeoutError
            if verification is not None and not oauth_accepted(verification):
                result = RunResult(agent=spec.name, account=account.name, model=request.model,
                                   error=verification["error"])
            else:
                result = await execute_native(
                    spec, account, request,
                    state_home=store.home, protected_paths=protected_paths(store),
                    deadline=deadline,
                )
        else:
            from seatmux.adapters.acp import execute_acp

            result = await execute_acp(
                official_command(spec, account, spec.run_args), request, account,
                build_environment(spec, account), state_home=store.home,
                protected_paths=protected_paths(store), deadline=deadline,
                permission_handler=permission_handler,
            )
    except TimeoutError:
        result = RunResult(agent=spec.name, account=account.name, model=request.model,
                           status="timeout", error={"code": "timeout", "message": "Task deadline reached."})
    except asyncio.CancelledError:
        # An execution attempt holding a lease leaves a cancellation summary, without guessing the official exit code or saving content.
        result = RunResult(agent=spec.name, account=account.name, model=request.model,
                           status="cancelled")
        raise
    finally:
        if result is not None:
            result.duration_seconds = loop.time() - started
        store.release(lease, result)
    return result
