"""原生CLI适配：认证、网络请求和token刷新均由官方程序执行。"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import Any

from seatmux.adapters.registry import resolve_executable, validate_account
from seatmux.models import (
    Account,
    AgentSpec,
    QuotaSnapshot,
    QuotaWindow,
    RunRequest,
    RunResult,
    SeatMuxError,
)
from seatmux.runtime import build_environment, redact, run_process


def native_command(
    spec: AgentSpec, account: Account, request: RunRequest
) -> tuple[list[str], str | None]:
    executable = resolve_executable(spec, account)
    argv = [executable, *spec.run_args]
    stdin = request.prompt
    if request.model:
        if not spec.model_flag:
            raise SeatMuxError("model_selection_unsupported", f"{spec.name}没有已确认的模型参数")
        argv.extend([spec.model_flag, request.model])
    if spec.name == "codex":
        argv.append("-")
    elif spec.name == "antigravity":
        # 1.5.20的print会消费下一参数；等号形式避免误吃--output-format。
        argv[argv.index("--print")] = "--print=" + request.prompt
        stdin = None
    elif spec.name == "gemini":
        # Gemini官方将stdin作为上下文；用显式-p传递任务。
        argv[argv.index("")] = request.prompt
        stdin = None
    elif spec.name in {"cursor", "amp"}:
        argv.append(request.prompt)
        stdin = None
    return argv, stdin


def _failure(result: RunResult, code: str, message: str, status: str = "error") -> RunResult:
    result.status = status
    result.error = {"code": code, "message": redact(message)}
    return result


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
                result, "invalid_output", "官方CLI未返回可识别的JSON；不会把普通文本冒充成功"
            )
    if not events or any(not isinstance(event, dict) for event in events):
        return _failure(result, "invalid_output", "官方CLI返回了无效事件结构")

    if agent == "codex":
        completed = False
        for event in events:
            kind = event.get("type")
            if kind == "thread.started":
                result.session_id = event.get("thread_id")
            elif kind == "item.completed":
                item = event.get("item", {})
                if not isinstance(item, dict):
                    return _failure(result, "invalid_output", "Codex item结构不可识别")
                if item.get("type") == "agent_message":
                    text = item.get("text", "")
                    if not isinstance(text, str):
                        return _failure(result, "invalid_output", "Codex消息不是文本")
                    result.response += text
            elif kind == "turn.completed":
                completed = True
                result.usage = event.get("usage")
            elif kind in ("turn.failed", "error"):
                return _failure(result, "native_error", "Codex报告任务失败；请查看官方会话诊断")
        if not completed:
            return _failure(
                result, "incomplete_output", "没有收到Codex turn.completed，不判定任务完成"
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
            result, "permission_required", "官方CLI报告有工具权限未获批准", "permission_required"
        )
    if envelope.get("is_error") or envelope.get("error"):
        return _failure(result, "native_error", "官方CLI报告任务错误；没有自动重放")
    status = envelope.get("status")
    if status in ("WAITING", "RUNNING"):
        return _failure(
            result, "incomplete_output", "官方任务仍在等待或运行", "permission_required"
        )
    if status in ("CANCELED", "INTERRUPTED"):
        return _failure(result, "cancelled", "官方任务已取消", "cancelled")
    if status is not None and status != "SUCCESS":
        return _failure(result, "native_error", "官方任务未成功完成")
    known_final = (
        bool(finals)
        or status == "SUCCESS"
        or (agent in {"gemini", "cursor"} and isinstance(response, str))
    )
    if not known_final:
        return _failure(result, "incomplete_output", "缺少可确认的最终结果事件")
    result.status = "success"
    return result


async def execute_native(
    spec: AgentSpec, account: Account, request: RunRequest, *, state_home=None, protected_paths=()
) -> RunResult:
    isolated = spec.name == "antigravity" and account.mode == "managed"
    if (request.workspace_include or request.workspace_exclude) and not isolated:
        raise SeatMuxError(
            "workspace_options_unsupported", "工作区include/exclude只支持Linux/bwrap managed agy"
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
    started = time.monotonic()
    process = await run_process(
        argv,
        cwd=cwd,
        env=env,
        input_text=stdin,
        timeout=request.timeout,
        umask=0o077 if isolated else -1,
    )
    result = RunResult(agent=spec.name, account=account.name, model=request.model)
    result.native_exit_code = process.returncode
    result.duration_seconds = time.monotonic() - started
    if process.status != "completed":
        return _failure(
            result, process.status, f"官方CLI执行未完成：{process.status}", process.status
        )
    if process.returncode != 0:
        code = "native_error"
        if re.search(
            r"authentication required|not logged in|please.*log.?in|unauthenticated",
            process.stderr,
            re.I,
        ):
            code = "auth_required"
        return _failure(
            result, code, f"官方CLI退出码{process.returncode}；{redact(process.stderr[-800:])}"
        )
    parsed = parse_native_output(spec.name, process.stdout, account.name, request.model)
    parsed.native_exit_code = process.returncode
    parsed.duration_seconds = result.duration_seconds
    if re.search(
        r"permission[^\n]*(?:denied|required)|approval[^\n]*required", process.stderr, re.I
    ):
        return _failure(
            parsed, "permission_required", "官方CLI有未批准的工具权限", "permission_required"
        )
    return parsed


def _reset_time(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    raise ValueError("未知reset_time结构")


def parse_quota(payload: str, account: str, group: str, ttl: float = 120) -> QuotaSnapshot:
    """仅接受可验证的官方usage命令封装，不接受模型生成的余额文本。"""
    try:
        data = json.loads(payload)
        command = data["command"]
        if data.get("status") != "SUCCESS" or command.get("name") != "usage":
            raise ValueError("不是官方usage结果")
        groups = command["data"]["groups"]
        if isinstance(groups, list):
            # agy 1.5.20实测：显示分组中包含带稳定id的buckets。
            buckets = []
            for entry in groups:
                buckets.extend(entry["buckets"] if "buckets" in entry else [entry])
            groups = {bucket["id"]: bucket for bucket in buckets}
        windows = []
        for suffix in ("5h", "weekly"):
            item = groups[f"{group}-{suffix}"]
            remaining = 0.0 if item.get("disabled") else item["remaining_fraction"]
            if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
                raise ValueError("额度必须是数值fraction")
            windows.append(QuotaWindow(suffix, remaining, _reset_time(item.get("reset_time"))))
        return QuotaSnapshot(account, group, tuple(windows), ttl=ttl)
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
):
    validate_account(spec, account, state_home=state_home, protected_paths=protected_paths)
    if not spec.quota_supported:
        return QuotaSnapshot(account.name, group, error="quota_query_unsupported")
    executable = resolve_executable(spec, account)
    argv = [executable, "--output-format", "json", "-p", "/usage"]
    env = build_environment(spec, account)
    isolated = spec.name == "antigravity" and account.mode == "managed"
    if isolated:
        from seatmux.adapters.agy_isolation import prepare_agy_launch

        argv, env, cwd = prepare_agy_launch(
            account,
            argv,
            state_home=state_home,
            protected_paths=protected_paths,
        )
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
            else "quota_probe_failed"
        )
        return QuotaSnapshot(account.name, group, error=code)
    return parse_quota(process.stdout, account.name, group)
