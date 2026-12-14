"""公共异步接口：与 NDJSON 共用执行器，不创建 SeatMux 包装进程或安装信号处理器。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from seatmux.contract import error_hint
from seatmux.messages import execute_model
from seatmux.models import RunRequest, SeatMuxError
from seatmux.operations import run_request
from seatmux.protocol import API_VERSION, validate_version
from seatmux.runtime import redact
from seatmux.store import Store


def _home(value):
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("home 必须是绝对状态目录；不猜测宿主的账号池")
    return path


def _error(exc, *, code=None):
    code = code or getattr(exc, "code", "timeout" if isinstance(exc, TimeoutError) else "model_bridge_failed")
    error = {"code": code, "message": redact(str(exc))}
    if hint := error_hint(code):
        error["hint"] = hint
    return {"type": "error", "status": "error",
            "native_started": getattr(exc, "native_started", None), "error": error}


class ModelSession:
    """单所有者会话；事件有界排队，关闭等待原生进程、MCP 和账号租约完整回收。"""

    def __init__(self, *, home, max_pending_events=128, max_pending_commands=32):
        if (type(max_pending_events) is not int or max_pending_events < 1
                or type(max_pending_commands) is not int or max_pending_commands < 1):
            raise ValueError("事件与命令队列上限必须为正整数")
        self.home = _home(home)
        # 多留一个终态槽，慢消费者也能收到失败，不丢弃错误或伪造成功。
        self._events = asyncio.Queue(maxsize=max_pending_events + 1)
        self._event_limit = max_pending_events
        self._commands = asyncio.Queue(maxsize=max_pending_commands)
        self._runner = None
        self._reader = None
        self._close_task = None
        self._overflow = False
        self.diagnostic = ""
        self._closed = False
        self._finished = asyncio.Event()
        self._started = asyncio.Event()
        self.completion_success = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def send(self, command):
        if not isinstance(command, dict):
            raise ValueError("会话命令须为对象")
        if self._closed or self._finished.is_set():
            raise SeatMuxError("session_closed", "会话已结束；不会重放原任务")
        if self._runner is None:
            if command.get("type") != "start":
                raise ValueError("首条命令必须为 start")
            validate_version(command)
            # start 的业务参数与工具结构继续由共用执行器校验，避免两套规则漂移。
            self._runner = asyncio.create_task(self._run(dict(command)), name="seatmux.sdk.model")
            # 先进入 runner 的 try/finally，再允许立即 cancel/close；避免取消尚未开始的 Task 丢终态。
            await self._started.wait()
            return
        if command.get("type") == "cancel":
            self._runner.cancel()
            return
        if command.get("type") != "tool_result":
            raise ValueError("会话启动后仅接受 tool_result 或 cancel")
        try:
            self._commands.put_nowait(dict(command))
        except asyncio.QueueFull:
            # 此条未交付给执行器，调用方可等待队列消费；不自动重派或重放。
            raise SeatMuxError("command_queue_full", "工具结果队列已满；本条未交付") from None

    def _emit(self, message):
        if self._overflow:
            return
        if self._events.qsize() >= self._event_limit:
            self._overflow = True
            self._runner.cancel()
            return
        self._events.put_nowait(message)

    def _diagnostic(self, text):
        self.diagnostic = redact(text)[-65536:]

    async def _run(self, initial):
        store = None
        terminal = None
        try:
            self._started.set()
            store = Store(self.home)
            result = await execute_model(
                store, initial, None, self._emit, receive_command=self._commands.get,
                diagnostic_sink=self._diagnostic,
            )
            terminal = {"type": "done", **result.to_dict()}
        except asyncio.CancelledError as exc:
            terminal = (_error(SeatMuxError("slow_consumer", "事件队列已满；会话已停止并清理"))
                        if self._overflow else _error(exc, code="cancelled"))
            if terminal["error"]["code"] == "cancelled":
                terminal["error"]["message"] = "调用方取消会话；已完成自有资源清理"
        except Exception as exc:
            terminal = _error(exc)
        finally:
            try:
                if store is not None:
                    store.close()
            except Exception as exc:
                terminal = _error(exc, code="process_cleanup_failed")
            if self._overflow and terminal.get("type") != "error":
                terminal = _error(SeatMuxError("slow_consumer", "事件队列已满；会话已停止并清理"))
            if terminal.get("type") == "error" and self.diagnostic:
                terminal["error"]["diagnostic"] = self.diagnostic
            self.completion_success = terminal.get("type") == "done" and terminal.get("status") == "success"
            self._events.put_nowait(terminal)
            self._finished.set()

    async def receive(self):
        """返回下一事件；终态耗尽后返回 None；同一会话只允许一个接收者。"""
        if self._reader is not None:
            raise RuntimeError("同一会话不能并发 receive")
        if self._finished.is_set() and self._events.empty():
            return None
        self._reader = asyncio.create_task(self._events.get())
        try:
            return await self._reader
        finally:
            self._reader = None

    async def wait(self):
        if self._runner is not None:
            await asyncio.shield(self._runner)

    async def _close(self):
        self._closed = True
        if self._runner is not None:
            if not self._runner.done():
                self._runner.cancel()
            await self._runner
        else:
            self._finished.set()
        # 释放可能仍等待未启动会话的接收者。
        if self._reader is not None and not self._reader.done():
            self._reader.cancel()

    async def close(self):
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close(), name="seatmux.sdk.close")
        cancelled = False
        while True:
            try:
                await asyncio.shield(self._close_task)
                break
            except asyncio.CancelledError:
                if self._close_task.done():
                    raise
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError


async def run_task(request: RunRequest, *, home):
    """通用完整任务入口；与 HTTP 网关共用选号、核验、隔离、执行和租约实现。"""
    store = Store(_home(home))
    try:
        return await run_request(store, request, gateway=True)
    finally:
        store.close()


class Plugin:
    api_version = API_VERSION
    capabilities = ("model_session", "native_task", "caller_tools", "cancellation")

    @staticmethod
    def open_model_session(*, home):
        return ModelSession(home=home)

    run_task = staticmethod(run_task)
