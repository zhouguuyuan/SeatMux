"""Command-line entry point: JSON output by default; interaction is allowed only during sign-in."""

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
        raise argparse.ArgumentTypeError("concurrency must be a non-negative integer or unlimited") from None
    if number < 0:
        raise argparse.ArgumentTypeError("concurrency must be a non-negative integer or unlimited")
    return number


def parser():
    from seatmux import deploy
    from seatmux.service import configure_parser

    root = Parser(
        prog="seatmux",
        description="Dispatch official agent harnesses: discover capabilities, select accounts, run tasks, and return JSON",
        epilog="Agent integration: seatmux schema → seatmux accounts list → seatmux run; "
        "--home goes before the subcommand. Human console: seatmux start; no arguments still defaults to start.",
    )
    root.add_argument("--version", action="version", version=f"SeatMux {__version__}")
    root.add_argument(
        "--home",
        type=Path,
        default=os.environ.get("SEATMUX_HOME"),
        help="SeatMux state root; agy managed official authentication lives in its private profiles subdirectory",
    )
    sub = root.add_subparsers(dest="command", required=True)
    configure_parser(sub)
    deploy.configure_parser(sub)
    settings = sub.add_parser("settings", help="Read or set shared service concurrency and periodic check settings")
    for key in ("task_parallelism", "task_queue_limit", "check_parallelism", "check_queue_limit"):
        settings.add_argument("--" + key.replace("_", "-"), type=int)
    settings.add_argument("--health-interval", type=float)
    settings.add_argument("--quota-transport", choices=("auto", "cli"),
                          help="auto prefers the read-only direct quota query; cli only delegates to the official command and never reads credentials")
    settings.add_argument("--json", action="store_true")
    schema = sub.add_parser("schema", help="Read-only agent invocation contract; creates no state and probes no official CLI")
    schema.add_argument("--json", action="store_true", help="Compatibility switch; JSON is already the default output")
    agents = sub.add_parser("agents", help="List static capabilities of supported harnesses").add_subparsers(
        dest="action", required=True,
    )
    agents.add_parser("list", help="Static capability catalog; does not mean installed or signed in").add_argument(
        "--json", action="store_true",
    )
    doctor = sub.add_parser("doctor", help="Check local official CLI installation and version without running a generation task")
    doctor.add_argument("--agent")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--deploy", action="store_true",
                        help="Check service/port/proxy/linger/version, with a fix command for each failure")
    doctor.add_argument("--unit", default=argparse.SUPPRESS)
    gateway = sub.add_parser("gateway", help="Start the same local gateway; one task/model call with no browser needed")
    gateway.add_argument("--port", type=int, default=8765, help="loopback port; 0 picks a free port automatically")
    ui = sub.add_parser("ui", help="Open the local-only dynamic account management console")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--no-open", action="store_true")
    accounts = sub.add_parser("accounts", help="Query account IDs or manage independent OAuth profiles").add_subparsers(
        dest="action", required=True,
    )
    add = accounts.add_parser("add", help="Register an independent account; does not sign in automatically")
    add.add_argument("--agent", required=True)
    add.add_argument("--name", help="Stable ID; generated automatically when omitted, with no preset account count")
    add.add_argument("--label", default="", help="Optional display name; does not change the authentication profile")
    add.add_argument("--profile", type=Path)
    add.add_argument("--binary", help="Explicit path to an installed official CLI; nothing is downloaded")
    add.add_argument("--current", action="store_true", help="Disabled: OAuth-only requires a new independent managed account")
    add.add_argument("--max-parallel", type=_parallel_limit, default=None,
                     help="agy defaults to unlimited; 0 or unlimited sets no account limit, a positive integer is an explicit limit")
    add.add_argument(
        "--allow-env", action="append", default=[], help="Disabled: OAuth-only forbids authentication environment overrides"
    )
    add.add_argument("--json", action="store_true")
    verify = accounts.add_parser("verify", help="Check an explicit account's sign-in state through the official CLI without generating content")
    verify.add_argument("name")
    verify.add_argument("--json", action="store_true")
    listing = accounts.add_parser("list", help="Query stable account IDs, enabled state, and cached summaries without running the official CLI")
    listing.add_argument("--agent", help="Show only this harness's accounts; accepts aliases from schema")
    listing.add_argument("--json", action="store_true")
    for action in ("login", "enable", "disable"):
        child = accounts.add_parser(action)
        child.add_argument("name")
    parallel = accounts.add_parser("set-parallel", help="Set account task concurrency; agy supports unlimited")
    parallel.add_argument("name")
    parallel.add_argument("limit", type=_parallel_limit)
    rename = accounts.add_parser("label")
    rename.add_argument("name")
    rename.add_argument("label")
    remove = accounts.add_parser("remove")
    remove.add_argument("name")
    remove.add_argument("--confirm", action="store_true", help="Remove only the registration and keep official credentials")
    quota = sub.add_parser("quota", help="Diagnose quota; agy run already refreshes stale data automatically").add_subparsers(
        dest="action", required=True,
    )
    for action in ("refresh", "show"):
        child = quota.add_parser(action, help="Query official quota" if action == "refresh" else "Read the cache without network access")
        child.add_argument("--agent", required=True)
        child.add_argument("--account")
        child.add_argument("--model")
        child.add_argument("--group", help="Explicit quota group, for example gemini or 3p")
        child.add_argument("--json", action="store_true")
    sub.add_parser("model-session", help="Gateway native model session: stdin/stdout NDJSON; the caller executes tools")
    run = sub.add_parser(
        "run", help="Run one task; stdin input, one JSON on stdout, no Web service needed",
        description="One task, one JSON; by default no automatic retry or replay on another account.",
        epilog="Input is one of --prompt / --prompt-file / stdin; without explicit input, non-terminal stdin is read. "
        "Example: printf '%s' 'Analyze the project' | seatmux run --agent cc --account ACCOUNT_ID --cwd PROJECT_DIR. "
        "Full contract: seatmux schema.",
    )
    run.add_argument("--agent", required=True, help="harness name or alias: agy, cc, codex (see schema)")
    run.add_argument("--model", help="Official model ID; required for agy auto, available models are never guessed")
    run.add_argument("--account", default="auto", help="Default auto; agy selects by official quota, CC/Codex need an account ID")
    prompts = run.add_mutually_exclusive_group()
    prompts.add_argument("--prompt", help="Task text; prefer stdin or a file for long tasks")
    prompts.add_argument("--prompt-file", type=Path, help="Read a UTF-8 task file; cannot be combined with other input")
    run.add_argument("--cwd", type=Path, default=Path.cwd(), help="Project working directory; defaults to the caller's current directory")
    run.add_argument(
        "--workspace-include", action="append", default=[], metavar="RELPATH",
        help="managed agy: explicitly bind a subproject into the read-only .claude synthetic root; repeatable, never exposes authentication/session entry points",
    )
    run.add_argument(
        "--workspace-exclude", action="append", default=[], metavar="RELPATH",
        help="managed agy: hide a path inside the workspace with a read-only empty mount; repeatable, host content is unchanged",
    )
    run.add_argument("--timeout", type=float, default=300, help="Overall limit in seconds, covering selection/authentication/execution; default 300")
    run.add_argument("--allow-tool", action="append", default=[], metavar="NAME",
                     help="agy ACP only: authorize tools for this task, repeatable; '*' allows all native tools while keeping native denials and isolation")
    run.add_argument("--json", action="store_true", help="Compatibility switch; single-line JSON is output without it too")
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
            raise SeatMuxError("unknown_quota_group", "Antigravity quota group must be gemini or 3p")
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
        raise SeatMuxError("invalid_timeout", "timeout must be a finite positive number", 2)
    if not args.cwd.is_dir():
        raise SeatMuxError("invalid_cwd", "Working directory does not exist", 2)
    if args.prompt is not None:
        prompt = args.prompt
    elif args.prompt_file:
        try:
            prompt = args.prompt_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise SeatMuxError(
                "prompt_file_error", "Cannot read the UTF-8 task file; check the path, permissions, and encoding.", 2,
            ) from exc
    elif not sys.stdin.isatty():
        prompt = sys.stdin.read()
    else:
        raise SeatMuxError("prompt_required", "--prompt, --prompt-file, or stdin is required", 2)
    if not prompt.strip():
        raise SeatMuxError("prompt_required", "Task cannot be empty", 2)
    if args.allow_tool and spec.backend != "acp":
        raise SeatMuxError("unsupported_parameter", "--allow-tool applies only to agy ACP; other CLI permissions are never relaxed", 2)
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
    # Reap only owned sign-in/configuration process groups created with start_new_session.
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
    # dsh web is a foreground configuration service, not a TUI; a separate process group lets service descendants be reaped on exit.
    # Other official TUIs keep the caller's controlling terminal so interactive input is not suspended by SIGTTIN.
    grouped = isolated or spec.name == "deepseek"
    protected = _protected_paths(store)
    from seatmux.adapters.agy_isolation import validate_profile

    validate_profile(account, store.home, create=True, protected_paths=protected)
    validate_account(spec, account, state_home=store.home, protected_paths=protected)
    if spec.login_args is None:
        raise SeatMuxError("login_not_automated", f"Use the official sign-in entry point described at {spec.install_url}")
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
        print("Handing over to the official CLI sign-in/configuration; SeatMux never handles passwords or tokens.", file=sys.stderr)
        if spec.login_hint:
            print(spec.login_hint, file=sys.stderr)
        if spec.login_url:
            print(f"Official authentication instructions: {spec.login_url}", file=sys.stderr)
        if isolated:
            print(
                "The host browser/keyring is not forwarded; follow the URL/terminal steps printed by the official CLI. Failures never fall back to the host.",
                file=sys.stderr,
            )
        # Inherit stdio; official authentication runs only when the user explicitly runs accounts login.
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
                    f"Official CLI exit code {code}; check the output above, the installed version, and the official authentication instructions.",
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
                    f"Official sign-in check: {verification['status']}; "
                    "this does not mean real generation or identity ownership was accepted.", file=sys.stderr,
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


_WORDMARK = r"""█████ █████ █████ █████   ▐█▌  █   █ █   █ █   █
█     █     █   █   █     █▌   ██ ██ █   █  █ █
█████ ████  █████   █    ▐█    █ █ █ █   █   █
    █ █     █   █   █    █▌    █   █ █   █  █ █
█████ █████ █   █   █   ▐█     █   █ █████ █   █"""


def _show_wordmark():
    """Decorate interactive help only. Pipes and narrow terminals keep plain help."""
    import shutil

    if not sys.stdout.isatty() or shutil.get_terminal_size().columns < 50:
        return
    try:
        _WORDMARK.encode(sys.stdout.encoding or "ascii")
    except UnicodeEncodeError:
        return
    term = os.environ.get("TERM", "")
    if "NO_COLOR" not in os.environ and "256color" in term:
        print("\033[38;5;250m" + _WORDMARK + "\033[0m\n")
    else:
        print(_WORDMARK + "\n")


def main(argv=None):
    store = None
    try:
        from seatmux import service

        arguments = list(sys.argv[1:] if argv is None else argv)
        if arguments in (["--help"], ["-h"]):
            _show_wordmark()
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
                    "web_not_installed", "Frontend dependencies are not installed; run uv sync --extra web", 69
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
                    raise SeatMuxError("invalid_arguments", "--current and --profile are mutually exclusive", 2)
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
                        "confirmation_required", "Use --confirm to remove only the registration; official credentials are kept", 2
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
                    raise SeatMuxError("account_agent_mismatch", "Account does not belong to the selected agent")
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
                "error": {"code": "cancelled", "message": "Cancelled by user; owned tasks were reaped"},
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
