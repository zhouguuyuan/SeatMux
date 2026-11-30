"""仅本机访问的管理前端；官方认证始终在原生终端完成。"""

from __future__ import annotations

import asyncio
import os
import secrets
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
import webbrowser
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from seatmux import __version__
from seatmux.adapters.registry import AGENTS, get_agent, resolve_executable
from seatmux.models import RunRequest, SeatMuxError
from seatmux.operations import (
    account_rows,
    isolation_kind,
    managed_supported,
    refresh_quotas,
    register_account,
    run_request,
)
from seatmux.runtime import redact
from seatmux.store import Store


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

    def __init__(self, home):
        self.home = home
        self.rows = {}
        self.tasks = {}
        self.launchers = []
        self.login_requests = {}

    def start(self, kind, operation, **metadata):
        if any(not task.done() for task in self.tasks.values()):
            raise SeatMuxError("ui_busy", "已有前端任务正在执行；请等待完成或取消后再操作")
        # 正文仅存在内存，限制为最近20个完成结果，不影响账号条数。
        for key in list(self.rows)[:-19]:
            if self.rows[key]["status"] != "running":
                self.rows.pop(key)
                self.tasks.pop(key, None)
        key = uuid.uuid4().hex
        row = {**metadata, "id": key, "kind": kind, "status": "running", "created_at": time.time()}
        self.rows[key] = row

        async def execute():
            store = None
            try:
                store = Store(self.home)
                result = await operation(store)
                row["result"] = result
                if kind == "run":
                    row["status"] = "success" if result["status"] == "success" else "error"
                    if result.get("error"):
                        row["error"] = result["error"]
                else:
                    ok = bool(result["snapshots"]) and all(
                        q["available"] for q in result["snapshots"]
                    )
                    row["status"] = "success" if ok else "error"
                    if not ok:
                        row["error"] = {
                            "code": "quota_unavailable",
                            "message": "部分配额未知或查询失败，请查看具体账号结果",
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
                if store is not None:
                    store.close()
                row["finished_at"] = time.time()

        self.tasks[key] = asyncio.create_task(execute(), name=f"seatmux.web.{kind}.{key}")
        return row

    def get(self, key):
        if key not in self.rows:
            raise SeatMuxError("job_not_found", "任务不存在或已从本次会话内存缓存移出")
        return self.rows[key]

    async def cancel(self, key):
        row = self.get(key)
        task = self.tasks.get(key)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            # task在第一次调度前就取消时，协程finally不会执行。
            if row["status"] == "running":
                row.update(
                    status="cancelled",
                    finished_at=time.time(),
                    error={"code": "cancelled", "message": "任务已取消"},
                )
        return row

    async def close(self):
        for key in list(self.tasks):
            await self.cancel(key)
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
    launcher = shutil.which("xdg-terminal-exec")
    if not launcher or not (
        sys.platform.startswith("linux")
        and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    ):
        return {
            "status": "terminal_unavailable",
            "message": "当前没有可用GUI/系统终端，请复制命令到本机终端执行",
            "command": fallback,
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
        return {"status": "terminal_unavailable", "message": redact(str(exc)), "command": fallback}
    jobs.launchers.append((account.name, process))
    await asyncio.sleep(0.15)
    jobs.reap_launchers()
    result = jobs.login_requests.get(account.name)
    if result and result["status"] == "terminal_unavailable":
        return dict(result, command=fallback)
    result = {
        "status": "terminal_requested",
        "message": "已请求打开官方登录终端；完成后请刷新验证。这不表示认证已成功。",
        "command": fallback,
    }
    jobs.login_requests[account.name] = result
    return result


def create_app(home, *, token: str, port: int):
    home = Path(home).expanduser().resolve()
    expected_host = f"127.0.0.1:{port}"
    expected_origin = f"http://{expected_host}"
    jobs = Jobs(home)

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
            await jobs.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.jobs = jobs

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if request.headers.get("host") != expected_host:
            return JSONResponse(
                {"error": {"code": "invalid_host", "message": "仅接受启动链接中的本机地址"}},
                status_code=403,
            )
        origin = request.headers.get("origin")
        if origin is not None and origin != expected_origin:
            return JSONResponse(
                {"error": {"code": "invalid_origin", "message": "拒绝跨站请求"}}, status_code=403
            )
        if request.url.path.startswith("/api/"):
            provided = request.headers.get("x-seatmux-token", "")
            if not secrets.compare_digest(provided.encode(), token.encode()):
                return JSONResponse(
                    {
                        "error": {
                            "code": "unauthorized",
                            "message": "请从seatmux ui打印的本机启动链接打开",
                        }
                    },
                    status_code=401,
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
            404
            if exc.code in {"account_not_found", "job_not_found"}
            else 409
            if exc.code in {"account_busy", "account_conflict", "ui_busy"}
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

    @app.get("/api/agents")
    async def agents():
        return {
            "agents": [
                dict(
                    asdict(spec),
                    profile_isolation=isolation_kind(spec),
                    managed_supported=managed_supported(spec),
                )
                for spec in AGENTS.values()
            ]
        }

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
                agent=get_agent(agent).name if agent else None,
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
                "web_job_parallelism": 1,
                "result_retention": 20,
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

    @app.post("/api/accounts/{name}/login")
    async def login(name: str, data: Input):
        with connection(home) as store:
            account = store.account(name)
            if store.inflight().get(name, 0):
                raise SeatMuxError("account_busy", "账号正在使用，不能同时登录")
        return await open_login(home, account, jobs)

    @app.post("/api/quota/refresh", status_code=202)
    async def refresh(data: Refresh):
        spec = get_agent(data.agent)
        if not spec.quota_supported:
            raise SeatMuxError("quota_query_unsupported", "该Agent没有已实现的官方配额查询")
        if data.account:
            with connection(home) as store:
                if store.account(data.account).agent != spec.name:
                    raise SeatMuxError("account_agent_mismatch", "账号不属于所选Agent")

        async def operation(store):
            snapshots = await refresh_quotas(
                store, spec, data.group, {data.account} if data.account else None
            )
            return {"snapshots": [dict(asdict(q), available=q.available()) for q in snapshots]}

        return {"job": jobs.start("quota", operation, agent=spec.name, account=data.account)}

    @app.post("/api/runs", status_code=202)
    async def run(data: Run):
        spec = get_agent(data.agent)
        request = RunRequest(
            spec.name, data.prompt, data.model, data.account, data.cwd, data.timeout
        )

        async def operation(store):
            return (await run_request(store, request)).to_dict()

        return {"job": jobs.start("run", operation, agent=spec.name, account=data.account)}

    @app.get("/api/jobs")
    async def list_jobs():
        # 列表不反复传输可能达8MiB的正文；详情接口返回完整结果。
        return {
            "jobs": [
                {k: v for k, v in row.items() if k != "result"}
                for row in reversed(list(jobs.rows.values()))
            ],
            "completed_retention": 20,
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
    token = secrets.token_urlsafe(32)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen(128)
        port = sock.getsockname()[1]
        app = create_app(home, token=token, port=port)
        url = f"http://127.0.0.1:{port}/#token={token}"
        print(f"SeatMux 本机管理界面：{url}", flush=True)
        print("仅本机访问；官方认证在独立终端完成。Web结果仅在本次服务内存中保留。", flush=True)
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
