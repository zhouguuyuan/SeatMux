"""命令行入口：默认JSON输出，登录阶段才允许交互。"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import signal
import sqlite3
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from seatmux import __version__
from seatmux.adapters.registry import AGENTS, get_agent, validate_account
from seatmux.models import QuotaSnapshot, RunRequest, SeatMuxError, model_group
from seatmux.operations import (
    isolation_kind as _isolation_kind,
)
from seatmux.operations import (
    protected_paths as _protected_paths,
)
from seatmux.operations import (
    refresh_quotas as _refresh,
)
from seatmux.operations import (
    register_account,
    run_request,
)
from seatmux.runtime import build_environment, official_command, redact
from seatmux.store import Store, default_home
from seatmux.verification import (
    detect_installations,
    invalidate_verification,
    oauth_accepted,
    verify_account,
)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise SeatMuxError("invalid_arguments", message, 2)


def parser():
    from seatmux.service import configure_parser

    root = Parser(
        prog="seatmux",
        description="本机 Agent 账号台：直接打开页面、一键官方认证与用户服务管理",
        epilog="快速开始：seatmux start；自启动：seatmux autostart enable；前台：seatmux ui",
    )
    root.add_argument("--version", action="version", version=f"SeatMux {__version__}")
    root.add_argument(
        "--home",
        type=Path,
        default=os.environ.get("SEATMUX_HOME"),
        help="SeatMux状态根；agy managed的官方认证保存在其私有profiles子目录",
    )
    sub = root.add_subparsers(dest="command", required=True)
    configure_parser(sub)
    agents = sub.add_parser("agents").add_subparsers(dest="action", required=True)
    agents.add_parser("list").add_argument("--json", action="store_true")
    doctor = sub.add_parser("doctor")
    doctor.add_argument("--agent")
    doctor.add_argument("--json", action="store_true")
    ui = sub.add_parser("ui", help="打开仅本机访问的动态账号管理界面")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--no-open", action="store_true")
    accounts = sub.add_parser("accounts").add_subparsers(dest="action", required=True)
    add = accounts.add_parser("add")
    add.add_argument("--agent", required=True)
    add.add_argument("--name", help="稳定ID；省略时自动生成，不预设账号数量")
    add.add_argument("--label", default="", help="可选中文友好名称，不改变认证profile")
    add.add_argument("--profile", type=Path)
    add.add_argument("--binary", help="已安装官方CLI的明确路径；不下载软件")
    add.add_argument("--current", action="store_true", help="已停用：OAuth-only必须新建独立managed账号")
    add.add_argument("--max-parallel", type=int, default=1)
    add.add_argument(
        "--allow-env", action="append", default=[], help="已停用：OAuth-only禁止认证环境放行"
    )
    add.add_argument("--json", action="store_true")
    verify = accounts.add_parser("verify", help="通过官方CLI检查明确账号的登录态，不生成内容")
    verify.add_argument("name")
    verify.add_argument("--json", action="store_true")
    listing = accounts.add_parser("list")
    listing.add_argument("--agent")
    listing.add_argument("--json", action="store_true")
    for action in ("login", "enable", "disable"):
        child = accounts.add_parser(action)
        child.add_argument("name")
    rename = accounts.add_parser("label")
    rename.add_argument("name")
    rename.add_argument("label")
    remove = accounts.add_parser("remove")
    remove.add_argument("name")
    remove.add_argument("--confirm", action="store_true", help="只移除登记，保留官方凭证")
    quota = sub.add_parser("quota").add_subparsers(dest="action", required=True)
    for action in ("refresh", "show"):
        child = quota.add_parser(action)
        child.add_argument("--agent", required=True)
        child.add_argument("--account")
        child.add_argument("--model")
        child.add_argument("--group", help="明确配额组，例如gemini或3p")
        child.add_argument("--json", action="store_true")
    run = sub.add_parser("run")
    run.add_argument("--agent", required=True)
    run.add_argument("--model")
    run.add_argument("--account", default="auto")
    prompts = run.add_mutually_exclusive_group()
    prompts.add_argument("--prompt")
    prompts.add_argument("--prompt-file", type=Path)
    run.add_argument("--cwd", type=Path, default=Path.cwd())
    run.add_argument("--timeout", type=float, default=300)
    run.add_argument("--json", action="store_true")
    return root


def emit(value):
    print(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _group(args, spec):
    if args.group:
        if spec.name == "antigravity" and args.group not in {"gemini", "3p"}:
            raise SeatMuxError("unknown_quota_group", "Antigravity配额组必须为gemini或3p")
        return args.group
    return model_group(spec.name, args.model)


async def _doctor(name: str | None):
    rows = await detect_installations(name)
    for row in rows:
        spec = get_agent(row["agent"])
        row.update(
            backend=spec.backend, profile_isolation=_isolation_kind(spec),
            quota="probe-required" if spec.quota_supported else "unknown",
            live_verified=False, note=spec.note, install_url=spec.install_url,
        )
    return rows


async def _run(store, args):
    spec = get_agent(args.agent)
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise SeatMuxError("invalid_timeout", "timeout必须是有限正数", 2)
    if not args.cwd.is_dir():
        raise SeatMuxError("invalid_cwd", "工作目录不存在", 2)
    if args.prompt is not None:
        prompt = args.prompt
    elif args.prompt_file:
        prompt = args.prompt_file.read_text()
    elif not sys.stdin.isatty():
        prompt = sys.stdin.read()
    else:
        raise SeatMuxError("prompt_required", "需要--prompt、--prompt-file或stdin", 2)
    if not prompt.strip():
        raise SeatMuxError("prompt_required", "任务不能为空", 2)
    request = RunRequest(
        spec.name, prompt, args.model, args.account, str(args.cwd.absolute()), args.timeout
    )
    result = await run_request(store, request)
    emit(result.to_dict())
    return 0 if result.status == "success" else 1


def _finish_login_group(process):
    # 仅回收以 start_new_session 创建的自有登录／配置进程组。
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def _login(store, account):
    spec = get_agent(account.agent)
    isolated = spec.name == "antigravity" and account.mode == "managed"
    # dsh web 是前台配置服务而非 TUI，独立进程组便于退出时回收服务子孙；
    # 其他官方 TUI 保留调用者的控制终端，避免交互输入被 SIGTTIN 挂起。
    grouped = isolated or spec.name == "deepseek"
    protected = _protected_paths(store)
    from seatmux.adapters.agy_isolation import validate_profile

    validate_profile(account, store.home, create=True, protected_paths=protected)
    validate_account(spec, account, state_home=store.home, protected_paths=protected)
    if spec.login_args is None:
        raise SeatMuxError("login_not_automated", f"请按 {spec.install_url} 使用官方登录入口")
    argv = official_command(spec, account, spec.login_args)
    env, cwd = build_environment(spec, account), None
    if isolated:
        from seatmux.adapters.agy_isolation import prepare_agy_launch

        argv, env, cwd = prepare_agy_launch(
            account,
            argv,
            state_home=store.home,
            protected_paths=protected,
        )
    lease, process = None, None
    try:
        _, lease = store.reserve(spec.name, "auth", account.name)
        invalidate_verification(store, account.name)
        print("现在转入官方CLI登录／配置；SeatMux不处理密码或token。", file=sys.stderr)
        if spec.login_hint:
            print(spec.login_hint, file=sys.stderr)
        if spec.login_url:
            print(f"官方认证说明：{spec.login_url}", file=sys.stderr)
        if isolated:
            print(
                "宿主浏览器/keyring不转发；按官方打印的URL/终端步骤操作，失败不会回退宿主。",
                file=sys.stderr,
            )
        # 继承stdio，只在用户显式执行accounts login时运行官方认证。
        process = subprocess.Popen(
            argv,
            env=env,
            cwd=cwd,
            start_new_session=grouped,
            umask=0o077 if isolated else -1,
        )
        try:
            code = process.wait()
            if code:
                print(
                    f"官方CLI退出码 {code}；请检查上述输出、安装版本和官方认证说明。",
                    file=sys.stderr,
                )
            if code == 0:
                if grouped:
                    _finish_login_group(process)
                    process = None
                store.release(lease)
                lease = None
                verification = asyncio.run(verify_account(store, account.name))
                print(
                    f"官方登录态检查：{verification['status']}；"
                    "这不表示已通过真实生成或身份归属验收。", file=sys.stderr,
                )
                return 0 if oauth_accepted(verification) else 1
            return 130 if code == -signal.SIGINT else code
        except KeyboardInterrupt:
            try:
                if grouped:
                    os.killpg(process.pid, signal.SIGINT)
                else:
                    process.send_signal(signal.SIGINT)
            except ProcessLookupError:
                pass
            if not grouped:
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait()
            return 130
    finally:
        try:
            if grouped and process is not None:
                _finish_login_group(process)
        finally:
            if lease is not None:
                store.release(lease)


def main(argv=None):
    store = None
    try:
        from seatmux import service

        arguments = list(sys.argv[1:] if argv is None else argv)
        args = parser().parse_args(arguments or ["start"])
        if args.command in service.COMMANDS:
            return service.handle(args)
        if args.command == "agents":
            emit(
                [
                    dict(asdict(spec), profile_isolation=_isolation_kind(spec), live_verified=False)
                    for spec in AGENTS.values()
                ]
            )
            return 0
        if args.command == "doctor":
            rows = asyncio.run(_doctor(args.agent))
            emit(rows)
            return 0 if all(row["installed"] for row in rows) else 1
        if args.command == "ui":
            try:
                from seatmux.web import serve
            except ImportError as exc:
                raise SeatMuxError(
                    "web_not_installed", "前端依赖未安装；执行 uv sync --extra web", 69
                ) from exc
            return serve(args.home or default_home(), port=args.port, open_browser=not args.no_open)
        store = Store(args.home or default_home())
        if args.command == "accounts":
            if args.action == "add":
                spec = get_agent(args.agent)
                if args.current and args.profile:
                    raise SeatMuxError("invalid_arguments", "--current与--profile互斥", 2)
                account = register_account(
                    store,
                    spec.name,
                    name=args.name,
                    label=args.label,
                    profile=args.profile,
                    executable=args.binary,
                    mode="current" if args.current else "managed",
                    max_parallel=args.max_parallel,
                    allowed_env=args.allow_env,
                )
                emit(dict(asdict(account), isolation=_isolation_kind(spec, current=args.current)))
            elif args.action == "list":
                agent = get_agent(args.agent).name if args.agent else None
                from seatmux.operations import account_rows

                emit([row for row in account_rows(store) if not agent or row["agent"] == agent])
            elif args.action == "verify":
                verification = asyncio.run(verify_account(store, args.name))
                emit(verification)
                return 0 if oauth_accepted(verification) else 1
            elif args.action == "login":
                return _login(store, store.account(args.name))
            elif args.action == "label":
                emit(asdict(store.update_account(args.name, label=args.label)))
            elif args.action == "remove":
                if not args.confirm:
                    raise SeatMuxError(
                        "confirmation_required", "请用--confirm确认只移除登记；官方凭证会保留", 2
                    )
                store.remove_account(args.name)
                emit({"removed": args.name, "credentials_preserved": True})
            else:
                store.set_enabled(args.name, args.action == "enable")
                emit({"account": args.name, "enabled": args.action == "enable"})
            return 0
        if args.command == "quota":
            spec = get_agent(args.agent)
            group = _group(args, spec)
            if args.account:
                account = store.account(args.account)
                if account.agent != spec.name:
                    raise SeatMuxError("account_agent_mismatch", "账号不属于所选Agent")
            if args.action == "refresh":
                snapshots = asyncio.run(
                    _refresh(store, spec, group, {args.account} if args.account else None)
                )
            else:
                snapshots = [
                    store.quota(a.name, group) or QuotaSnapshot(a.name, group, error="not_measured")
                    for a in store.accounts(spec.name)
                    if not args.account or a.name == args.account
                ]
            emit([dict(asdict(q), available=q.available()) for q in snapshots])
            return 0 if snapshots and all(q.available() for q in snapshots) else 1
        return asyncio.run(_run(store, args))
    except SeatMuxError as exc:
        emit(
            {
                "schema_version": 1,
                "status": "error",
                "error": {"code": exc.code, "message": redact(exc.message)},
            }
        )
        return exc.exit_code
    except KeyboardInterrupt:
        emit(
            {
                "schema_version": 1,
                "status": "cancelled",
                "error": {"code": "cancelled", "message": "用户取消；已回收自有任务"},
            }
        )
        return 130
    except (OSError, ValueError, sqlite3.Error) as exc:
        emit(
            {
                "schema_version": 1,
                "status": "error",
                "error": {"code": "local_error", "message": redact(str(exc))},
            }
        )
        return 1
    finally:
        if store:
            store.close()
