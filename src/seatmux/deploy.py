"""Deployment introspection and lifecycle helpers layered on the systemd user service.

The service module owns the generated unit; this module only reads it, reports the
active deployment scenario and implements the remaining lifecycle steps (health,
SSH tunnel hint, rollback, uninstall).  Account data under ``--home`` is never removed.
"""

from __future__ import annotations

import argparse
import getpass
import importlib.metadata
import json
import os
import re
import shlex
import shutil
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from seatmux import __version__, service
from seatmux.models import SeatMuxError

COMMANDS = {"tunnel", "health", "uninstall", "rollback"}
PROXY_NAMES = service._PROXY_NAMES
_VERSION_RE = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']', re.M)
_UNESCAPE = {"n": "\n", "r": "\r", "t": "\t"}


def install_method() -> str:
    """source: git checkout run via seatmux.sh; uv-tool: ``uv tool install``; wheel: any other venv."""
    if service._source_root() is not None:
        return "source"
    if "/uv/tools/" in Path(sys.prefix).as_posix() + "/":
        return "uv-tool"
    return "wheel"


def installed_version() -> str | None:
    """Version currently on disk; differs from the running ``__version__`` until restart."""
    root = service._source_root()
    if root is not None:
        try:
            text = (root / "src" / "seatmux" / "__init__.py").read_text(encoding="utf-8")
        except OSError:
            return None
        match = _VERSION_RE.search(text)
        return match.group(1) if match else None
    try:
        return importlib.metadata.version("seatmux")
    except importlib.metadata.PackageNotFoundError:
        return None


def redact(value: str) -> str:
    """Hide proxy credentials (``user:pass@``) while keeping scheme, host and port visible."""
    try:
        parts = urlsplit(value)
        if not parts.scheme or not parts.hostname:
            return '***'
        host = parts.hostname
        if ':' in host:
            host = '[' + host + ']'
        if parts.port:
            host = f'{host}:{parts.port}'
        auth = '***@' if parts.username or parts.password else ''
        # 代理 URL 的 path/query/fragment 也可能携带认证值，只展示连接端点。
        return urlunsplit((parts.scheme, auth + host, '', '', ''))
    except ValueError:
        return '***'


def proxy_environment(environ: dict[str, str] | None = None) -> dict[str, str]:
    environ = os.environ if environ is None else environ
    return {name: environ[name] if name.lower() == 'no_proxy' else redact(environ[name]) for name in PROXY_NAMES if environ.get(name)}


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = re.sub(r"\\(.)", lambda m: _UNESCAPE.get(m.group(1), m.group(1)), value[1:-1])
    return value.replace("%%", "%")


def unit_environment(unit: str = service.DEFAULT_UNIT) -> dict[str, str] | None:
    """Proxy variables baked into the owned unit (redacted); None when no owned unit exists."""
    path = service.unit_path(unit)
    if not path.exists() or not service._owns_unit(path):
        return None
    found: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Environment="):
            name, _, value = _unquote(line[len("Environment="):]).partition("=")
            if name in PROXY_NAMES:
                found[name] = value
    return proxy_environment(found)


def service_configs() -> list[dict[str, object]]:
    """All SeatMux-managed instances recorded under the config root."""
    rows = []
    for path in sorted(service.config_path().parent.glob("service*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("home"), str):
            rows.append(data)
    return rows


def tunnel_command(port: int, *, local_port: int | None = None, target: str | None = None) -> str:
    target = target or f"{getpass.getuser()}@{socket.gethostname()}"
    return f"ssh -N -L {local_port or port}:127.0.0.1:{port} {target}"


def _prefix() -> str:
    root = service._source_root()
    return shlex.quote(str(root / 'seatmux.sh')) if root is not None else "seatmux"


def commands(port: int, unit: str = service.DEFAULT_UNIT) -> dict[str, str]:
    cli = _prefix()
    flag = "" if unit == service.DEFAULT_UNIT else f" --unit {unit}"
    method = install_method()
    return {
        "status": f"{cli} status --json{flag}",
        "restart": f"{cli} restart --no-open{flag}",
        "logs": f"{cli} logs -f{flag}",
        "health": f"{cli} health --port {port}",
        "doctor": f"{cli} doctor --deploy{flag}",
        "upgrade": f"{cli} update && {cli} restart --no-open{flag}",
        "rollback": f"{cli} rollback && {cli} restart --no-open{flag}",
        "tunnel": tunnel_command(port),
        "linger": f"{cli} autostart enable --linger{flag}",
        "uninstall": f"{cli} uninstall --yes{flag}"
        + ("" if method != "uv-tool" else " && uv tool uninstall seatmux"),
    }


def runtime_info(home: str | Path, port: int) -> dict[str, object]:
    """Secret-free deployment summary for the running UI (``/api/system``)."""
    home = service._normal_home(home)
    match = next(
        (row for row in service_configs()
         if row.get("port") == port and service._normal_home(str(row["home"])) == home),
        None,
    )
    unit = str(match["unit"]) if match else service.DEFAULT_UNIT
    managed = bool(match) and bool(os.environ.get("INVOCATION_ID"))
    installed = installed_version()
    manager: dict[str, object]
    if match:
        try:
            row = service._status({"home": home, "port": port, "unit": unit})
            manager = {key: row[key] for key in ("owned", "active", "active_state", "enabled", "linger")}
            manager["available"] = True
        except SeatMuxError as exc:
            manager = {"available": False, "message": exc.message}
    else:
        manager = {"available": shutil.which("systemctl") is not None, "unit_configured": False}
    return {
        "mode": "systemd" if managed else "foreground",
        "unit": unit if match else None,
        "install_method": install_method(),
        "running_version": __version__,
        "installed_version": installed,
        "version_mismatch": installed is not None and installed != __version__,
        "listen": f"127.0.0.1:{port}",
        "exposure": "loopback",
        "data_home": home,
        "service_manager": manager,
        "proxy": proxy_environment(),
        "commands": commands(port, unit) if match else {
            "health": f"{_prefix()} health --port {port}",
            "foreground": f"{_prefix()} --home {shlex.quote(home)} ui --port {port} --no-open",
            "tunnel": tunnel_command(port),
        },
    }


def _fetch_health(port: int, timeout: float = 2.0) -> dict[str, object]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict) or data.get("status") != "ok" or data.get("app") != "seatmux":
        raise ValueError("响应不是SeatMux健康检查")
    return data


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def checks(config: dict[str, object]) -> list[dict[str, object]]:
    """Deployment self-check; each failing row carries a concrete fix command."""
    port, unit = int(config["port"]), str(config["unit"])
    cmd, cli = commands(port, unit), _prefix()
    rows: list[dict[str, object]] = []

    def add(name: str, status: str, detail: str, fix: str | None = None) -> None:
        rows.append({"check": name, "status": status, "detail": detail, "fix": fix})

    home = Path(str(config["home"]))
    if home.is_dir() and os.access(home, os.R_OK | os.W_OK):
        add("data_home", "ok", str(home))
    else:
        add("data_home", "warn", f"{home} 不存在或不可读写（首次启动会创建）", f"mkdir -p {home}")
    installed = installed_version()
    add("install", "ok" if installed else "warn",
        f"{install_method()} {installed or '版本未知'}",
        None if installed else "重新安装：./seatmux.sh install 或 uv tool install --force <来源>")
    state: dict[str, object] | None = None
    if shutil.which("systemctl") is None:
        add("service_manager", "warn", "未找到systemctl；只能使用前台模式",
            f"{cli} --home {home} ui --port {port} --no-open")
    else:
        try:
            state = service._status(config)
        except SeatMuxError as exc:
            add("service_manager", "warn", exc.message, f"{cli} --home {home} ui --port {port} --no-open")
    if state is not None:
        path = service.unit_path(unit)
        if not path.exists():
            add("unit", "warn", f"{unit} 尚未生成", f"{cli} start --no-open")
        elif not state["owned"]:
            add("unit", "fail", f"{path} 不是SeatMux生成的unit",
                f"{cli} start --adopt --home {home} --port {port} --no-open")
        else:
            add("unit", "ok", f"{unit} enabled={state['enabled']} active={state['active_state']}")
            if not state["enabled"]:
                add("autostart", "warn", "未启用登录自启", f"{cli} autostart enable")
        if state["linger"] is False:
            add("linger", "warn", "linger未启用：注销或无人登录时用户服务不运行（远程无头需要）", cmd["linger"])
        elif state["linger"] is True:
            add("linger", "ok", "已启用")
        baked = unit_environment(unit)
        current = proxy_environment()
        if baked is not None and baked != current:
            add("proxy", "warn",
                f"unit代理变量{sorted(baked) or '无'}与当前shell{sorted(current) or '无'}不一致",
                "在设置好代理的shell中执行 " + cmd["restart"] + "（重写unit并捕获代理）")
        elif baked is not None:
            add("proxy", "ok", f"unit代理变量：{sorted(baked) or '无'}")
    active = bool(state and state["active"])
    try:
        data = _fetch_health(port)
        running = str(data.get("version"))
        if installed and running != installed:
            add("health", "warn", f"运行版本{running}与已安装{installed}不一致", cmd["restart"])
        else:
            add("health", "ok", f"127.0.0.1:{port} pid={data.get('pid')} version={running}")
    except (OSError, ValueError) as exc:
        if active:
            add("health", "fail", f"服务active但健康检查失败：{exc}", cmd["logs"])
        elif _port_free(port):
            add("health", "warn", f"127.0.0.1:{port} 未运行", f"{cli} start --no-open")
        else:
            add("port", "fail", f"127.0.0.1:{port} 被非SeatMux进程占用",
                f"ss -ltnp 'sport = :{port}'；或 {cli} restart --port <空闲端口> --no-open")
    return rows


def _state_path() -> Path:
    return service.config_path().parent / "update-state.json"


def record_update(previous_rev: str | None, previous_version: str | None = None) -> None:
    """Remember what ``update`` replaced so ``rollback`` can return to it."""
    path = _state_path()
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    payload = {
        "method": install_method(),
        "previous_version": previous_version or installed_version(),
        "previous_rev": previous_rev,
        "recorded": int(time.time()),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


def _rollback(args) -> int:
    try:
        state = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise service.ServiceFailure("no_update_record", "没有可回滚的更新记录（只有经 seatmux update 的更新可回滚）", 2)
    root = service._source_root()
    if root is None:
        version = state.get("previous_version") or "<旧版本>"
        print("uv tool/wheel 安装需按原来源重装旧版本，例如：", file=sys.stderr)
        print(f"  uv tool install --force 'git+https://github.com/zhouguuyuan/SeatMux@v{version}'", file=sys.stderr)
        print("  或 uv tool install --force /path/to/seatmux-<旧版本>.whl；随后 seatmux restart --no-open", file=sys.stderr)
        return 2
    rev = state.get("previous_rev")
    if not isinstance(rev, str) or not re.fullmatch(r"[0-9a-f]{7,64}", rev):
        raise service.ServiceFailure("no_update_record", "更新记录缺少源码revision", 2)
    git, uv = shutil.which("git"), shutil.which("uv")
    if not git or not uv:
        raise service.ServiceFailure("update_tools_missing", "源码回滚需要git和uv", 69)
    dirty = service._run([git, "-C", str(root), "status", "--porcelain"])
    if dirty.returncode or dirty.stdout.strip():
        raise service.ServiceFailure("source_dirty", "源码工作树有未提交修改；拒绝回滚", 2)
    for argv in (
        [git, "-C", str(root), "reset", "--keep", rev],
        [uv, "sync", "--project", str(root), "--frozen", "--extra", "web", "--no-dev",
         "--inexact", "--no-python-downloads"],
    ):
        result = service._run(argv)
        service._print_result(result)
        if result.returncode:
            return result.returncode
    print(f"已回滚源码到 {rev[:12]}（{state.get('previous_version')}）；账号数据未改动。")
    print("请显式重启生效：seatmux restart --no-open；再次 seatmux update 可前进到最新版本。")
    return 0


def _uninstall(args) -> int:
    config = service._service_config(args)
    unit = str(config["unit"])
    path = service.unit_path(unit)
    cfg = service.config_path(unit)
    if path.exists() and not service._owns_unit(path):
        raise service.ServiceFailure("unit_not_owned", f"拒绝删除非SeatMux unit：{path}", 2)
    plan = [f"停止并禁用 {unit}" if path.exists() else f"{unit} 不存在，跳过 systemd 步骤",
            f"删除 {path}" if path.exists() else None,
            f"删除 {cfg}" if cfg.exists() else None]
    print("卸载计划：\n  " + "\n  ".join(step for step in plan if step))
    print(f"保留：账号数据 {config['home']}（含 profiles/ 官方登录态）与 *.seatmux-backup 文件")
    if not getattr(args, "yes", False):
        print("未执行；确认后加 --yes", file=sys.stderr)
        return 2
    if path.exists() and not shutil.which("systemctl"):
        raise service.ServiceFailure('manager_unavailable', '无法确认服务已停止；保留 unit 和配置。恢复 systemd 用户管理器后重试。', 2)
    if path.exists():
        for action in ("stop", "disable"):
            result = service._systemctl(action, unit)
            if result.returncode:
                service._print_result(result)
                return result.returncode
    if path.exists():
        path.unlink()
        if shutil.which("systemctl"):
            service._reload()
    cfg.unlink(missing_ok=True)
    method = install_method()
    print("服务已卸载。程序本身：" + {
        "source": f"删除源码目录 {service._source_root()} 即可",
        "uv-tool": "uv tool uninstall seatmux",
        "wheel": "在原虚拟环境执行 pip uninstall seatmux",
    }[method])
    return 0


def _health(args) -> int:
    port = getattr(args, "port", None)
    if port is None:
        port = int(service._service_config(args)["port"])
    try:
        data = _fetch_health(port, timeout=args.timeout)
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "unhealthy", "port": port, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(dict(data, port=port), ensure_ascii=False))
    return 0


def _tunnel(args) -> int:
    port = int(service._service_config(args)["port"])
    command = tunnel_command(port, local_port=args.local_port, target=args.target)
    if args.json:
        print(json.dumps({"command": command, "url": f"http://127.0.0.1:{args.local_port or port}/"}))
    else:
        print("在你的本地电脑上执行（服务仍只监听服务器 loopback）：")
        print(f"  {command}")
        print(f"然后在本地浏览器打开 http://127.0.0.1:{args.local_port or port}/")
    return 0


def configure_parser(subparsers) -> None:
    def common(parser):
        parser.add_argument("--home", type=Path, default=argparse.SUPPRESS)
        parser.add_argument("--unit", default=argparse.SUPPRESS, help="多实例时指定unit名")

    tunnel = subparsers.add_parser("tunnel", help="打印远程无头访问的 ssh -L 隧道命令")
    common(tunnel)
    tunnel.add_argument("--local-port", type=int)
    tunnel.add_argument("--target", help="ssh目标，默认 当前用户@主机名")
    tunnel.add_argument("--json", action="store_true")
    health = subparsers.add_parser("health", help="探测本机服务健康；健康退出码0，否则1")
    common(health)
    health.add_argument("--port", type=int)
    health.add_argument("--timeout", type=float, default=2.0)
    uninstall = subparsers.add_parser("uninstall", help="停止并删除自有 unit 与服务配置；保留账号数据")
    common(uninstall)
    uninstall.add_argument("--yes", action="store_true")
    subparsers.add_parser("rollback", help="把源码安装回滚到上一次 update 之前的 revision")


def handle(args) -> int:
    try:
        return {"tunnel": _tunnel, "health": _health, "uninstall": _uninstall,
                "rollback": _rollback}[args.command](args)
    except SeatMuxError as exc:
        print(f"SeatMux：{exc.message}", file=sys.stderr)
        return exc.exit_code
