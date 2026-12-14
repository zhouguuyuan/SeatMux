"""Public async interface: shares the executor with NDJSON and creates no SeatMux wrapper process or signal handlers."""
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
        raise ValueError("home must be an absolute state directory; the host's account pool is never guessed")
    return path


def _error(exc, *, code=None):
    code = code or getattr(exc, "code", "timeout" if isinstance(exc, TimeoutError) else "model_bridge_failed")
    error = {"code": code, "message": redact(str(exc))}
    if hint := error_hint(code):
        error["hint"] = hint
    return {"type": "error", "status": "error",
            "native_started": getattr(exc, "native_started", None), "error": error}


class ModelSession:
    """Single-owner session; events are queued with a bound, and closing waits for full cleanup of the native process, MCP, and account lease."""

    def __init__(self, *, home, max_pending_events=128, max_pending_commands=32):
        if (type(max_pending_events) is not int or max_pending_events < 1
                or type(max_pending_commands) is not int or max_pending_commands < 1):
            raise ValueError("event and command queue limits must be positive integers")
        self.home = _home(home)
        # Reserve one extra terminal slot so slow consumers still receive failures; errors are never dropped or faked as success.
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
            raise ValueError("session commands must be objects")
        if self._closed or self._finished.is_set():
            raise SeatMuxError("session_closed", "Session has ended; the original task will not be replayed")
        if self._runner is None:
            if command.get("type") != "start":
                raise ValueError("the first command must be start")
            validate_version(command)
            # start's business parameters and tool structure are still validated by the shared executor so two rule sets cannot drift.
            self._runner = asyncio.create_task(self._run(dict(command)), name="seatmux.sdk.model")
            # Enter the runner's try/finally before allowing an immediate cancel/close, so cancelling a not-yet-started Task cannot lose its terminal state.
            await self._started.wait()
            return
        if command.get("type") == "cancel":
            self._runner.cancel()
            return
        if command.get("type") != "tool_result":
            raise ValueError("after start, a session accepts only tool_result or cancel")
        try:
            self._commands.put_nowait(dict(command))
        except asyncio.QueueFull:
            # This command was not delivered to the executor; the caller may wait for the queue to drain. Nothing is redispatched or replayed automatically.
            raise SeatMuxError("command_queue_full", "Tool result queue is full; this result was not delivered") from None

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
            terminal = (_error(SeatMuxError("slow_consumer", "Event queue is full; session stopped and cleaned up"))
                        if self._overflow else _error(exc, code="cancelled"))
            if terminal["error"]["code"] == "cancelled":
                terminal["error"]["message"] = "Caller cancelled the session; owned resources were cleaned up"
        except Exception as exc:
            terminal = _error(exc)
        finally:
            try:
                if store is not None:
                    store.close()
            except Exception as exc:
                terminal = _error(exc, code="process_cleanup_failed")
            if self._overflow and terminal.get("type") != "error":
                terminal = _error(SeatMuxError("slow_consumer", "Event queue is full; session stopped and cleaned up"))
            if terminal.get("type") == "error" and self.diagnostic:
                terminal["error"]["diagnostic"] = self.diagnostic
            self.completion_success = terminal.get("type") == "done" and terminal.get("status") == "success"
            self._events.put_nowait(terminal)
            self._finished.set()

    async def receive(self):
        """Return the next event, or None once the terminal event is consumed; one receiver per session."""
        if self._reader is not None:
            raise RuntimeError("a session cannot receive concurrently")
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
        # Release any receiver still waiting on a session that never started.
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
    """General complete-task entry point; shares account selection, verification, isolation, execution, and leasing with the HTTP gateway."""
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
