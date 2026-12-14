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

    def __init__(self, permission_handler=None, allowed_tools=()) -> None:
        self.permission_handler = permission_handler
        self.allowed_tools = frozenset(allowed_tools)
        self.text: list[str] = []
        self.text_bytes = 0
        self.output_exceeded = False
        self.usage: dict[str, Any] | None = None
        self.permission_required = False
        self.permission_detail = ""
        self.permission_tool = ""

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
        from acp.schema import AllowedOutcome

        selected = None
        name = getattr(tool_call, "name", None)
        # '*' 表示调用方已授权本任务的原生工具，不维护另一份 agy 工具白名单。
        # 仍只消费代理实际提供的 allow_once；原生拒绝和隔离限制不变。
        if "*" in self.allowed_tools or (name is not None and name in self.allowed_tools):
            selected = next((o.option_id for o in options if o.kind == "allow_once"), None)
        elif self.permission_handler is not None:
            selected = await self.permission_handler(session_id, tool_call, options)
        # 只接受本次请求中明确提供的一次性许可；不记住永久授权。
        option = next((o for o in options if o.option_id == selected), None)
        if option is not None and option.kind == "allow_once":
            return RequestPermissionResponse(outcome=AllowedOutcome(option_id=option.option_id))
        self.permission_required = True
        self.permission_tool = name or ""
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


async def _configure_model(connection, session, model: str, agent: str):
    try:
        option = _find_model_option(session.config_options, model)
    except _ModelUnsupported:
        # 官方ACP将这个CLI复合ID拆成模型与思考级别；两项都须声明并回执确认。
        if agent != "antigravity" or model != "gemini-4-hydrogen-medium":
            raise
        base = _find_model_option(session.config_options, "gemini-4-hydrogen")
        thought = next((o for o in session.config_options or []
                        if o.category == "thought_level" and "medium" in _model_values(o)), None)
        if thought is None:
            raise _ModelUnsupported("ACP未声明请求模型的medium思考级别") from None
        await connection.set_config_option(base.id, session.session_id, "gemini-4-hydrogen")
        ack = await connection.set_config_option(thought.id, session.session_id, "medium")
        actual = {o.id: o.current_value for o in (getattr(ack, "config_options", None) or [])}
        expected = {base.id: "gemini-4-hydrogen", thought.id: "medium"}
        if any(actual.get(key) != value for key, value in expected.items()):
            raise _ModelUnsupported("ACP未确认请求的模型与medium思考级别")
        return expected
    await connection.set_config_option(option.id, session.session_id, model)
    return None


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
    *, state_home=None, protected_paths=(), probe=False, deadline=None, permission_handler=None,
) -> RunResult:
    """复用官方ACP SDK；agy在同一进程确认personal OAuth后才交付prompt。"""
    if not argv:
        return _error_result(request, account, "invalid_argv", "ACP argv 不能为空")

    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + request.timeout if deadline is None else deadline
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
            workspace_include=() if probe else request.workspace_include,
            workspace_exclude=() if probe else request.workspace_exclude,
            private_runtime=True,
        )
    process: asyncio.subprocess.Process | None = None
    connection: Any = None
    stderr_task: asyncio.Task[str] | None = None
    client = _Client(permission_handler, request.allowed_tools)
    result: RunResult | None = None
    auth_method: str | None = None
    stop_reason: str | None = None
    model_config = None
    process_cleanup = "failed"
    phase = "spawn"

    try:
        if loop.time() >= deadline:
            raise TimeoutError
        async with asyncio.timeout_at(deadline):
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
            nonlocal auth_method, stop_reason, model_config, phase
            phase = "initialize"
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
                    phase = "authenticate"
                    await connection.authenticate("oauth-personal")
                    auth_method = "oauth-personal"
                except Exception:
                    return _error_result(request, account, "auth_mode_unverified",
                                         "个人OAuth未核实；请显式运行官方登录，不会自动切换认证。")
            if probe:
                return RunResult(agent=request.agent, account=account.name, status="success")
            phase = "session"
            session = await connection.new_session(cwd=request.cwd)
            session_id = session.session_id

            if request.model is not None:
                model_config = await _configure_model(connection, session, request.model, account.agent)

            phase = "prompt"
            response = await connection.prompt(
                session_id,
                [TextContentBlock(text=request.prompt)],
            )
            stop_reason = response.stop_reason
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
                        "tool": client.permission_tool,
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
            async with asyncio.timeout_at(deadline):
                result = await run_protocol()
        except _ModelUnsupported as exc:
            result = _error_result(request, account, "model_unsupported", _redact(str(exc)))
        except TimeoutError:
            result = _error_result(request, account, "timeout", f"ACP {phase} 阶段超时")
            result.error["phase"] = phase
            result.status = "timeout"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 在适配器边界将ACP异常转换为统一错误。
            result = _error_result(request, account, "acp_error", _redact(str(exc)))
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        result = _error_result(request, account, "timeout", "ACP 启动超时")
        result.status = "timeout"
    except Exception as exc:
        result = _error_result(request, account, "spawn_or_acp_error", _redact(str(exc)))
    finally:
        async def cleanup():
            nonlocal process_cleanup
            # 正常轮次先发EOF，给官方持久服务自然退出的机会；不把受控SIGTERM改成0。
            if process is not None and process.stdin is not None:
                process.stdin.close()
            if connection is not None:
                try:
                    await asyncio.wait_for(connection.close(), timeout=0.5)
                except Exception:
                    LOGGER.debug("ACP connection close failed", exc_info=True)
            if process is not None:
                try:
                    if result is not None and result.status == "success":
                        try:
                            await asyncio.wait_for(process.wait(), timeout=0.3)
                        except TimeoutError:
                            pass
                    process_cleanup = await _terminate(process)
                except Exception:
                    LOGGER.debug("ACP process cleanup failed", exc_info=True)
            if stderr_task is not None:
                try:
                    stderr = await asyncio.wait_for(stderr_task, timeout=0.5)
                except Exception:
                    stderr_task.cancel()
                    await asyncio.gather(stderr_task, return_exceptions=True)
                    stderr = ""
                if result is not None and result.error is not None and account.agent == "antigravity":
                    from seatmux.adapters.agy_isolation import launch_error
                    if launch_error(stderr):
                        result.error = {"code": "isolation_permission_denied",
                                        "message": "系统安全策略拒绝启动账号隔离；请检查bwrap/服务沙箱配置。"}
                    result.error.setdefault("phase", phase)
                # 认证错误不转发原始stderr；可能含授权URL或身份信息。
                if (result is not None and result.error is not None and stderr
                        and account.agent != "antigravity"):
                    result.error.setdefault("stderr", stderr)

        # 即使调用方重复取消，也必须等待本次自有进程回收，而非遗留后台清理任务。
        cleanup_task = asyncio.create_task(cleanup(), name="seatmux.acp.cleanup")
        cancelled = False
        while True:
            try:
                await asyncio.shield(cleanup_task)
                break
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    if result is None:
        result = _error_result(request, account, "acp_error", "ACP 未返回结果")
    result.native_exit_code = process.returncode if process is not None else None
    result.protocol = "acp"
    result.auth_method = auth_method
    result.stop_reason = stop_reason
    result.process_cleanup = process_cleanup
    result.model_config = model_config
    cleanup_valid = ((process_cleanup == "exited" and result.native_exit_code == 0)
                     or (process_cleanup == "terminated" and result.native_exit_code == -15))
    if result.status == "success" and not cleanup_valid:
        result.status = "error"
        result.error = {"code": "process_cleanup_failed", "message": "ACP子进程未正常退出或未证实受控回收"}
    result.duration_seconds = asyncio.get_running_loop().time() - started
    return result
