"""Native CLI adapter; only the optional direct quota query reads credentials, while sign-in, generation, and token write-back remain with the official CLI."""

from __future__ import annotations

import json
import re
import signal
import time

from seatmux.adapters.registry import validate_account
from seatmux.models import (
    Account,
    AgentSpec,
    QuotaSnapshot,
    RunRequest,
    RunResult,
    SeatMuxError,
)
from seatmux.runtime import build_environment, official_command, redact, run_process


def native_command(
    spec: AgentSpec, account: Account, request: RunRequest
) -> tuple[list[str], str | None]:
    argv = official_command(spec, account, spec.run_args, cwd=request.cwd)
    stdin = request.prompt
    if request.model:
        if not spec.model_flag:
            raise SeatMuxError("model_selection_unsupported", f"{spec.name} has no confirmed model parameter")
        argv.extend([spec.model_flag, request.model])
    if spec.name == "codex":
        argv.append("-")
    elif spec.name == "antigravity":
        # In 1.5.20, print consumes the next argument; the equals form avoids swallowing --output-format.
        argv[argv.index("--print")] = "--print=" + request.prompt
        stdin = None
    elif spec.name == "gemini":
        # Official Gemini treats stdin as context; pass the task explicitly with -p.
        argv[argv.index("")] = request.prompt
        stdin = None
    elif spec.name in {"cursor", "amp"}:
        argv.append(request.prompt)
        stdin = None
    return argv, stdin


def _failure(result: RunResult, code: str, message: str, status: str = "error") -> RunResult:
    result.status = status
    result.response = redact(result.response)
    result.error = {"code": code, "message": redact(message)}
    return result


def _error_detail(value) -> str:
    """Extract only official error fields; full events or tool input are never used as diagnostics."""
    if isinstance(value, str):
        return redact(value).strip()[-800:]
    if isinstance(value, dict):
        return _error_detail(value.get("message"))
    if isinstance(value, list):
        return "; ".join(filter(None, (_error_detail(item) for item in value[-3:])))
    return ""


def _reported_failure(result: RunResult, message: str) -> RunResult:
    if result.status == "cancelled" or result.native_exit_code == -signal.SIGINT:
        return _failure(result, "cancelled", message, "cancelled")
    if re.search(
        r"authentication required|not logged in|please[^\n]*log.?in|unauthenticated",
        message, re.I,
    ):
        return _failure(result, "auth_required", message)
    if result.status == "permission_required" or re.search(
        r"permission[^\n]*(?:denied|required)|approval[^\n]*required", message, re.I,
    ):
        return _failure(result, "permission_required", message, "permission_required")
    return _failure(result, "native_error", message)


def parse_native_output(agent: str, output: str, account: str, model: str | None) -> RunResult:
    result = RunResult(agent=agent, account=account, model=model)
    try:
        payload = json.loads(output)
        events = payload if isinstance(payload, list) else [payload]
    except (ValueError, TypeError):
        try:
            events = [json.loads(line) for line in output.splitlines() if line.strip()]
        except (ValueError, TypeError):
            return _failure(
                result, "invalid_output", "Official CLI returned no recognizable JSON; plain text is never passed off as success"
            )
    if not events or any(not isinstance(event, dict) for event in events):
        return _failure(result, "invalid_output", "Official CLI returned an invalid event structure")

    if agent == "codex":
        completed = False
        for event in events:
            kind = event.get("type")
            if kind == "thread.started":
                result.session_id = event.get("thread_id")
            elif kind == "item.completed":
                item = event.get("item", {})
                if not isinstance(item, dict):
                    return _failure(result, "invalid_output", "Unrecognized Codex item structure")
                if item.get("type") == "agent_message":
                    text = item.get("text", "")
                    if not isinstance(text, str):
                        return _failure(result, "invalid_output", "Codex message is not text")
                    result.response += text
            elif kind == "turn.completed":
                completed = True
                result.usage = event.get("usage")
            elif kind in ("turn.failed", "error"):
                detail = _error_detail(event.get("error")) or _error_detail(event.get("message"))
                return _reported_failure(result, "Codex reported task failure: " + (detail or "no official error description"))
        if not completed:
            return _failure(
                result, "incomplete_output", "No Codex turn.completed received; the task is not considered complete"
            )
        result.status = "success"
        return result

    finals = [event for event in events if event.get("type") == "result"]
    envelope = finals[-1] if finals else events[-1]
    if isinstance(envelope.get("result"), dict):
        envelope = envelope["result"]
    result.session_id = envelope.get("conversation_id") or envelope.get("session_id")
    result.usage = envelope.get("usage") or envelope.get("stats")
    response = envelope.get("response", envelope.get("result"))
    if isinstance(response, str):
        result.response = response
    if envelope.get("permission_denials"):
        return _failure(
            result, "permission_required", "Official CLI reported a tool permission that was not approved", "permission_required"
        )
    subtype = envelope.get("subtype", "success")
    if envelope.get("is_error") or envelope.get("error") or (agent == "claude" and subtype != "success"):
        detail = (_error_detail(envelope.get("error"))
                  or _error_detail(envelope.get("errors")) or _error_detail(response))
        reason = "Official CLI reported a task error" if subtype == "success" else f"Official CLI did not complete successfully ({_error_detail(subtype)})"
        return _reported_failure(result, reason + ": " + (detail or "no official error description; nothing was replayed automatically"))
    status = envelope.get("status")
    if status in ("WAITING", "RUNNING"):
        return _failure(
            result, "incomplete_output", "Official task is still waiting or running", "permission_required"
        )
    if status in ("CANCELED", "INTERRUPTED"):
        return _failure(result, "cancelled", "Official task was cancelled", "cancelled")
    if status is not None and status != "SUCCESS":
        detail = _error_detail(envelope.get("errors")) or _error_detail(response)
        return _reported_failure(result, "Official task did not complete successfully: " + (detail or "no official error description"))
    known_final = (
        bool(finals)
        or status == "SUCCESS"
        or (agent in {"gemini", "cursor"} and isinstance(response, str))
    )
    if not known_final:
        return _failure(result, "incomplete_output", "Missing a confirmable final result event")
    result.status = "success"
    return result


async def execute_native(
    spec: AgentSpec, account: Account, request: RunRequest, *, state_home=None, protected_paths=(),
    deadline=None,
) -> RunResult:
    started = time.monotonic()
    deadline = started + request.timeout if deadline is None else deadline
    isolated = spec.name == "antigravity" and account.mode == "managed"
    if (request.workspace_include or request.workspace_exclude) and not isolated:
        raise SeatMuxError(
            "workspace_options_unsupported", "Workspace include/exclude is supported only for Linux/bwrap managed agy"
        )
    validate_account(spec, account, state_home=state_home, protected_paths=protected_paths)
    argv, stdin = native_command(spec, account, request)
    env, cwd = build_environment(spec, account), request.cwd
    if isolated:
        from seatmux.adapters.agy_isolation import prepare_agy_launch

        argv, env, cwd = prepare_agy_launch(
            account,
            argv,
            state_home=state_home,
            workspace=request.cwd,
            protected_paths=protected_paths,
            workspace_include=request.workspace_include,
            workspace_exclude=request.workspace_exclude,
        )
    process = await run_process(
        argv,
        cwd=cwd,
        env=env,
        input_text=stdin,
        timeout=request.timeout,
        umask=0o077 if isolated else -1,
        deadline=deadline,
    )
    parsed = parse_native_output(spec.name, process.stdout, account.name, request.model)
    parsed.native_exit_code = process.returncode
    parsed.duration_seconds = time.monotonic() - started
    if process.status != "completed":
        reason = {"timeout": "Official CLI exceeded the task time limit; owned processes were reaped",
                  "output_limit": "Official CLI output exceeded the safety limit; execution stopped and owned processes were reaped"}
        return _failure(parsed, process.status, reason.get(process.status,
                        f"Official CLI run did not complete: {process.status}"), process.status)
    if process.returncode != 0:
        details = []
        if parsed.error and parsed.error["code"] not in {"invalid_output", "incomplete_output"}:
            details.append(parsed.error["message"])
        if process.stderr.strip():
            details.append(_error_detail(process.stderr))
        elif parsed.error and parsed.error["code"] == "invalid_output" and process.stdout.strip():
            details.append(_error_detail(process.stdout))
        if process.returncode is not None and process.returncode < 0:
            try:
                stopped = f"Official CLI was terminated by signal {signal.Signals(-process.returncode).name}"
            except ValueError:
                stopped = f"Official CLI was terminated by signal {-process.returncode}"
        else:
            stopped = f"Official CLI failed (exit code {process.returncode})"
        return _reported_failure(parsed, stopped + ": " +
                                 ("; ".join(details) or "no error output provided; check the official CLI logs and version"))
    if re.search(
        r"permission[^\n]*(?:denied|required)|approval[^\n]*required", process.stderr, re.I
    ):
        return _failure(
            parsed, "permission_required", "Official CLI has an unapproved tool permission", "permission_required"
        )
    return parsed


def parse_quota(payload: str, account: str, group: str, ttl: float = 120) -> QuotaSnapshot:
    """Accept only a verifiable official usage-command envelope, never model-generated balance text."""
    from seatmux.adapters.agy_quota import parse_groups

    try:
        data = json.loads(payload)
        command = data["command"]
        if data.get("status") != "SUCCESS" or command.get("name") != "usage":
            raise ValueError("not an official usage result")
        return parse_groups(command["data"]["groups"], account, group, ttl)
    except (ValueError, KeyError, TypeError, AttributeError):
        return QuotaSnapshot(account, group, ttl=ttl, error="quota_unavailable")


async def query_quota(
    spec: AgentSpec,
    account: Account,
    group: str,
    cwd: str,
    timeout=20.0,
    *,
    state_home=None,
    protected_paths=(),
    on_snapshot=None,
):
    validate_account(spec, account, state_home=state_home, protected_paths=protected_paths)
    if not spec.quota_supported:
        return QuotaSnapshot(account.name, group, error="quota_query_unsupported")
    env = build_environment(spec, account)
    if spec.name == "antigravity":
        from seatmux.adapters.agy_quota import query
        from seatmux.runtime import validate_oauth_config
        from seatmux.settings import read_settings

        validate_oauth_config(spec, account)
        if read_settings(state_home)["quota_transport"] == "auto":
            results = await query(account, env=env, timeout=timeout)
            if results is not None:
                if on_snapshot is not None:
                    for result in results.values():
                        on_snapshot(result)
                return results.get(group) or QuotaSnapshot(account.name, group,
                                                           error="quota_group_unavailable")
    argv = official_command(spec, account, ("--output-format", "json", "-p", "/usage"))
    isolated = spec.name == "antigravity" and account.mode == "managed"
    if isolated:
        from seatmux.adapters.agy_isolation import prepare_agy_launch

        argv, env, cwd = prepare_agy_launch(
            account,
            argv,
            state_home=state_home,
            protected_paths=protected_paths,
            private_runtime=True,
        )
        # Queries do not perform binary upgrades; the private tmpfs does not keep the updater's 15-minute debounce marker.
        env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    process = await run_process(
        argv,
        cwd=cwd,
        env=env,
        timeout=timeout,
        umask=0o077 if isolated else -1,
    )
    if process.status != "completed" or process.returncode != 0:
        code = (
            "auth_required"
            if re.search(
                r"authentication required|not logged in|unauthenticated", process.stderr, re.I
            )
            else process.status if process.status != "completed" else "quota_probe_failed"
        )
        if isolated:
            from seatmux.adapters.agy_isolation import launch_error
            code = launch_error(process.stderr) or code
        result = QuotaSnapshot(account.name, group, error=code)
        if on_snapshot is not None:
            for item in ("gemini", "3p"):
                on_snapshot(QuotaSnapshot(account.name, item, error=code))
        return result
    results = {item: parse_quota(process.stdout, account.name, item) for item in ("gemini", "3p")}
    if on_snapshot is not None:
        for result in results.values():
            on_snapshot(result)
    return results.get(group) or parse_quota(process.stdout, account.name, group)
