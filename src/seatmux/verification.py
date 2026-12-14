"""Official user OAuth verification; keeps only an allowlisted summary and never reads authentication files."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from seatmux.adapters.registry import AGENTS, get_agent, resolve_executable, validate_account
from seatmux.models import Account, RunRequest, SeatMuxError
from seatmux.runtime import build_environment, official_command, redact, run_process

_TTL = 300.0
_POLICY = "oauth-only-v1"
_METHODS = {"claude.ai", "chatgpt", "oauth-personal"}
_MESSAGES = {
    "auth_required": "Not signed in; complete official OAuth authorization in this independent profile.",
    "auth_mode_forbidden": "Not an allowed official user OAuth; API/third-party authentication is blocked.",
    "auth_mode_unverified": "Cannot confirm personal OAuth; complete official authorization explicitly and verify again.",
    "oauth_profile_required": "Legacy current sessions are kept for record only; create an independent OAuth account.",
    "oauth_env_forbidden": "OAuth-only does not accept authentication environment overrides; create an independent OAuth registration.",
    "oauth_config_conflict": "The profile has incompatible authentication/routing configuration; it will not fall back to an API.",
    "auth_probe_failed": "Official OAuth check failed; check the CLI version or official sign-in state.",
    "auth_status_unknown": "Unrecognized official status output; exit code 0 was not treated as authenticated.",
    "timeout": "Official check timed out; this check's owned processes were reaped.",
    "output_limit": "Official check output exceeded the limit; this check was stopped.",
    "profile_missing": "No independent profile yet; complete this account's official sign-in first.",
    "agent_not_installed": "Official CLI not found; install it following the official instructions.",
}


def snapshot(status="unverified", *, checked_at=None, auth_method=None, code=None, error=None):
    return {
        "status": status, "checked_at": checked_at, "ttl": _TTL, "source": "official-cli",
        "auth_policy": _POLICY, "auth_method": auth_method, "native_exit_code": code,
        "error": {"code": error, "message": _MESSAGES.get(error, "Official OAuth check did not pass.")}
        if error else None,
    }


def public_verification(data=None):
    result = dict(data or snapshot())
    if result.get("auth_policy") != _POLICY:
        method = result.get("auth_method")
        forbidden = method not in _METHODS and method not in {None, "official-session"}
        result.update(status="blocked" if forbidden else "unverified", error={
            "code": "auth_mode_forbidden" if forbidden else "auth_mode_unverified",
            "message": _MESSAGES["auth_mode_forbidden" if forbidden else "auth_mode_unverified"],
        })
    at = result.get("checked_at")
    result["fresh"] = bool(
        result.get("auth_policy") == _POLICY and result["status"] != "unverified"
        and isinstance(at, (int, float)) and 0 <= time.time() - at < _TTL
    )
    result["oauth_verified"] = bool(
        result["fresh"] and result["status"] == "authenticated"
        and result.get("auth_method") in _METHODS
    )
    return result


def oauth_accepted(data):
    return public_verification(data).get("oauth_verified", False)


def invalidate_verification(store, name):
    store.invalidate_auth(name)
    store.save_verification(name, snapshot(checked_at=time.time()))


def parse_auth_status(agent, process, checked_at, *, profile=None):
    code = process.returncode
    if process.status != "completed":
        return snapshot("error", checked_at=checked_at, code=code, error=process.status)
    if agent == "claude":
        try:
            data = json.loads(process.stdout)
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            logged_in, method = data.get("loggedIn"), data.get("authMethod")
            if logged_in is True and code == 0:
                if method != "claude.ai" or data.get("apiProvider") != "firstParty":
                    return snapshot("blocked", checked_at=checked_at, code=code,
                                    error="auth_mode_forbidden")
                directory = data.get("configDirectory")
                if profile is not None and (not isinstance(directory, str)
                                           or Path(directory).resolve() != Path(profile).resolve()):
                    return snapshot("error", checked_at=checked_at, code=code,
                                    error="auth_mode_unverified")
                return snapshot("authenticated", checked_at=checked_at, code=code, auth_method=method)
            if logged_in is False and code == 1:
                return snapshot("unauthenticated", checked_at=checked_at, code=code,
                                error="auth_required")
    elif agent == "codex":
        # Accept only a complete official classification; multiple sign-in lines or unknown prefixes fail, and masked keys are never forwarded.
        output = (process.stdout + "\n" + process.stderr).strip()
        if code == 0 and output == "Logged in using ChatGPT":
            return snapshot("authenticated", checked_at=checked_at, code=code, auth_method="chatgpt")
        if code == 0 and re.search(r"Logged in using", output):
            return snapshot("blocked", checked_at=checked_at, code=code, error="auth_mode_forbidden")
        if code == 1 and output == "Not logged in":
            return snapshot("unauthenticated", checked_at=checked_at, code=code, error="auth_required")
    return snapshot("error", checked_at=checked_at, code=code,
                    error="auth_status_unknown" if code == 0 else "auth_probe_failed")


async def probe_account(spec, account, *, state_home, protected_paths=(), cwd=None, timeout=20.0):
    """The caller holds the lease; do not reserve again here or substitute a snapshot for the official check."""
    started = time.time()
    validate_account(spec, account, state_home=state_home, protected_paths=protected_paths)
    env = build_environment(spec, account)
    if spec.name == "antigravity":
        from seatmux.adapters.acp import execute_acp

        result = await execute_acp(
            official_command(spec, account, ("acp",)),
            RunRequest(agent=spec.name, account=account.name, prompt="", cwd=str(state_home),
                       timeout=timeout), account, env, state_home=state_home,
            protected_paths=protected_paths, probe=True,
        )
        data = snapshot(
            "authenticated" if result.status == "success" else "error", checked_at=started,
            auth_method="oauth-personal" if result.status == "success" else None,
            code=result.native_exit_code,
            error=None if result.status == "success" else (result.error or {}).get(
                "code", "auth_mode_unverified"),
        )
        if data["error"] and (result.error or {}).get("phase"):
            data["error"]["phase"] = result.error["phase"]
        return data
    args = ("auth", "status") if spec.name == "claude" else ("login", "status")
    process = await run_process(
        official_command(spec, account, args, cwd=cwd), cwd=str(cwd or state_home), env=env,
        timeout=timeout, max_output_bytes=65536,
    )
    return parse_auth_status(spec.name, process, started, profile=account.profile)


async def verify_account(store, name, *, quota_pool=None, timeout=20.0):
    pool = getattr(quota_pool, "verifications", None)
    if pool is not None:
        return await pool.query(name, timeout=timeout)
    return await _verify_account(store, name, timeout=timeout)


async def _verify_account(store, name, *, timeout=20.0, epoch=None):
    from seatmux.operations import protected_paths

    epoch = store.auth_epoch(name) if epoch is None else epoch
    account = store.account(name)
    spec = get_agent(account.agent)
    started, lease = time.time(), None
    try:
        validate_account(spec, account, state_home=store.home, protected_paths=protected_paths(store))
        _, lease = store.reserve(spec.name, "auth-check", account.name,
                                 purpose="observe" if spec.name == "antigravity" else "run")
        result = await probe_account(spec, account, state_home=store.home,
                                     protected_paths=protected_paths(store), timeout=timeout)
        result["checked_at"] = started
        store.save_verification(name, result, epoch=epoch)
    except SeatMuxError as exc:
        if exc.code in {"account_busy", "account_disabled"}:
            raise
        status = "unauthenticated" if exc.code == "profile_missing" else "blocked"
        store.save_verification(name, snapshot(status, checked_at=started, error=exc.code), epoch=epoch)
    finally:
        if lease is not None:
            store.release(lease)
    return public_verification(store.verification(name))


class VerificationPool:
    """Shares the check budget with quota; verifications for the same account and generation are coalesced."""

    def __init__(self, home, budget):
        from seatmux.checks import SharedChecks
        self.home = home
        self.shared = SharedChecks(budget)

    async def query(self, name, *, timeout=20.0):
        from seatmux.store import Store
        store = Store(self.home)
        try:
            epoch = store.auth_epoch(name)
        finally:
            store.close()

        async def operation():
            async with self.shared.semaphore:
                store = Store(self.home)
                try:
                    return await _verify_account(store, name, timeout=timeout, epoch=epoch)
                finally:
                    store.close()

        return await self.shared.call(name, (epoch, timeout), operation)

    async def close(self):
        await self.shared.close()


async def detect_installations(name=None):
    """Check only the version; neither generates a task nor claims sign-in."""
    specs = [get_agent(name)] if name else list(AGENTS.values())
    rows = []
    for spec in specs:
        row = {"agent": spec.name, "installed": False, "version": None,
               "error": None, "checked_at": time.time()}
        try:
            process = await run_process(
                [resolve_executable(spec), "--version"], cwd=str(Path.cwd()),
                env=build_environment(spec, Account("doctor", spec.name, mode="current")),
                timeout=5, max_output_bytes=65536,
            )
            row["installed"] = process.status == "completed" and process.returncode == 0
            row["version"] = redact(process.stdout.strip()[:150]) if row["installed"] else None
            row["error"] = None if row["installed"] else "version_probe_failed"
        except (SeatMuxError, OSError) as exc:
            row["error"] = exc.code if isinstance(exc, SeatMuxError) else "spawn_failed"
        rows.append(row)
    return rows
