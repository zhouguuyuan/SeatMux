"""免令牌的本机管理前端；只委托官方 CLI 认证，不接收认证秘密。"""

from __future__ import annotations

import asyncio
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


class Login(Input):
    mode: Literal["auto", "terminal"] = "auto"


class ConfirmRemoval(Input):
    confirmed: bool = False


class Refresh(Input):
    agent: str = Field(min_length=1, max_length=64)
    account: str | None = Field(default=None, max_length=64)
    group: Literal["gemini", "3p"] = "gemini"


class Run(Input):
    agent: str = Field(min_length=1, max_length=64)
    prompt: str = Field(min_length=1, max_length=500_000)
    cwd: str = Field(min_length=1, max_length=4096)
    model: str | None = Field(default=None, max_length=200)
    account: str = Field(default="auto", min_length=1, max_length=64)
    timeout: float = Field(default=300.0, gt=0, le=86400)


class Jobs:
    """Web会话内的结果缓存；路由/租约仍然只有Store一个来源。"""

    def __init__(self, home, *, max_running=3, max_queued=32, retention=20):
        self.home = home
        self.max_running = max_running
        self.max_queued = max_queued
        self.retention = retention
        self.rows = {}
        self.tasks = {}
        self.pending = deque()
        self.operations = {}
        self.dedup = {}
        self.closing = False
        self.launchers = []
        self.login_requests = {}

    @property
    def counts(self):
        return {"running": len(self.tasks), "queued": len(self.pending)}

    def start(self, kind, operation, *, dedupe=None, **metadata):
        if self.closing:
            raise SeatMuxError("service_stopping", "服务正在关闭，请稍后重新连接")
        if dedupe is not None and dedupe in self.dedup:
            return self.rows[self.dedup[dedupe]]
        if len(self.tasks) >= self.max_running and len(self.pending) >= self.max_queued:
            raise SeatMuxError("queue_full", "等待队列已满；请等待任务完成或取消不需要的任务")
        key = uuid.uuid4().hex
        row = {**metadata, "id": key, "kind": kind, "status": "queued", "created_at": time.time()}
        self.rows[key] = row
        self.operations[key] = operation
        self.pending.append(key)
        if dedupe is not None:
            self.dedup[dedupe] = key
        self._drain()
        return row

    def _drain(self):
        # 等待项仅保存闭包，不为每个排队请求创建 Task 或提前持有账号租约。
        while not self.closing and self.pending and len(self.tasks) < self.max_running:
            key = self.pending.popleft()
            operation = self.operations.pop(key)
            self.rows[key].update(status="running", started_at=time.time())
            self.tasks[key] = asyncio.create_task(
                self._execute(key, operation), name=f"seatmux.web.{self.rows[key]['kind']}.{key}"
            )

    def _finish(self, key):
        self.tasks.pop(key, None)
        self.operations.pop(key, None)
        self.dedup = {target: value for target, value in self.dedup.items() if value != key}
        # 仅淘汰已结束结果；排队和运行项不会因其他任务完成而消失。
        ended = sorted(
            (row for row in self.rows.values() if row["status"] not in {"running", "queued"}),
            key=lambda row: row["finished_at"],
        )
        for row in ended[:max(0, len(ended) - self.retention)]:
            self.rows.pop(row["id"], None)
        self._drain()

    async def _execute(self, key, operation):
        row = self.rows[key]
        store = None
        try:
            store = Store(self.home)
            result = await operation(store)
            row["result"] = result
            if row["kind"] == "run":
                row["status"] = "success" if result["status"] == "success" else "error"
                if result.get("error"):
                    row["error"] = result["error"]
            elif row["kind"] in {"verify", "agents"}:
                if row["kind"] == "verify":
                    verification = result["verification"]
                    ok = oauth_accepted(verification)
                    error = verification.get("error")
                else:
                    ok = all(item["installed"] for item in result["installations"])
                    error = {"code": "cli_unavailable", "message": "部分官方CLI未通过安装检测。"}
                row["status"] = "success" if ok else "error"
                if not ok:
                    row["error"] = error or {"code": "auth_unverified", "message": "登录态尚未核实。"}
            else:
                ok = bool(result["snapshots"]) and all(q["available"] for q in result["snapshots"])
                row["status"] = "success" if ok else "error"
                if not ok:
                    row["error"] = {
                        "code": "quota_unavailable",
                        "message": "部分配额未知或查询失败，请查看逐账号结果",
                    }
        except asyncio.CancelledError:
            row["status"] = "cancelled"
            row["error"] = {"code": "cancelled", "message": "任务已取消并回收自有进程"}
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
            raise SeatMuxError("job_not_found", "任务不存在或已从本次会话内存缓存移出")
        return self.rows[key]

    async def cancel(self, key):
        row = self.get(key)
        task = self.tasks.get(key)
        if row["status"] == "queued":
            self.pending.remove(key)
        elif task is not None and not task.done():
            if not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        # 包括排队取消和首次调度前取消，此时协程的 finally 尚未运行。
        if row["status"] in {"running", "queued"}:
            row.update(
                status="cancelled",
                finished_at=time.time(),
                error={"code": "cancelled", "message": "任务已取消"},
            )
            self._finish(key)
        return row

    async def close(self):
        self.closing = True
        keys = [key for key, row in self.rows.items() if row["status"] in {"running", "queued"}]
        await asyncio.gather(*(self.cancel(key) for key in keys))
        # 官方登录终端已交给用户，不关闭用户的终端或篡改登录态。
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
                    "message": f"终端启动器退出码{status}；请使用复制的官方登录命令",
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
        raise SeatMuxError("account_disabled", "请先启用账号")
    if account.mode == "managed" and not managed_supported(spec):
        raise SeatMuxError("auth_isolation_unavailable", "该Agent的独立认证隔离未验证")
    if spec.login_args is None:
        raise SeatMuxError("login_not_automated", f"请按官方说明登录：{spec.install_url}")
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
            "message": "当前没有可用GUI/系统终端，请复制命令到本机终端执行；这不表示认证已成功。",
            **details,
        }
    jobs.login_requests.pop(account.name, None)
    try:
        process = subprocess.Popen(
            [launcher, "--title=SeatMux 官方登录", "--hold", "--", *command],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        return {"status": "terminal_unavailable", "message": redact(str(exc)), **details}
    jobs.launchers.append((account.name, process))
    await asyncio.sleep(0.15)
    jobs.reap_launchers()
    result = jobs.login_requests.get(account.name)
    if result and result["status"] == "terminal_unavailable":
        return dict(result, **details)
    result = {
        "status": "terminal_requested",
        "message": "已请求打开官方登录／配置终端；请按官方步骤操作。这不表示认证已成功。",
        **details,
    }
    jobs.login_requests[account.name] = result
    return result


def create_app(home, *, port: int):
    home = Path(home).expanduser().resolve()
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    expected_origin = f"http://127.0.0.1:{port}"
    jobs = Jobs(home)
    quota_pool = QuotaPool(home)
    logins = LoginSessions(home, quota_pool=quota_pool)
    installations = {}

    @asynccontextmanager
    async def lifespan(app):
        with connection(home):
            pass
        if getattr(app.state, "open_url", None):
            url = app.state.open_url
            asyncio.get_running_loop().call_later(
                0.3, lambda: asyncio.create_task(asyncio.to_thread(webbrowser.open, url))
            )
        try:
            yield
        finally:
            await logins.close()
            await jobs.close()
            await quota_pool.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.jobs = jobs
    app.state.logins = logins

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        host = request.headers.get("host", "")
        if host not in allowed_hosts:
            return JSONResponse(
                {"error": {"code": "invalid_host", "message": "仅接受本机 loopback 地址与实际端口"}},
                status_code=403,
            )
        origin = request.headers.get("origin")
        if origin is not None and origin != f"http://{host}":
            return JSONResponse(
                {"error": {"code": "invalid_origin", "message": "拒绝跨站请求"}}, status_code=403
            )
        if request.url.path.startswith("/api/"):
            if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
                return JSONResponse(
                    {"error": {"code": "cross_site_request", "message": "拒绝跨源浏览器请求"}},
                    status_code=403,
                )
            if request.method in {"POST", "PATCH", "DELETE"}:
                if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
                    return JSONResponse(
                        {
                            "error": {
                                "code": "invalid_content_type",
                                "message": "需要application/json",
                            }
                        },
                        status_code=415,
                    )
                size = 0
                chunks = []
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > 2 * 1024 * 1024:
                        return JSONResponse(
                            {"error": {"code": "request_too_large", "message": "请求过大"}},
                            status_code=413,
                        )
                    chunks.append(chunk)
                request._body = b"".join(chunks)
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
            if exc.code in {"account_busy", "account_conflict"}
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
        # 仅允许列表内元数据；不输出home、环境值、认证文件或管理令牌。
        return {
            "version": __version__,
            "listen": expected_origin,
            "security": {
                "loopback_only": True,
                "official_cli_auth": True,
                "credential_import": False,
                "web_job_parallelism": jobs.max_running,
                "web_queue_limit": jobs.max_queued,
                "quota_parallelism": quota_pool.concurrency,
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

    @app.get("/api/accounts")
    async def accounts():
        jobs.reap_launchers()
        with connection(home) as store:
            rows = account_rows(store)
        for row in rows:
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
        if data.label is None and data.enabled is None:
            raise SeatMuxError("invalid_arguments", "请提供友好名称或启用状态")
        with connection(home) as store:
            return {
                "account": asdict(
                    store.update_account(name, label=data.label, enabled=data.enabled)
                )
            }

    @app.delete("/api/accounts/{name}")
    async def remove(name: str, data: ConfirmRemoval):
        if not data.confirmed:
            raise SeatMuxError("confirmation_required", "必须明确确认只移除登记、保留原生凭证")
        with connection(home) as store:
            store.remove_account(name)
        return {"removed": name, "credentials_preserved": True}

    @app.post("/api/accounts/{name}/verify", status_code=202)
    async def verify(name: str, data: Input):
        with connection(home) as store:
            account = store.account(name)
            spec = get_agent(account.agent)
            if not account.enabled:
                raise SeatMuxError("account_disabled", "请先启用账号")

        async def operation(store):
            return {"verification": await verify_account(store, name, quota_pool=quota_pool)}

        return {"job": jobs.start(
            "verify", operation, dedupe=("verify", name), agent=spec.name, account=name,
        )}

    @app.post("/api/accounts/{name}/login")
    async def login(name: str, data: Login):
        with connection(home) as store:
            account = store.account(name)
            if store.inflight().get(name, 0):
                raise SeatMuxError("account_busy", "账号正在使用，不能同时登录")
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
            raise SeatMuxError("quota_query_unsupported", "该Agent没有已实现的官方配额查询")
        if data.account:
            with connection(home) as store:
                if store.account(data.account).agent != spec.name:
                    raise SeatMuxError("account_agent_mismatch", "账号不属于所选Agent")

        progress = {"total": 0, "completed": 0, "succeeded": 0, "failed": 0, "items": []}

        async def operation(store):
            snapshots = await refresh_quotas(
                store, spec, data.group, {data.account} if data.account else None,
                pool=quota_pool, on_progress=progress.update,
            )
            return {"snapshots": [dict(asdict(q), available=q.available()) for q in snapshots]}

        return {"job": jobs.start(
            "quota", operation, dedupe=(spec.name, data.group, data.account),
            agent=spec.name, account=data.account, group=data.group, progress=progress,
        )}

    @app.post("/api/runs", status_code=202)
    async def run(data: Run):
        spec = get_agent(data.agent)
        request = RunRequest(
            spec.name, data.prompt, data.model, data.account, data.cwd, data.timeout
        )

        async def operation(store):
            return (await run_request(store, request, quota_pool=quota_pool)).to_dict()

        return {"job": jobs.start(
            "run", operation, agent=spec.name, account=data.account, model=data.model,
        )}

    @app.get("/api/jobs")
    async def list_jobs():
        # 列表不反复传输可能达8MiB的正文；详情接口返回完整结果。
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

    @app.post("/api/jobs/{key}/cancel")
    async def cancel(key: str, data: Input):
        return {"job": await jobs.cancel(key)}

    app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="ui")
    return app


def serve(home, *, port=8765, open_browser=True):
    import uvicorn

    if not 0 <= port <= 65535:
        raise SeatMuxError("invalid_port", "端口必须为0–65535；0由系统选择空闲端口", 2)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen(128)
        port = sock.getsockname()[1]
        app = create_app(home, port=port)
        url = f"http://127.0.0.1:{port}/"
        print(f"SeatMux 本机管理界面：{url}", flush=True)
        print("本机免令牌；仅监听回环地址。官方认证与任务结果不会作为账号凭据导入。", flush=True)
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
            "ui_start_failed", f"本机界面启动失败：{exc}；端口占用时使用 --port 其它端口"
        ) from exc
    finally:
        sock.close()
