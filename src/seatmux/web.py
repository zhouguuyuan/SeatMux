"""Token-free local management UI; delegates authentication to official CLIs and never accepts authentication secrets."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
import webbrowser
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from seatmux import __version__
from seatmux.adapters.registry import AGENTS, ALIASES, get_agent, resolve_executable
from seatmux.defaults import DEFAULT_MODELS
from seatmux.login import LoginSessions
from seatmux.models import RunRequest, SeatMuxError
from seatmux.operations import (
    QuotaPool,
    account_rows,
    isolation_kind,
    managed_supported,
    refresh_quotas,
    register_account,
    run_request,
)
from seatmux.runtime import redact
from seatmux.store import Store
from seatmux.verification import detect_installations, oauth_accepted, verify_account


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class AddAccount(Input):
    agent: str = Field(min_length=1, max_length=64)
    label: str = Field(default="", max_length=120)
    name: str | None = Field(default=None, min_length=1, max_length=64)
    mode: Literal["managed", "current"] = "managed"


class ChangeAccount(Input):
    label: str | None = Field(default=None, max_length=120)
    enabled: bool | None = None
    max_parallel: int | None = Field(default=None, ge=0)


class Settings(Input):
    task_parallelism: int | None = Field(default=None, ge=1)
    task_queue_limit: int | None = Field(default=None, ge=0)
    check_parallelism: int | None = Field(default=None, ge=1)
    check_queue_limit: int | None = Field(default=None, ge=0)
    health_interval: float | None = Field(default=None, ge=1)
    quota_transport: Literal["auto", "cli"] | None = None


class Login(Input):
    mode: Literal["auto", "terminal"] = "auto"


class PermissionDecision(Input):
    option_id: str = Field(min_length=1, max_length=256)


class ConfirmRemoval(Input):
    confirmed: bool = False


class Refresh(Input):
    agent: str = Field(min_length=1, max_length=64)
    account: str | None = Field(default=None, max_length=64)
    group: Literal["gemini", "3p"] = "gemini"
    only_stale: bool = False


class Run(Input):
    agent: str = Field(min_length=1, max_length=64)
    prompt: str = Field(min_length=1, max_length=500_000)
    cwd: str = Field(min_length=1, max_length=4096)
    model: str | None = Field(default=None, max_length=200)
    account: str = Field(default="auto", min_length=1, max_length=64)
    timeout: float = Field(default=300.0, gt=0, le=86400)


class Jobs:
    """Result cache for the Web session; Store remains the sole source of routing and lease state."""

    def __init__(self, home, *, max_running=3, max_queued=32, retention=20):
        self.home = home
        self.max_running = max_running
        self.max_queued = max_queued
        self.retention = retention
        self.rows = {}
        self.completions = {}
        self.tasks = {}
        self.pending = deque()
        self.operations = {}
        self.dedup = {}
        self.closing = False
        self.launchers = []
        self.login_requests = {}
        self.permissions = {}
        self.check_running = 3
        self.check_queued = 64

    @staticmethod
    def is_check(kind):
        return kind not in {"run", "model"}

    def lane_counts(self, check):
        return (sum(self.is_check(self.rows[key]["kind"]) == check for key in self.tasks),
                sum(self.is_check(self.rows[key]["kind"]) == check for key in self.pending))

    @property
    def counts(self):
        return {"running": len(self.tasks), "queued": len(self.pending)}

    def start(self, kind, operation, *, dedupe=None, **metadata):
        if self.closing:
            raise SeatMuxError("service_stopping", "Service is stopping; reconnect shortly")
        if dedupe is not None and dedupe in self.dedup:
            return self.rows[self.dedup[dedupe]]
        check = self.is_check(kind)
        running, queued = self.lane_counts(check)
        limit, queue_limit = ((self.check_running, self.check_queued) if check
                              else (self.max_running, self.max_queued))
        if running >= limit and queued >= queue_limit:
            raise SeatMuxError("queue_full", "The queue for this request type is full; wait for completion or cancel a request")
        key = uuid.uuid4().hex
        row = {**metadata, "id": key, "kind": kind, "status": "queued", "created_at": time.time()}
        self.rows[key] = row
        self.completions[key] = asyncio.get_running_loop().create_future()
        self.operations[key] = operation
        self.pending.append(key)
        if dedupe is not None:
            self.dedup[dedupe] = key
        self._drain()
        return row

    def _drain(self):
        # Queued items retain only closures; do not create a Task or acquire an account lease before dispatch.
        for _ in range(len(self.pending)):
            if self.closing:
                break
            key = self.pending.popleft()
            check = self.is_check(self.rows[key]["kind"])
            limit = self.check_running if check else self.max_running
            if self.lane_counts(check)[0] >= limit:
                self.pending.append(key)
                continue
            operation = self.operations.pop(key)
            self.rows[key].update(status="running", started_at=time.time())
            self.tasks[key] = asyncio.create_task(
                self._execute(key, operation), name=f"seatmux.web.{self.rows[key]['kind']}.{key}"
            )

    def _finish(self, key):
        completion = self.completions.get(key)
        if completion is not None and not completion.done():
            completion.set_result(self.rows[key])
        self.tasks.pop(key, None)
        self.operations.pop(key, None)
        self.dedup = {target: value for target, value in self.dedup.items() if value != key}
        # Evict only finished results; queued and running items remain when other tasks finish.
        ended = sorted(
            (row for row in self.rows.values() if row["status"] not in {"running", "queued"}),
            key=lambda row: row["finished_at"],
        )
        for row in ended[:max(0, len(ended) - self.retention)]:
            self.rows.pop(row["id"], None)
            self.completions.pop(row["id"], None)
        self._drain()

    async def _execute(self, key, operation):
        row = self.rows[key]
        store = None
        try:
            store = Store(self.home)
            result = await operation(store)
            row["result"] = result
            if row["kind"] in {"run", "model"}:
                ok = result["status"] == "success" or (row["kind"] == "model" and result["status"] == "tool_use")
                row["status"] = "success" if ok else "error"
                if result.get("error"):
                    row["error"] = result["error"]
            elif row["kind"] in {"verify", "agents"}:
                if row["kind"] == "verify":
                    verification = result["verification"]
                    ok = oauth_accepted(verification)
                    error = verification.get("error")
                else:
                    ok = all(item["installed"] for item in result["installations"])
                    error = {"code": "cli_unavailable", "message": "Some official CLIs failed installation checks."}
                row["status"] = "success" if ok else "error"
                if not ok:
                    row["error"] = error or {"code": "auth_unverified", "message": "Sign-in state has not been verified."}
            else:
                ok = all(q.get("error") is None and q.get("windows")
                         for q in result["snapshots"])
                row["status"] = "success" if ok else "error"
                if not ok:
                    row["error"] = {
                        "code": "quota_unavailable",
                        "message": "Some quotas are unknown or queries failed; inspect per-account results",
                    }
        except asyncio.CancelledError:
            row["status"] = "cancelled"
            row["error"] = {"code": "cancelled", "message": "Task cancelled and owned processes cleaned up"}
            raise
        except SeatMuxError as exc:
            row["status"] = "error"
            row["error"] = {"code": exc.code, "message": redact(exc.message)}
        except Exception as exc:
            row["status"] = "error"
            row["error"] = {"code": "operation_failed", "message": redact(str(exc))}
        finally:
            try:
                if store is not None:
                    store.close()
            finally:
                row["finished_at"] = time.time()
                self._finish(key)

    def get(self, key):
        if key not in self.rows:
            raise SeatMuxError("job_not_found", "Task does not exist or has left this session memory cache")
        return self.rows[key]

    def wait(self, key):
        self.get(key)
        return asyncio.shield(self.completions[key])

    async def cancel(self, key):
        row = self.get(key)
        task = self.tasks.get(key)
        if row["status"] == "queued":
            self.pending.remove(key)
        elif task is not None and not task.done():
            if not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        # Include cancellation while queued or before first dispatch, when the coroutine finally block has not run.
        if row["status"] in {"running", "queued"}:
            row.update(
                status="cancelled",
                finished_at=time.time(),
                error={"code": "cancelled", "message": "Task cancelled"},
            )
            self._finish(key)
        return row

    async def request_permission(self, key, session_id, tool_call, options):
        row = self.get(key)
        choices = [o for o in options if o.kind in {"allow_once", "reject_once"}]
        if not choices:
            return None
        detail = json.dumps(tool_call.model_dump(mode="json", by_alias=True, exclude_none=True),
                            ensure_ascii=False)
        # Do not truncate oversized permission requests and then approve them; the actual command or path must remain visible.
        if len(detail.encode()) > 65536:
            return None
        ident = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        entry = {"id": ident, "detail": redact(detail),
                 "options": [{"id": o.option_id, "name": o.name, "kind": o.kind} for o in choices]}
        row.setdefault("permissions", []).append(entry)
        self.permissions[(key, ident)] = future
        try:
            return await future
        finally:
            row["permissions"].remove(entry)
            self.permissions.pop((key, ident), None)

    def resolve_permission(self, key, ident, option_id):
        row = self.get(key)
        future = self.permissions.get((key, ident))
        entry = next((p for p in row.get("permissions", []) if p["id"] == ident), None)
        if row["status"] != "running" or future is None or future.done() or entry is None:
            raise SeatMuxError("permission_not_pending", "Permission request was already handled, expired, or its task ended")
        if option_id not in {o["id"] for o in entry["options"]}:
            raise SeatMuxError("invalid_permission_option", "Choose only an option offered by this permission request")
        future.set_result(option_id)
        return row

    async def close(self):
        self.closing = True
        keys = [key for key, row in self.rows.items() if row["status"] in {"running", "queued"}]
        await asyncio.gather(*(self.cancel(key) for key in keys))
        # The official sign-in terminal belongs to the user; do not close it or alter sign-in state.
        self.reap_launchers()

    def reap_launchers(self):
        alive = []
        for name, process in self.launchers:
            status = process.poll()
            if status is None:
                alive.append((name, process))
            elif status != 0:
                self.login_requests[name] = {
                    "status": "terminal_unavailable",
                    "message": f"Terminal launcher exit code:{status}; use the copied official sign-in command",
                }
        self.launchers = alive


@contextmanager
def connection(home):
    store = Store(home)
    try:
        yield store
    finally:
        store.close()


def login_command(home, account):
    return [sys.executable, "-m", "seatmux", "--home", str(home), "accounts", "login", account.name]


async def open_login(home, account, jobs):
    spec = get_agent(account.agent)
    if not account.enabled:
        raise SeatMuxError("account_disabled", "Enable the account first")
    if account.mode == "managed" and not managed_supported(spec):
        raise SeatMuxError("auth_isolation_unavailable", "Independent authentication isolation is unverified for this agent")
    if spec.login_args is None:
        raise SeatMuxError("login_not_automated", f"Follow the official sign-in instructions: {spec.install_url}")
    resolve_executable(spec, account)
    command = login_command(home, account)
    fallback = shlex.join(command)
    details = {
        "command": fallback,
        "login_hint": spec.login_hint,
        "login_url": spec.login_url or spec.install_url,
    }
    launcher = shutil.which("xdg-terminal-exec")
    if not launcher or not (
        sys.platform.startswith("linux")
        and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    ):
        return {
            "status": "terminal_unavailable",
            "message": "No GUI or system terminal is available. Copy the command into your local terminal; this does not prove successful authentication.",
            **details,
        }
    jobs.reap_launchers()
    if any(name == account.name for name, _process in jobs.launchers):
        return dict(jobs.login_requests[account.name], **details)
    jobs.login_requests.pop(account.name, None)
    try:
        process = subprocess.Popen(
            [launcher, "--title=SeatMux official sign-in", "--hold", "--", *command],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        return {"status": "terminal_unavailable", "message": redact(str(exc)), **details}
    jobs.launchers.append((account.name, process))
    result = {
        "status": "terminal_requested",
        "message": "Requested an official sign-in or configuration terminal. Follow the official steps; this does not prove successful authentication.",
        **details,
    }
    jobs.login_requests[account.name] = result
    await asyncio.sleep(0.15)
    jobs.reap_launchers()
    return dict(jobs.login_requests.get(account.name, result), **details)


def create_app(home, *, port: int):
    home = Path(home).expanduser().resolve()
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    expected_origin = f"http://127.0.0.1:{port}"
    from seatmux.checks import CheckBudget
    from seatmux.health import HealthMonitor
    from seatmux.settings import read_settings, update_settings
    from seatmux.verification import VerificationPool

    config = read_settings(home)
    jobs = Jobs(home, max_running=config["task_parallelism"], max_queued=config["task_queue_limit"])
    jobs.check_running, jobs.check_queued = config["check_parallelism"], config["check_queue_limit"]
    check_budget = CheckBudget(config["check_parallelism"])
    quota_pool = QuotaPool(home, budget=check_budget)
    verification_pool = VerificationPool(home, check_budget)
    quota_pool.verifications = verification_pool
    logins = LoginSessions(home, quota_pool=quota_pool)
    installations = {}

    async def apply_settings():
        config = read_settings(home)
        jobs.max_running, jobs.max_queued = config["task_parallelism"], config["task_queue_limit"]
        jobs.check_running, jobs.check_queued = config["check_parallelism"], config["check_queue_limit"]
        await check_budget.resize(config["check_parallelism"])
        jobs._drain()
        return config

    monitor = HealthMonitor(home, quota_pool, verification_pool, apply_settings)

    @asynccontextmanager
    async def lifespan(app):
        with connection(home):
            pass
        if getattr(app.state, "open_url", None):
            url = app.state.open_url
            asyncio.get_running_loop().call_later(
                0.3, lambda: asyncio.create_task(asyncio.to_thread(webbrowser.open, url))
            )
        monitor.start()
        try:
            yield
        finally:
            await monitor.close()
            await logins.close()
            await jobs.close()
            await verification_pool.close()
            await quota_pool.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.jobs = jobs
    app.state.logins = logins
    app.state.health = monitor

    @app.get("/api/settings")
    async def settings_get():
        return {"settings": await apply_settings()}

    @app.patch("/api/settings")
    async def settings_patch(data: Settings):
        interval_changed = (data.health_interval is not None
                            and data.health_interval != read_settings(home)["health_interval"])
        update_settings(home, data.model_dump(exclude_none=True))
        config = await apply_settings()
        if interval_changed:
            monitor.wakeup.set()
        return {"settings": config}

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        host = request.headers.get("host", "")
        if host not in allowed_hosts:
            return JSONResponse(
                {"error": {"code": "invalid_host", "message": "Only the local loopback address and actual port are accepted"}},
                status_code=403,
            )
        origin = request.headers.get("origin")
        if origin is not None and origin != f"http://{host}":
            return JSONResponse(
                {"error": {"code": "invalid_origin", "message": "Cross-site request refused"}}, status_code=403
            )
        if request.url.path.startswith(("/api/", "/v1/")):
            if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
                return JSONResponse(
                    {"error": {"code": "cross_site_request", "message": "Cross-origin browser request refused"}},
                    status_code=403,
                )
            if request.method in {"POST", "PATCH", "DELETE"}:
                if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
                    return JSONResponse(
                        {
                            "error": {
                                "code": "invalid_content_type",
                                "message": "application/json is required",
                            }
                        },
                        status_code=415,
                    )
                raw = bytearray()
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > 2 * 1024 * 1024:
                        return JSONResponse(
                            {"error": {"code": "request_too_large", "message": "Request is too large"}},
                            status_code=413,
                        )
                    raw.extend(chunk)
                if request.url.path.startswith("/v1/"):
                    # Inference consumes the body once. Do not retain it in middleware while the job runs.
                    request.state.gateway_body = raw
                else:
                    request._body = bytes(raw)
                del raw
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            }
        )
        return response

    @app.exception_handler(SeatMuxError)
    async def expected_error(request, exc):
        code = (
            429
            if exc.code == "queue_full"
            else 503
            if exc.code == "service_stopping"
            else 404
            if exc.code in {"account_not_found", "job_not_found", "login_not_found"}
            else 409
            if exc.code in {"account_busy", "account_conflict", "permission_not_pending"}
            else 400
        )
        return JSONResponse(
            {"error": {"code": exc.code, "message": redact(exc.message)}}, status_code=code
        )

    @app.exception_handler(sqlite3.Error)
    @app.exception_handler(OSError)
    async def local_error(request, exc):
        return JSONResponse(
            {"error": {"code": "local_error", "message": redact(str(exc))}}, status_code=500
        )

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "app": "seatmux", "pid": os.getpid(), "version": __version__}

    @app.get("/api/agents")
    async def agents():
        with connection(home) as store:
            return {
                "agents": [
                    dict(
                        asdict(spec),
                        profile_isolation=isolation_kind(spec),
                        managed_supported=managed_supported(spec),
                        installation=installations.get(spec.name),
                        last_success=store.last_success(spec.name),
                    )
                    for spec in AGENTS.values()
                ]
            }

    @app.post("/api/agents/check", status_code=202)
    async def check_agents(data: Input):
        async def operation(store):
            rows = await detect_installations()
            installations.update({row["agent"]: row for row in rows})
            return {"installations": rows}

        return {"job": jobs.start("agents", operation, dedupe=("installations",))}

    @app.get("/api/history")
    async def history(
        page: int = Query(default=1, ge=1, le=1_000_000),
        page_size: int = Query(default=20, ge=1, le=100),
        agent: str | None = Query(default=None, min_length=1, max_length=64),
        account: str | None = Query(default=None, min_length=1, max_length=64),
        status: Literal["success", "error", "cancelled", "timeout", "output_limit"] | None = None,
    ):
        with connection(home) as store:
            return store.run_history(
                page=page,
                page_size=page_size,
                agent=ALIASES.get(agent, agent) if agent else None,
                account=account,
                status=status,
            )

    @app.get("/api/system")
    async def system():
        # The local deployment panel includes state paths and maintenance commands; redact proxy values and never expose authentication files or tokens.
        from seatmux.deploy import runtime_info

        return {
            "version": __version__,
            "listen": expected_origin,
            "deployment": await asyncio.to_thread(runtime_info, home, port),
            "security": {
                "loopback_only": True,
                "official_cli_auth": True,
                "credential_import": False,
                "web_job_parallelism": jobs.max_running,
                "web_queue_limit": jobs.max_queued,
                "quota_parallelism": quota_pool.concurrency,
                "check_parallelism": jobs.check_running,
                "check_queue_limit": jobs.check_queued,
                "server_health_checks": True,
                "result_retention": jobs.retention,
                "response_persisted": False,
            },
            "history_fields": [
                "account",
                "agent",
                "model",
                "status",
                "native_exit_code",
                "duration",
                "finished",
            ],
        }

    @app.get("/api/context")
    async def context():
        cwd = Path.cwd().resolve()
        # Never use HOME, the filesystem root, or credential state directories as an implicit one-click workspace.
        safe = (cwd not in {Path("/"), Path.home().resolve(), home}
                and home not in cwd.parents and cwd not in home.parents)
        return {"cwd": str(cwd) if safe else None,
                "default_models": DEFAULT_MODELS}

    @app.get("/api/accounts")
    async def accounts():
        jobs.reap_launchers()
        with connection(home) as store:
            rows = account_rows(store)
        for row in rows:
            row["checks"] = monitor.public(row["name"])
            if row["name"] in jobs.login_requests:
                row["login_launch"] = jobs.login_requests[row["name"]]
        return {"accounts": rows}

    @app.post("/api/accounts", status_code=201)
    async def add(data: AddAccount):
        with connection(home) as store:
            account = register_account(
                store,
                data.agent,
                name=data.name,
                label=data.label,
                mode=data.mode,
                require_supported=True,
            )
            return {"account": asdict(account)}

    @app.patch("/api/accounts/{name}")
    async def change(name: str, data: ChangeAccount):
        if data.label is None and data.enabled is None and data.max_parallel is None:
            raise SeatMuxError("invalid_arguments", "Provide a display label, enabled status, or concurrency limit")
        with connection(home) as store:
            return {
                "account": asdict(
                    store.update_account(name, label=data.label, enabled=data.enabled,
                                         max_parallel=data.max_parallel)
                )
            }

    @app.delete("/api/accounts/{name}")
    async def remove(name: str, data: ConfirmRemoval):
        if not data.confirmed:
            raise SeatMuxError("confirmation_required", "Explicitly confirm removal of registration only, preserving native credentials")
        with connection(home) as store:
            store.remove_account(name)
        return {"removed": name, "credentials_preserved": True}

    @app.post("/api/accounts/{name}/verify", status_code=202)
    async def verify(name: str, data: Input):
        with connection(home) as store:
            account = store.account(name)
            spec = get_agent(account.agent)
            if not account.enabled:
                raise SeatMuxError("account_disabled", "Enable the account first")

        async def operation(store):
            return {"verification": await verify_account(store, name, quota_pool=quota_pool)}

        return {"job": jobs.start(
            "verify", operation, dedupe=("verify", name), agent=spec.name, account=name,
        )}

    @app.get("/api/accounts/{name}/login")
    async def active_login(name: str):
        with connection(home) as store:
            store.account(name)
        return {"session": logins.active(name)}

    @app.post("/api/accounts/{name}/login")
    async def login(name: str, data: Login):
        with connection(home) as store:
            account = store.account(name)
            existing = logins.active(name) if data.mode == "auto" else None
            if existing is not None:
                return {"session": existing}
            if store.inflight().get(name, 0):
                raise SeatMuxError("account_busy", "Account is in use; sign-in cannot run concurrently")
        spec = get_agent(account.agent)
        if data.mode == "terminal" or spec.login_mode == "terminal":
            return await open_login(home, account, jobs)
        return {"session": logins.start(account)}

    @app.get("/api/logins/{key}")
    async def login_status(key: str):
        return {"session": logins.get(key)}

    @app.post("/api/logins/{key}/cancel")
    async def cancel_login(key: str, data: Input):
        return {"session": await logins.cancel(key)}

    @app.post("/api/quota/refresh", status_code=202)
    async def refresh(data: Refresh):
        spec = get_agent(data.agent)
        if not spec.quota_supported:
            raise SeatMuxError("quota_query_unsupported", "No official quota query is implemented for this agent")
        if data.account:
            with connection(home) as store:
                if store.account(data.account).agent != spec.name:
                    raise SeatMuxError("account_agent_mismatch", "Account does not belong to the selected agent")

        progress = {"total": 0, "completed": 0, "succeeded": 0, "failed": 0, "items": []}

        async def operation(store):
            names = {data.account} if data.account else None
            if data.only_stale:
                now = time.time()
                names = set()
                for account in store.accounts(spec.name):
                    if data.account and account.name != data.account:
                        continue
                    if not account.enabled:
                        continue
                    snapshot = store.quota(account.name, data.group)
                    if snapshot is None or not snapshot.is_fresh(now):
                        names.add(account.name)
                # An empty collection means all accounts to refresh_quotas; explicitly avoid fetching fresh cache entries here.
                if not names:
                    return {"snapshots": []}
            snapshots = await refresh_quotas(
                store, spec, data.group, names,
                pool=quota_pool, on_progress=progress.update,
            )
            return {"snapshots": [dict(asdict(q), available=q.available(), fresh=q.is_fresh())
                                  for q in snapshots]}

        return {"job": jobs.start(
            "quota", operation, dedupe=(spec.name, data.group, data.account, data.only_stale),
            agent=spec.name, account=data.account, group=data.group, progress=progress,
        )}

    @app.post("/api/runs", status_code=202)
    async def run(data: Run):
        spec = get_agent(data.agent)
        request = RunRequest(
            spec.name, data.prompt, data.model, data.account, data.cwd, data.timeout
        )

        async def permission_handler(session_id, tool_call, options):
            return await jobs.request_permission(row["id"], session_id, tool_call, options)

        async def operation(store):
            return (await run_request(store, request, quota_pool=quota_pool,
                                      permission_handler=permission_handler)).to_dict()

        row = jobs.start("run", operation, agent=spec.name, account=data.account, model=data.model)
        return {"job": row}

    @app.get("/api/jobs")
    async def list_jobs():
        # Do not retransmit bodies up to 8 MiB in list responses; the detail endpoint returns the full result.
        return {
            "jobs": [
                {k: v for k, v in row.items() if k != "result"}
                for row in reversed(list(jobs.rows.values()))
            ],
            "completed_retention": jobs.retention,
            "limits": {"running": jobs.max_running, "queued": jobs.max_queued},
            "counts": jobs.counts,
        }

    @app.get("/api/jobs/{key}")
    async def job(key: str):
        return {"job": jobs.get(key)}

    @app.post("/api/jobs/{key}/permissions/{ident}")
    async def permission(key: str, ident: str, data: PermissionDecision):
        return {"job": jobs.resolve_permission(key, ident, data.option_id)}

    @app.post("/api/jobs/{key}/cancel")
    async def cancel(key: str, data: Input):
        return {"job": await jobs.cancel(key)}

    from seatmux.gateway import mount_gateway

    mount_gateway(app, home, jobs, quota_pool)
    app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="ui")
    return app


def serve(home, *, port=8765, open_browser=True):
    import uvicorn

    if not 0 <= port <= 65535:
        raise SeatMuxError("invalid_port", "Port must be 0–65535; use 0 for a system-selected free port", 2)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen(128)
        port = sock.getsockname()[1]
        app = create_app(home, port=port)
        url = f"http://127.0.0.1:{port}/"
        print(f"SeatMux local management UI: {url}", flush=True)
        print("Token-free local access; listens only on loopback. Official authentication and task results are never imported as account credentials.", flush=True)
        if open_browser:
            app.state.open_url = url
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            access_log=False,
            proxy_headers=False,
            log_level="warning",
        )
        uvicorn.Server(config).run(sockets=[sock])
        return 0
    except OSError as exc:
        raise SeatMuxError(
            "ui_start_failed", f"Local UI failed to start: {exc}; if the port is occupied, choose another with --port"
        ) from exc
    finally:
        sock.close()
