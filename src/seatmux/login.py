"""Official browser authentication sessions managed by the FastAPI event loop."""

from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any

import acp
from acp.schema import ClientCapabilities, DeniedOutcome, Implementation, RequestPermissionResponse

from seatmux.adapters.registry import get_agent, validate_account
from seatmux.browser_bridge import BrowserBridge, extract_authorization_url, validate_browser_login
from seatmux.models import Account, SeatMuxError
from seatmux.runtime import build_environment, official_command, redact, terminate_process
from seatmux.store import Store
from seatmux.verification import invalidate_verification, oauth_accepted, verify_account

_MAX_SESSIONS = 20
_MAX_OUTPUT = 512 * 1024
_DEFAULT_TIMEOUT = 600.0


class _LoginAcpClient:
    """Minimal client used only for the official ACP browser authentication handshake; grants no tool permissions."""

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        return None

    async def request_permission(
        self, session_id: str, tool_call: Any, options: list[Any], **kwargs: Any
    ):
        return RequestPermissionResponse(outcome=DeniedOutcome())


class LoginSessions:
    """Manage authentication subprocesses, temporary channels, and leases for the current Web service."""

    def __init__(self, home: str | Path, *, timeout: float = _DEFAULT_TIMEOUT, quota_pool=None):
        self.quota_pool = quota_pool
        self.home = Path(home)
        self.timeout = timeout
        self.sessions: dict[str, dict] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.processes: dict[str, asyncio.subprocess.Process] = {}
        self.bridges: dict[str, BrowserBridge] = {}
        self.leases: dict[str, str] = {}

    @staticmethod
    def _public(session: dict) -> dict:
        return dict(session)

    def _remember(self, session: dict) -> None:
        self.sessions[session["id"]] = session
        ended = [
            item for item in self.sessions.values()
            if item["status"] in {"completed", "failed", "cancelled", "timed_out"}
        ]
        for item in sorted(ended, key=lambda row: row.get("finished_at", 0))[:-_MAX_SESSIONS]:
            session_id = item["id"]
            self.sessions.pop(session_id, None)
            self.tasks.pop(session_id, None)

    def _prepare(self, store: Store, account: Account):
        spec = get_agent(account.agent)
        validate_browser_login(spec)
        if not account.enabled:
            raise SeatMuxError("account_disabled", f"Account {account.name} is disabled")
        from seatmux.adapters.agy_isolation import validate_profile
        from seatmux.operations import protected_paths

        protected = protected_paths(store)
        validate_profile(account, store.home, create=True, protected_paths=protected)
        validate_account(spec, account, state_home=store.home, protected_paths=protected)
        args = spec.run_args if spec.name == "antigravity" else spec.login_args
        argv = official_command(spec, account, args)
        return spec, argv, build_environment(spec, account), tuple(protected)

    def start(self, account: Account) -> dict:
        """Reserve the authentication lease first, then run the fixed official command; arbitrary input is not accepted."""
        loop = asyncio.get_running_loop()
        store = Store(self.home)
        try:
            spec, argv, env, protected = self._prepare(store, account)
            _, lease = store.reserve(spec.name, "auth", account.name)
            invalidate_verification(store, account.name)
        finally:
            store.close()
        session_id = uuid.uuid4().hex
        session = {
            "id": session_id,
            "account": account.name,
            "agent": spec.name,
            "status": "starting",
            "auth_url": None,
            "message": "Starting official authentication; SeatMux never handles passwords, tokens, or OAuth codes.",
            "login_hint": spec.login_hint,
            "login_url": spec.login_url or spec.install_url,
            "auth_verified": False,
            "created_at": time.time(),
        }
        self._remember(session)
        bridge = None
        try:
            bridge = BrowserBridge(spec, home=self.home)
            if spec.name == "antigravity":
                from seatmux.adapters.agy_isolation import prepare_agy_launch

                launch_argv, launch_env, launch_cwd = prepare_agy_launch(
                    account,
                    argv,
                    state_home=self.home,
                    protected_paths=protected,
                    private_runtime=False,
                    browser_bridge_dir=bridge.root,
                )
            else:
                launch_argv = argv
                launch_env = bridge.environment(env)
                launch_cwd = str(self.home)
        except Exception:
            if bridge is not None:
                bridge.cleanup()
            store = Store(self.home)
            try:
                store.release(lease)
            finally:
                store.close()
            raise
        self.bridges[session_id] = bridge
        self.leases[session_id] = lease
        task = loop.create_task(
            self._run(session, lease, spec, launch_argv, launch_env, launch_cwd),
            name=f"seatmux.login.{session_id}",
        )
        self.tasks[session_id] = task
        return self._public(session)

    def get(self, session_id: str) -> dict:
        try:
            return self._public(self.sessions[session_id])
        except KeyError:
            raise SeatMuxError("login_not_found", "Authentication session does not exist or was evicted from the in-memory cache") from None

    def active(self, account: str) -> dict | None:
        """Resume the account's current authentication without a second process or a second lease."""
        for session in reversed(self.sessions.values()):
            if session["account"] == account and session["status"] in {
                "starting", "auth_url_available", "verifying",
            }:
                return self._public(session)
        return None

    async def _read_stream(self, stream, *, session=None, spec=None):
        data = bytearray()
        overflow = False
        pending = bytearray()

        def inspect(line):
            if session is not None and spec is not None and not session["auth_url"]:
                candidate = extract_authorization_url(line.decode("utf-8", "replace"), spec)
                if candidate:
                    session.update(
                        status="auth_url_available",
                        auth_url=candidate,
                        message="Official authentication URL obtained; waiting for the official CLI to finish. This does not mean authentication succeeded.",
                    )

        while chunk := await stream.read(32768):
            remaining = _MAX_OUTPUT - len(data)
            overflow |= len(chunk) > remaining
            data.extend(chunk[:remaining])
            # Parse only complete lines so the first half of a chunked query is never mistaken for a complete authorization URL.
            pending.extend(chunk)
            while b"\n" in pending:
                line, _, rest = pending.partition(b"\n")
                pending = bytearray(rest)
                inspect(line)
            if len(pending) > 64 * 1024:
                pending = bytearray(pending[-4096:])
        inspect(pending)
        return bytes(data), overflow

    async def _kill(self, process: asyncio.subprocess.Process) -> None:
        # Reap service descendants still holding the output pipe even after the parent exits.
        await terminate_process(process, grace=0.3)

    async def _run(self, session, lease, spec, argv, env, cwd=None):
        session_id = session["id"]
        process = None
        connection = None
        bridge = self.bridges[session_id]
        stdout_task = stderr_task = wait_task = auth_task = None
        is_acp = spec.name == "antigravity"
        try:
            try:
                process = await asyncio.create_subprocess_exec(
                    *argv,
                    env=env,
                    cwd=cwd or str(self.home),
                    stdin=asyncio.subprocess.PIPE if is_acp else asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                    umask=0o077,
                )
            except OSError as exc:
                session.update(status="failed", message=f"Cannot start the official CLI: {redact(str(exc))}")
                return
            self.processes[session_id] = process
            deadline = asyncio.get_running_loop().time() + self.timeout
            if is_acp:
                if process.stdin is None or process.stdout is None:
                    session.update(status="failed", message="Official ACP process has no usable standard input/output.")
                    return
                stderr_task = asyncio.create_task(self._read_stream(process.stderr))
                connection = acp.connect_to_agent(_LoginAcpClient(), process.stdin, process.stdout)

                async def _authenticate():
                    initialized = await connection.initialize(
                        acp.PROTOCOL_VERSION,
                        client_capabilities=ClientCapabilities(
                            fs={"readTextFile": False, "writeTextFile": False},
                            terminal=False,
                            auth={"terminal": False},
                        ),
                        client_info=Implementation(name="seatmux", version="0.1.0"),
                    )
                    methods = {method.id for method in (initialized.auth_methods or [])}
                    if "oauth-personal" not in methods:
                        raise SeatMuxError("auth_mode_unverified", "Official ACP offered no personal OAuth authentication method.")
                    await connection.authenticate("oauth-personal")

                auth_task = asyncio.create_task(_authenticate(), name=f"seatmux.login.acp.{session_id}")
                while not auth_task.done():
                    candidate = bridge.poll()
                    if candidate and not session["auth_url"]:
                        session.update(
                            status="auth_url_available",
                            auth_url=candidate,
                            message="Official authentication URL obtained; waiting for the official CLI to finish. This does not mean authentication succeeded.",
                        )
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        auth_task.cancel()
                        await asyncio.gather(auth_task, return_exceptions=True)
                        await self._kill(process)
                        session.update(
                            status="timed_out",
                            message="Timed out waiting for official authentication; owned process group reaped, authentication state unverified.",
                        )
                        break
                    await asyncio.wait({auth_task}, timeout=min(remaining, 0.1))
                else:
                    candidate = bridge.poll()
                    if candidate and not session["auth_url"]:
                        session["auth_url"] = candidate
                    exc = auth_task.exception()
                    if exc is not None:
                        session.update(
                            status="failed",
                            message=f"Official ACP personal OAuth failed: {redact(str(exc))}",
                        )
                    else:
                        session.update(
                            status="completed",
                            message="Official ACP personal OAuth acknowledged; verifying sign-in state.",
                        )
                if process.stdin is not None:
                    process.stdin.close()
                if connection is not None:
                    try:
                        await asyncio.wait_for(connection.close(), timeout=0.5)
                    except Exception:
                        pass
                if session["status"] == "completed":
                    try:
                        await asyncio.wait_for(process.wait(), timeout=0.3)
                    except TimeoutError:
                        pass
                await self._kill(process)
                session["native_exit_code"] = process.returncode
                if stderr_task:
                    _stderr, stderr_overflow = await stderr_task
                    if stderr_overflow:
                        session["message"] += " Output truncated."
            else:
                stdout_task = asyncio.create_task(
                    self._read_stream(process.stdout, session=session, spec=spec)
                )
                stderr_task = asyncio.create_task(
                    self._read_stream(process.stderr, session=session, spec=spec)
                )
                wait_task = asyncio.create_task(process.wait())
                while process.returncode is None:
                    candidate = bridge.poll()
                    if candidate and not session["auth_url"]:
                        session.update(
                            status="auth_url_available",
                            auth_url=candidate,
                            message="Official authentication URL obtained; waiting for the official CLI to finish. This does not mean authentication succeeded.",
                        )
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        await self._kill(process)
                        session.update(
                            status="timed_out",
                            message="Timed out waiting for official authentication; owned process group reaped, authentication state unverified.",
                        )
                        break
                    # wait does not cancel the underlying wait_task and never swallows a user cancel at a short polling timeout boundary.
                    await asyncio.wait({wait_task}, timeout=min(remaining, 0.1))
                else:
                    code = process.returncode
                    candidate = bridge.poll()
                    if candidate and not session["auth_url"]:
                        session["auth_url"] = candidate
                    if code == 0:
                        session.update(
                            status="completed",
                            message="Official CLI exited; SeatMux did not verify the authentication result or write sign-in history.",
                        )
                    else:
                        session.update(
                            status="failed",
                            message=f"Official CLI exit code {code}; authentication state unverified.",
                        )
                # Reap all descendants before waiting for output EOF so the pipe cannot stay open after the parent exits normally.
                await self._kill(process)
                session["native_exit_code"] = process.returncode
                if stdout_task and stderr_task:
                    _stdout, stdout_overflow = await stdout_task
                    _stderr, stderr_overflow = await stderr_task
                    if stdout_overflow or stderr_overflow:
                        session["message"] += " Output truncated."
            if session["status"] == "completed":
                # Official sign-in has ended and descendants are reaped; release the authentication lease before taking the check lease.
                store = Store(self.home)
                try:
                    store.release(lease)
                    lease = None
                    self.leases.pop(session_id, None)
                    session.update(status="verifying", auth_url=None,
                                   message="Official CLI finished; verifying this account's sign-in state.")
                    verification = await verify_account(
                        store, session["account"], quota_pool=self.quota_pool,
                    )
                    verified = oauth_accepted(verification)
                    session.update(
                        status="completed", verification=verification, auth_verified=verified,
                        auth_url=None,
                        message="Official sign-in check passed; real generation and identity ownership need separate acceptance." if verified else
                        "Official sign-in ended, but the sign-in check failed; see the account check result.",
                    )
                finally:
                    store.close()
        except asyncio.CancelledError:
            session.update(status="cancelled", message="Authentication session cancelled; owned process group reaped.", auth_url=None)
            if auth_task and not auth_task.done():
                auth_task.cancel()
                await asyncio.gather(auth_task, return_exceptions=True)
            if process is not None and process.returncode is None:
                await self._kill(process)
            if process is not None:
                session["native_exit_code"] = process.returncode
            raise
        except Exception as exc:
            session.update(status="failed", message=f"Authentication session failed: {redact(str(exc))}")
        finally:
            if auth_task and not auth_task.done():
                auth_task.cancel()
                await asyncio.gather(auth_task, return_exceptions=True)
            if process is not None and process.stdin is not None:
                process.stdin.close()
            if connection is not None:
                try:
                    await asyncio.wait_for(connection.close(), timeout=0.5)
                except Exception:
                    pass
            if process is not None:
                await self._kill(process)
                session.setdefault("native_exit_code", process.returncode)
            readers = [task for task in (stdout_task, stderr_task, wait_task) if task]
            for task in readers:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            if session["status"] in {"failed", "cancelled", "timed_out"}:
                session["auth_url"] = None
            self.processes.pop(session_id, None)
            self.bridges.pop(session_id, None)
            self.leases.pop(session_id, None)
            bridge.cleanup()
            store = Store(self.home)
            try:
                if lease is not None:
                    store.release(lease)
            finally:
                store.close()
            session["finished_at"] = time.time()
            self._remember(session)

    async def cancel(self, session_id: str) -> dict:
        self.get(session_id)  # Unify the not-found error; later code must modify the original session record.
        session = self.sessions[session_id]
        task = self.tasks.get(session_id)
        if task and not task.done():
            if not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        # A task cancelled before its first schedule never enters _run's finally, so resources are released here.
        if "finished_at" not in session:
            bridge = self.bridges.pop(session_id, None)
            if bridge is not None:
                bridge.cleanup()
            lease = self.leases.pop(session_id, None)
            if lease is not None:
                store = Store(self.home)
                try:
                    store.release(lease)
                finally:
                    store.close()
            session.update(
                status="cancelled",
                message="Authentication session cancelled; authentication state unverified.",
                auth_url=None,
                finished_at=time.time(),
            )
        return self._public(session)

    async def close(self) -> None:
        for session_id in list(self.tasks):
            await self.cancel(session_id)
        for bridge in list(self.bridges.values()):
            bridge.cleanup()
        self.bridges.clear()
