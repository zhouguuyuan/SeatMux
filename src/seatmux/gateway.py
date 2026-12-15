"""共享 Web 调度预算的两种一键调用接口；不建立账号或会话镜像。"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import replace

import anyio
from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from seatmux import model_api
from seatmux.adapters.agy_isolation import _safe_workspace
from seatmux.adapters.registry import get_agent
from seatmux.contract import error_hint
from seatmux.defaults import DEFAULT_MODELS
from seatmux.messages import execute_model
from seatmux.models import RunRequest, SeatMuxError
from seatmux.operations import protected_paths, run_request
from seatmux.protocol import capabilities
from seatmux.runtime import redact


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    prompt: str = Field(min_length=1, max_length=500_000)
    cwd: str = Field(min_length=1, max_length=4096)
    agent: str = Field(default="agy", min_length=1, max_length=64)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    timeout: float = Field(default=300.0, gt=0, le=3600)
    allowed_tools: list[str] = Field(default_factory=list, max_length=128)


def error_status(code):
    if code == "timeout":
        return 504
    if code in {"account_busy", "queue_full", "slow_consumer"}:
        return 429
    if code in {"service_stopping", "no_available_account", "no_eligible_account",
                "agent_not_installed", "auth_isolation_unavailable", "auth_required",
                "auth_mode_unverified", "auth_mode_forbidden"}:
        return 503
    if code == "cancelled":
        return 409
    if code in {"invalid_request", "unsupported_parameter", "unsupported_backend", "unknown_agent",
                "invalid_cwd", "unsafe_workspace", "workspace_overlap", "prompt_required",
                "invalid_timeout", "model_required", "unknown_quota_group", "model_unsupported"}:
        return 400
    return 502


def error_body(code, message):
    error = {"code": code, "type": "invalid_request_error" if error_status(code) == 400 else "gateway_error",
             "message": redact(message)}
    hint = error_hint(code)
    if hint:
        error["hint"] = redact(hint)
    return {"status": "error", "error": error}


def failure(code, message):
    return JSONResponse(error_body(code, message), status_code=error_status(code))


async def body(request):
    try:
        # Web 边界已完成来源、类型和 2 MiB 限额校验。解析后立即释放共享缓冲。
        raw = request.state.gateway_body
        del request.state.gateway_body
        value = json.loads(raw)
        del raw
        if not isinstance(value, dict):
            raise ValueError
        # JSON 的 NaN/Infinity 扩展不能进入模型或工具参数。
        json.dumps(value, allow_nan=False)
        return value
    except (ValueError, UnicodeError):
        raise SeatMuxError("invalid_request", "请求须为有限数值的合法 JSON 对象", 2) from None


async def disconnected(request):
    while True:
        message = await request.receive()
        if message["type"] == "http.disconnect":
            return


async def wait_request(request, jobs, key, deadline, *, ready=None):
    """服务端等待终态或准备就绪，不让客户端轮询；断开只取消本请求。"""
    finished = asyncio.ensure_future(jobs.wait(key))
    lost = asyncio.create_task(disconnected(request))
    try:
        waiting = {finished, lost}
        if ready is not None:
            waiting.add(ready)
        done, _ = await asyncio.wait(waiting, timeout=max(0, deadline - asyncio.get_running_loop().time()),
                                     return_when=asyncio.FIRST_COMPLETED)
        if finished in done:
            return await finished
        if lost in done:
            raise SeatMuxError("cancelled", "调用方已断开；本次任务已取消，不会重放")
        if ready is not None and ready in done:
            return None
        raise SeatMuxError("timeout", "总时限已到；不自动重派可能已产生副作用的任务")
    except BaseException:
        with anyio.CancelScope(shield=True):
            await jobs.cancel(key)
        raise
    finally:
        with anyio.CancelScope(shield=True):
            for task in (finished, lost):
                task.cancel()
            await asyncio.gather(finished, lost, return_exceptions=True)


def row_error(row):
    if row["status"] == "success":
        return None
    error = row.get("error") or {"code": "operation_failed", "message": "任务未完成"}
    return failure(error["code"], error["message"])


def _sse(value):
    return "data: " + json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n\n"


async def stream_result(chat, ident, jobs, key, events, deadline):
    finished = asyncio.ensure_future(jobs.wait(key))
    incoming = None
    try:
        yield _sse(model_api.chunk(chat, ident, {"role": "assistant"}))
        while True:
            if incoming is None:
                incoming = asyncio.create_task(events.get())
            done, _ = await asyncio.wait({finished, incoming},
                timeout=max(0, deadline - asyncio.get_running_loop().time()),
                return_when=asyncio.FIRST_COMPLETED)
            if not done:
                raise SeatMuxError("timeout", "模型请求总时限已到")
            if incoming in done:
                yield _sse(model_api.chunk(chat, ident, {"content": incoming.result()["text"]}))
                incoming = None
            if finished in done:
                row = await finished
                # 排空已观测文本；工具调用只在真实清理通过之后返回。
                if incoming is not None:
                    if incoming.done():
                        yield _sse(model_api.chunk(chat, ident, {"content": incoming.result()["text"]}))
                    else:
                        incoming.cancel()
                    await asyncio.gather(incoming, return_exceptions=True)
                    incoming = None
                while not events.empty():
                    yield _sse(model_api.chunk(chat, ident, {"content": events.get_nowait()["text"]}))
                if row["status"] != "success":
                    error = row.get("error") or {"code": "operation_failed", "message": "模型请求失败"}
                    yield _sse(error_body(error["code"], error["message"]))
                    return
                turn = row["result"]["turn"]
                for index, event in enumerate(turn.tools):
                    yield _sse(model_api.chunk(chat, ident, {
                        "tool_calls": [{"index": index, **model_api.tool_call(event)}],
                    }))
                final = model_api.chunk(chat, ident, {}, "tool_calls" if turn.tools else "stop")
                final["seatmux"] = model_api.completion(chat, turn, ident)["seatmux"]
                yield _sse(final)
                if chat.include_usage and (usage := model_api.usage(turn.result.usage)) is not None:
                    value = model_api.chunk(chat, ident, {})
                    value.update(choices=[], usage=usage)
                    yield _sse(value)
                yield "data: [DONE]\n\n"
                return
    except SeatMuxError as exc:
        yield _sse(error_body(exc.code, exc.message))
    finally:
        # Starlette 在断开时使用 AnyIO level cancellation；清理不能在下一次 await 再被打断。
        with anyio.CancelScope(shield=True):
            for task in (finished, incoming):
                if task is not None:
                    task.cancel()
            await asyncio.gather(*(task for task in (finished, incoming) if task is not None),
                                 return_exceptions=True)
            if key in jobs.rows:
                await jobs.cancel(key)


def mount_gateway(app, home, jobs, quota_pool):
    @app.get("/v1/capabilities")
    async def protocol_capabilities():
        return capabilities()

    @app.post("/v1/tasks")
    async def task(request: Request):
        key = None
        try:
            try:
                data = TaskInput.model_validate(await body(request))
            except ValidationError:
                raise SeatMuxError("invalid_request", "任务需要 prompt/cwd，可选 agent/model/timeout；不接受账号或认证参数", 2) from None
            if not data.prompt.strip():
                raise SeatMuxError("prompt_required", "任务不能为空", 2)
            spec = get_agent(data.agent)
            if data.allowed_tools and spec.backend != "acp":
                raise SeatMuxError("unsupported_parameter", "allowed_tools 仅适用于 agy ACP；不会放宽其他 CLI 权限", 2)
            if any(not name or len(name) > 200 for name in data.allowed_tools):
                raise SeatMuxError("invalid_request", "allowed_tools 需要非空的精确工具名，最长200字符", 2)
            deadline = asyncio.get_running_loop().time() + data.timeout
            model = data.model or DEFAULT_MODELS.get(spec.name)

            async def operation(store):
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise SeatMuxError("timeout", "等待运行槽位时已超时；未启动业务任务")
                workspace = _safe_workspace(data.cwd, state_home=store.home,
                    profile=store.home / "profiles", protected_paths=protected_paths(store))
                run = RunRequest(spec.name, data.prompt, model, "auto", str(workspace), remaining,
                                 tuple(data.allowed_tools))
                result = await run_request(store, run, quota_pool=quota_pool, gateway=True)
                return result.to_dict()

            key = jobs.start("run", operation, agent=spec.name, account="auto", model=model)["id"]
            row = await wait_request(request, jobs, key, deadline)
            if "result" in row:
                result = row["result"]
                error = result.get("error") or {}
                return JSONResponse(result, status_code=200 if result["status"] == "success"
                                    else error_status(error.get("code", "operation_failed")))
            return row_error(row)
        except SeatMuxError as exc:
            return failure(exc.code, exc.message)

    @app.post("/v1/chat/completions")
    async def chat_completion(request: Request):
        try:
            chat = model_api.parse_chat(await body(request))
            deadline = asyncio.get_running_loop().time() + chat.timeout
            events = asyncio.Queue(maxsize=256)
            ready = asyncio.get_running_loop().create_future()
            overflow = asyncio.Event()

            def emit(event):
                if event["type"] == "ready" and not ready.done():
                    ready.set_result(True)
                if chat.stream and event["type"] == "text":
                    try:
                        events.put_nowait(event)
                    except asyncio.QueueFull:
                        overflow.set()

            async def operation(store):
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise SeatMuxError("timeout", "等待运行槽位时已超时；未启动模型请求")
                initial = replace(chat, timeout=remaining).initial()
                work = asyncio.create_task(execute_model(store, initial, None, emit,
                    single_turn=True, quota_pool=quota_pool))
                full = asyncio.create_task(overflow.wait())
                try:
                    done, _ = await asyncio.wait({work, full}, return_when=asyncio.FIRST_COMPLETED)
                    if full in done:
                        raise SeatMuxError("slow_consumer", "流式消费者过慢，输出缓存已满；本请求已停止")
                    turn = await work
                    return {"status": turn.result.status, "error": turn.result.error, "turn": turn}
                finally:
                    work.cancel()
                    full.cancel()
                    await asyncio.gather(work, full, return_exceptions=True)

            key = jobs.start("model", operation, agent="antigravity", account="auto", model=chat.native_model)["id"]
            ident = "chatcmpl-" + uuid.uuid4().hex
            row = await wait_request(request, jobs, key, deadline, ready=ready if chat.stream else None)
            if row is not None and (error := row_error(row)) is not None:
                return error
            if chat.stream:
                return StreamingResponse(stream_result(chat, ident, jobs, key, events, deadline),
                    media_type="text/event-stream", headers={"X-SeatMux-Mode": "stateless", "Cache-Control": "no-store"})
            return model_api.completion(chat, row["result"]["turn"], ident)
        except SeatMuxError as exc:
            return failure(exc.code, exc.message)
