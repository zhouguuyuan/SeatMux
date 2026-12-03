"""通过官方ACP SDK执行已解析的原生CLI；不处理OAuth。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

import acp
from acp.schema import (
    AgentMessageChunk,
    ClientCapabilities,
    DeniedOutcome,
    Implementation,
    RequestPermissionResponse,
    TextContentBlock,
    UsageUpdate,
)

from seatmux.models import Account, RunRequest, RunResult
from seatmux.runtime import redact as _redact
from seatmux.runtime import terminate_process as _terminate

LOGGER = logging.getLogger(__name__)
MAX_TEXT_BYTES = 8 * 1024 * 1024


class _Client:
    """只公布已经实现的客户端能力；文本缓存有明确上限。"""

    def __init__(self) -> None:
        self.text: list[str] = []
        self.text_bytes = 0
        self.output_exceeded = False
        self.usage: dict[str, Any] | None = None
        self.permission_required = False
        self.permission_detail = ""

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        if isinstance(update, AgentMessageChunk):
            content = update.content
            if isinstance(content, TextContentBlock):
                self.text_bytes += len(content.text.encode())
                if self.text_bytes > MAX_TEXT_BYTES:
                    self.output_exceeded = True
                elif not self.output_exceeded:
                    self.text.append(content.text)
        elif isinstance(update, UsageUpdate):
            self.usage = _model_dump(update)

    async def request_permission(
        self, session_id: str, tool_call: Any, options: list[Any], **kwargs: Any
    ):
        self.permission_required = True
        title = getattr(tool_call, "title", "permission request")
        self.permission_detail = str(title)
        return RequestPermissionResponse(outcome=DeniedOutcome())


class _ModelUnsupported(Exception):
    pass


def _model_dump(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=False, exclude_none=True)
    if isinstance(value, Mapping):
        return dict(value)
    return {"value": str(value)}


def _model_values(option: Any) -> set[str]:
    values: set[str] = set()
    for item in getattr(option, "options", []) or []:
        nested = getattr(item, "options", None)
        if nested is not None:
            values.update(str(getattr(value, "value", "")) for value in nested)
        else:
            value = getattr(item, "value", None)
            if value is not None:
                values.add(str(value))
    return {value for value in values if value}


def _find_model_option(config_options: list[Any] | None, model: str) -> Any:
    for option in config_options or []:
        if getattr(option, "category", None) == "model":
            values = _model_values(option)
            if model in values:
                return option
            raise _ModelUnsupported(
                f"model {model!r} is not advertised by ACP option {getattr(option, 'id', '<unknown>')!r}"
            )
    raise _ModelUnsupported(f"model {model!r} is not advertised by this ACP agent")


def _error_result(request: RunRequest, account: Account, code: str, message: str) -> RunResult:
    return RunResult(
        agent=request.agent,
        account=account.name,
        model=request.model,
        status="error",
        error={"code": code, "message": message},
    )


async def _read_stderr(stream: asyncio.StreamReader | None) -> str:
    if stream is None:
        return ""
    tail = bytearray()
    while chunk := await stream.read(4096):
        tail.extend(chunk)
        del tail[:-65536]
    return _redact(tail.decode("utf-8", errors="replace"))


async def execute_acp(
    argv: list[str], request: RunRequest, account: Account, env: dict[str, str],
    *, state_home=None, protected_paths=(), probe=False,
) -> RunResult:
    """复用官方ACP SDK；agy在同一进程确认personal OAuth后才交付prompt。"""
    if not argv:
        return _error_result(request, account, "invalid_argv", "ACP argv 不能为空")

    cwd = request.cwd
    if account.agent == "antigravity":
        from seatmux.adapters.agy_isolation import prepare_agy_launch
        from seatmux.adapters.registry import AGENTS, validate_account
        from seatmux.runtime import validate_oauth_config

        validate_account(AGENTS[account.agent], account, state_home=state_home,
                         protected_paths=protected_paths)
        validate_oauth_config(AGENTS[account.agent], account)
        argv, env, cwd = prepare_agy_launch(
            account, argv, state_home=state_home,
            workspace=None if probe else request.cwd, protected_paths=protected_paths,
        )
    started = asyncio.get_running_loop().time()
    process: asyncio.subprocess.Process | None = None
    connection: Any = None
    stderr_task: asyncio.Task[str] | None = None
    client = _Client()
    result: RunResult | None = None

    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=dict(env),
            cwd=cwd,
            start_new_session=True,
            umask=0o077,
        )
        if process.stdin is None or process.stdout is None:
            return _error_result(request, account, "spawn_failed", "ACP 进程没有可用的标准输入输出")
        stderr_task = asyncio.create_task(_read_stderr(process.stderr), name="seatmux.acp.stderr")
        connection = acp.connect_to_agent(
            client,
            process.stdin,
            process.stdout,
        )

        async def run_protocol() -> RunResult:
            initialized = await connection.initialize(
                acp.PROTOCOL_VERSION,
                client_capabilities=ClientCapabilities(
                    fs={"readTextFile": False, "writeTextFile": False},
                    terminal=False,
                    auth={"terminal": False},
                ),
                client_info=Implementation(name="seatmux", version="0.1.0"),
            )
            if account.agent == "antigravity":
                if "oauth-personal" not in {method.id for method in initialized.auth_methods}:
                    return _error_result(request, account, "auth_mode_unverified",
                                         "官方ACP未提供个人OAuth认证方法。")
                try:
                    await connection.authenticate("oauth-personal")
                except Exception:
                    return _error_result(request, account, "auth_mode_unverified",
                                         "个人OAuth未核实；请显式运行官方登录，不会自动切换认证。")
            if probe:
                return RunResult(agent=request.agent, account=account.name, status="success")
            session = await connection.new_session(cwd=request.cwd)
            session_id = session.session_id

            if request.model is not None:
                option = _find_model_option(session.config_options, request.model)
                await connection.set_config_option(option.id, session_id, request.model)

            response = await connection.prompt(
                session_id,
                [TextContentBlock(text=request.prompt)],
            )
            usage = client.usage
            if response.usage is not None:
                usage = _model_dump(response.usage)
            if client.output_exceeded:
                return _error_result(request, account, "output_limit", "ACP文本超过缓存上限")
            if client.permission_required:
                return RunResult(
                    agent=request.agent,
                    account=account.name,
                    model=request.model,
                    status="error",
                    response="".join(client.text),
                    session_id=session_id,
                    usage=usage,
                    error={
                        "code": "permission_required",
                        "message": _redact(
                            client.permission_detail or "ACP permission request denied"
                        ),
                    },
                )
            if response.stop_reason != "end_turn":
                return _error_result(request, account, "incomplete_turn", "ACP未正常完成任务轮次")
            return RunResult(
                agent=request.agent,
                account=account.name,
                model=request.model,
                status="success",
                response="".join(client.text),
                session_id=session_id,
                usage=usage,
            )

        try:
            result = await asyncio.wait_for(run_protocol(), timeout=request.timeout)
        except _ModelUnsupported as exc:
            result = _error_result(request, account, "model_unsupported", _redact(str(exc)))
        except asyncio.TimeoutError:
            result = _error_result(request, account, "timeout", "ACP 请求超时")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 在适配器边界将ACP异常转换为统一错误。
            result = _error_result(request, account, "acp_error", _redact(str(exc)))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        result = _error_result(request, account, "spawn_or_acp_error", _redact(str(exc)))
    finally:
        if connection is not None:
            try:
                await asyncio.wait_for(connection.close(), timeout=0.5)
            except Exception:
                LOGGER.debug("ACP connection close failed", exc_info=True)
        if process is not None:
            try:
                await _terminate(process)
            except Exception:
                LOGGER.debug("ACP process cleanup failed", exc_info=True)
        if stderr_task is not None:
            try:
                stderr = await asyncio.wait_for(stderr_task, timeout=0.5)
            except Exception:
                stderr_task.cancel()
                await asyncio.gather(stderr_task, return_exceptions=True)
                stderr = ""
            # 认证错误不转发原始stderr；可能含授权URL或身份信息。
            if (result is not None and result.error is not None and stderr
                    and account.agent != "antigravity"):
                result.error.setdefault("stderr", stderr)

    if result is None:
        result = _error_result(request, account, "acp_error", "ACP 未返回结果")
    result.native_exit_code = process.returncode if process is not None else None
    result.duration_seconds = asyncio.get_running_loop().time() - started
    return result
