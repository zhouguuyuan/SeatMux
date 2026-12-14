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
from seatmux.contract import build_schema, error_hint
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


def _parallel_limit(value):
    if value.lower() == "unlimited":
        return 0
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("并发必须为非负整数或unlimited") from None
    if number < 0:
        raise argparse.ArgumentTypeError("并发必须为非负整数或unlimited")
    return number


def parser():
    from seatmux import deploy
    from seatmux.service import configure_parser

    root = Parser(
        prog="seatmux",
        description="调度 agent 的官方 harness 入口：发现能力、选择账号、执行任务并返回 JSON",
        epilog="Agent 接入：seatmux schema → seatmux accounts list → seatmux run；"
        "--home 放在子命令前。人工管理台：seatmux start；无参数仍默认 start。",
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
    deploy.configure_parser(sub)
    settings = sub.add_parser("settings", help="读取或设置服务共用的并发和周期检查配置")
    for key in ("task_parallelism", "task_queue_limit", "check_parallelism", "check_queue_limit"):
        settings.add_argument("--" + key.replace("_", "-"), type=int)
    settings.add_argument("--health-interval", type=float)
    settings.add_argument("--quota-transport", choices=("auto", "cli"),
                          help="auto优先只读额度直查；cli仅委托官方命令，不读取凭据")
    settings.add_argument("--json", action="store_true")
    schema = sub.add_parser("schema", help="只读获取 agent 调用契约；不创建状态或探测官方 CLI")
    schema.add_argument("--json", action="store_true", help="兼容开关；默认已输出 JSON")
    agents = sub.add_parser("agents", help="列出支持的 harness 静态能力").add_subparsers(
        dest="action", required=True,
    )
    agents.add_parser("list", help="静态能力目录，不代表已安装或登录").add_argument(
        "--json", action="store_true",
    )
    doctor = sub.add_parser("doctor", help="检查本机官方 CLI 安装与版本，不运行生成任务")
    doctor.add_argument("--agent")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--deploy", action="store_true",
                        help="检查服务/端口/代理/linger/版本，失败项附修复命令")
    doctor.add_argument("--unit", default=argparse.SUPPRESS)
    gateway = sub.add_parser("gateway", help="启动同一个本机网关；一次任务/模型调用，无需打开浏览器")
    gateway.add_argument("--port", type=int, default=8765, help="loopback 端口；0自动选择空闲端口")
    ui = sub.add_parser("ui", help="打开仅本机访问的动态账号管理界面")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--no-open", action="store_true")
    accounts = sub.add_parser("accounts", help="查询账号 ID 或管理独立 OAuth profile").add_subparsers(
        dest="action", required=True,
    )
    add = accounts.add_parser("add", help="登记独立账号；不自动登录")
    add.add_argument("--agent", required=True)
    add.add_argument("--name", help="稳定ID；省略时自动生成，不预设账号数量")
    add.add_argument("--label", default="", help="可选中文友好名称，不改变认证profile")
    add.add_argument("--profile", type=Path)
    add.add_argument("--binary", help="已安装官方CLI的明确路径；不下载软件")
    add.add_argument("--current", action="store_true", help="已停用：OAuth-only必须新建独立managed账号")
    add.add_argument("--max-parallel", type=_parallel_limit, default=None,
                     help="agy默认unlimited；0或unlimited不设账号上限，正整数为显式限额")
    add.add_argument(
        "--allow-env", action="append", default=[], help="已停用：OAuth-only禁止认证环境放行"
    )
    add.add_argument("--json", action="store_true")
    verify = accounts.add_parser("verify", help="通过官方CLI检查明确账号的登录态，不生成内容")
    verify.add_argument("name")
    verify.add_argument("--json", action="store_true")
    listing = accounts.add_parser("list", help="查询稳定账号 ID、启用状态及缓存摘要，不执行官方 CLI")
    listing.add_argument("--agent", help="仅查看该 harness 的账号，接受 schema 中的别名")
    listing.add_argument("--json", action="store_true")
    for action in ("login", "enable", "disable"):
        child = accounts.add_parser(action)
        child.add_argument("name")
    parallel = accounts.add_parser("set-parallel", help="设置账号任务并发；agy支持unlimited")
    parallel.add_argument("name")
    parallel.add_argument("limit", type=_parallel_limit)
    rename = accounts.add_parser("label")
    rename.add_argument("name")
    rename.add_argument("label")
    remove = accounts.add_parser("remove")
    remove.add_argument("name")
    remove.add_argument("--confirm", action="store_true", help="只移除登记，保留官方凭证")
    quota = sub.add_parser("quota", help="诊断配额；agy run 已自动刷新过期数据").add_subparsers(
        dest="action", required=True,
    )
    for action in ("refresh", "show"):
        child = quota.add_parser(action, help="查询官方配额" if action == "refresh" else "读取缓存，不联网")
        child.add_argument("--agent", required=True)
        child.add_argument("--account")
        child.add_argument("--model")
        child.add_argument("--group", help="明确配额组，例如gemini或3p")
        child.add_argument("--json", action="store_true")
    sub.add_parser("model-session", help="网关原生模型会话：stdin/stdout NDJSON，工具由调用方执行")
    run = sub.add_parser(
        "run", help="执行一次任务；stdin 输入、stdout 单个 JSON，无需启动 Web",
        description="一次任务，一个 JSON；默认不自动重试或切换账号重放。",
        epilog="输入为 --prompt / --prompt-file / stdin 三选一；未传显式输入时读取非终端 stdin。"
        "示例：printf '%s' '分析项目' | seatmux run --agent cc --account ACCOUNT_ID --cwd PROJECT_DIR；"
        "更多契约：seatmux schema。",
    )
    run.add_argument("--agent", required=True, help="harness 名称或别名：agy、cc、codex（见 schema）")
    run.add_argument("--model", help="官方模型 ID；agy auto 必须明确，不猜测可用模型")
    run.add_argument("--account", default="auto", help="默认 auto；agy 按官方配额选号，CC/Codex 请指定账号 ID")
    prompts = run.add_mutually_exclusive_group()
    prompts.add_argument("--prompt", help="任务文本；长任务建议 stdin 或文件")
    prompts.add_argument("--prompt-file", type=Path, help="读取 UTF-8 任务文件；不与其他输入同时使用")
    run.add_argument("--cwd", type=Path, default=Path.cwd(), help="项目工作目录，默认调用方当前目录")
    run.add_argument(
        "--workspace-include", action="append", default=[], metavar="RELPATH",
        help="managed agy：向.claude只读合成根显式绑定子项目；可重复，不暴露认证/会话入口",
    )
    run.add_argument(
        "--workspace-exclude", action="append", default=[], metavar="RELPATH",
        help="managed agy：以不可写的空挂载隐藏工作区内路径；可重复，不修改宿主内容",
    )
    run.add_argument("--timeout", type=float, default=300, help="总时限（秒），包含选号/认证/执行，默认 300")
    run.add_argument("--allow-tool", action="append", default=[], metavar="NAME",
                     help="仅 agy ACP：授权本任务工具，可重复；'*' 允许全部原生工具，保留原生拒绝与隔离")
    run.add_argument("--json", action="store_true", help="兼容开关；省略时同样输出单行 JSON")
    return root


def emit(value):
    print(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _with_error_hint(value):
    error = value.get("error")
    if isinstance(error, dict) and (hint := error_hint(error.get("code"))):
        value = {**value, "error": {**error, "hint": redact(hint)}}
    return value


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
        try:
            prompt = args.prompt_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise SeatMuxError(
                "prompt_file_error", "无法读取 UTF-8 任务文件；请检查路径、权限和编码。", 2,
            ) from exc
    elif not sys.stdin.isatty():
        prompt = sys.stdin.read()
    else:
        raise SeatMuxError("prompt_required", "需要--prompt、--prompt-file或stdin", 2)
    if not prompt.strip():
        raise SeatMuxError("prompt_required", "任务不能为空", 2)
    if args.allow_tool and spec.backend != "acp":
        raise SeatMuxError("unsupported_parameter", "--allow-tool 仅适用于 agy ACP；不会放宽其他 CLI 权限", 2)
    request = RunRequest(
        spec.name, prompt, args.model, args.account, str(args.cwd.absolute()), args.timeout,
        allowed_tools=tuple(args.allow_tool),
        workspace_include=tuple(args.workspace_include),
        workspace_exclude=tuple(args.workspace_exclude),
    )
    result = await run_request(store, request)
    emit(_with_error_hint(result.to_dict()))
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
        root = parser()
        args = root.parse_args(arguments or ["start"])
        if args.command == "schema":
            emit(build_schema(root))
            return 0
        if args.command in service.COMMANDS:
            return service.handle(args)
        from seatmux import deploy

        if args.command in deploy.COMMANDS:
            return deploy.handle(args)
        if args.command == "doctor" and args.deploy:
            rows = deploy.checks(service._service_config(args))
            emit(rows)
            return 1 if any(row["status"] == "fail" for row in rows) else 0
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
        if args.command in {"ui", "gateway"}:
            try:
                from seatmux.web import serve
            except ImportError as exc:
                raise SeatMuxError(
                    "web_not_installed", "前端依赖未安装；执行 uv sync --extra web", 69
                ) from exc
            return serve(args.home or default_home(), port=args.port,
                         open_browser=args.command == "ui" and not args.no_open)
        store = Store(args.home or default_home())
        if args.command == "settings":
            from seatmux.settings import DEFAULT_SETTINGS, read_settings, update_settings
            changes = {key: getattr(args, key) for key in DEFAULT_SETTINGS
                       if getattr(args, key, None) is not None}
            emit({"settings": update_settings(store.home, changes) if changes
                  else read_settings(store.home)})
            return 0
        if args.command == "model-session":
            from seatmux.messages import serve

            return asyncio.run(serve(store))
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
            elif args.action == "set-parallel":
                emit(asdict(store.update_account(args.name, max_parallel=args.limit)))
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
            _with_error_hint({
                "schema_version": 1,
                "status": "error",
                "error": {"code": exc.code, "message": redact(exc.message)},
            })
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
