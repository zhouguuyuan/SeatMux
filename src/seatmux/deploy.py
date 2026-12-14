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
        # Proxy URL paths, queries, and fragments may contain credentials; show only the connection endpoint.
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
        raise ValueError("Response is not a SeatMux health check")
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
        add("data_home", "warn", f"{home} is missing or not readable and writable (created on first start)", f"mkdir -p {home}")
    installed = installed_version()
    add("install", "ok" if installed else "warn",
        f"{install_method()} {installed or 'version unknown'}",
        None if installed else "Reinstall: ./seatmux.sh install or uv tool install --force <source>")
    state: dict[str, object] | None = None
    if shutil.which("systemctl") is None:
        add("service_manager", "warn", "systemctl not found; only foreground mode is available",
            f"{cli} --home {home} ui --port {port} --no-open")
    else:
        try:
            state = service._status(config)
        except SeatMuxError as exc:
            add("service_manager", "warn", exc.message, f"{cli} --home {home} ui --port {port} --no-open")
    if state is not None:
        path = service.unit_path(unit)
        if not path.exists():
            add("unit", "warn", f"{unit} has not been generated", f"{cli} start --no-open")
        elif not state["owned"]:
            add("unit", "fail", f"{path} is not a SeatMux-generated unit",
                f"{cli} start --adopt --home {home} --port {port} --no-open")
        else:
            add("unit", "ok", f"{unit} enabled={state['enabled']} active={state['active_state']}")
            if not state["enabled"]:
                add("autostart", "warn", "Autostart at sign-in is disabled", f"{cli} autostart enable")
        if state["linger"] is False:
            add("linger", "warn", "Linger is disabled: user services stop after sign-out or without a login session (required for remote headless use)", cmd["linger"])
        elif state["linger"] is True:
            add("linger", "ok", "Enabled")
        baked = unit_environment(unit)
        current = proxy_environment()
        if baked is not None and baked != current:
            add("proxy", "warn",
                f"Unit proxy variables: {sorted(baked) or 'none'} differ from the current shell: {sorted(current) or 'none'} (mismatch)",
                "In a shell with the intended proxy settings, run " + cmd["restart"] + " (rewrites the unit and captures proxy settings)")
        elif baked is not None:
            add("proxy", "ok", f"Unit proxy variables: {sorted(baked) or 'none'}")
    active = bool(state and state["active"])
    try:
        data = _fetch_health(port)
        running = str(data.get("version"))
        if installed and running != installed:
            add("health", "warn", f"Running version {running} differs from installed version {installed}", cmd["restart"])
        else:
            add("health", "ok", f"127.0.0.1:{port} pid={data.get('pid')} version={running}")
    except (OSError, ValueError) as exc:
        if active:
            add("health", "fail", f"Service is active but its health check failed: {exc}", cmd["logs"])
        elif _port_free(port):
            add("health", "warn", f"127.0.0.1:{port} is not running", f"{cli} start --no-open")
        else:
            add("port", "fail", f"127.0.0.1:{port} is occupied by a process other than SeatMux",
                f"ss -ltnp 'sport = :{port}'; or {cli} restart --port <free-port> --no-open")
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
        raise service.ServiceFailure("no_update_record", "No rollback record exists; only updates performed through seatmux update can be rolled back", 2)
    root = service._source_root()
    if root is None:
        version = state.get("previous_version") or "<previous-version>"
        print("For uv tool or wheel installations, reinstall the previous version from the original source, for example: ", file=sys.stderr)
        print(f"  uv tool install --force 'git+https://github.com/zhouguuyuan/SeatMux@v{version}'", file=sys.stderr)
        print("  Or uv tool install --force /path/to/seatmux-<previous-version>.whl; then seatmux restart --no-open", file=sys.stderr)
        return 2
    rev = state.get("previous_rev")
    if not isinstance(rev, str) or not re.fullmatch(r"[0-9a-f]{7,64}", rev):
        raise service.ServiceFailure("no_update_record", "Update record is missing the source revision", 2)
    git, uv = shutil.which("git"), shutil.which("uv")
    if not git or not uv:
        raise service.ServiceFailure("update_tools_missing", "Source rollback requires git and uv", 69)
    dirty = service._run([git, "-C", str(root), "status", "--porcelain"])
    if dirty.returncode or dirty.stdout.strip():
        raise service.ServiceFailure("source_dirty", "Source worktree has uncommitted changes; rollback refused", 2)
    for argv in (
        [git, "-C", str(root), "reset", "--keep", rev],
        [uv, "sync", "--project", str(root), "--frozen", "--extra", "web", "--no-dev",
         "--inexact", "--no-python-downloads"],
    ):
        result = service._run(argv)
        service._print_result(result)
        if result.returncode:
            return result.returncode
    print(f"Source rolled back to {rev[:12]} ({state.get('previous_version')}); account data is unchanged.")
    print("Restart explicitly to apply: seatmux restart --no-open. Run seatmux update again to move to the latest version.")
    return 0


def _uninstall(args) -> int:
    config = service._service_config(args)
    unit = str(config["unit"])
    path = service.unit_path(unit)
    cfg = service.config_path(unit)
    if path.exists() and not service._owns_unit(path):
        raise service.ServiceFailure("unit_not_owned", f"Refusing to delete a unit not owned by SeatMux: {path}", 2)
    plan = [f"Stop and disable {unit}" if path.exists() else f"{unit} is missing; skip systemd steps",
            f"Delete {path}" if path.exists() else None,
            f"Delete {cfg}" if cfg.exists() else None]
    print("Uninstall plan: \n  " + "\n  ".join(step for step in plan if step))
    print(f"Preserve account data: {config['home']} (including official sign-in state under profiles/) and *.seatmux-backup files")
    if not getattr(args, "yes", False):
        print("Not executed; add --yes after reviewing the plan", file=sys.stderr)
        return 2
    if path.exists() and not shutil.which("systemctl"):
        raise service.ServiceFailure('manager_unavailable', 'Cannot confirm that the service has stopped; unit and configuration preserved. Restore the systemd user manager and retry.', 2)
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
    print("Service uninstalled. To remove the program: " + {
        "source": f"Delete the source directory {service._source_root()} to remove the source installation",
        "uv-tool": "uv tool uninstall seatmux",
        "wheel": "Run pip uninstall seatmux in the original virtual environment",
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
        print("Run on your local computer (the service still listens only on the server loopback address): ")
        print(f"  {command}")
        print(f"Then open in your local browser: http://127.0.0.1:{args.local_port or port}/")
    return 0


def configure_parser(subparsers) -> None:
    def common(parser):
        parser.add_argument("--home", type=Path, default=argparse.SUPPRESS)
        parser.add_argument("--unit", default=argparse.SUPPRESS, help="Select the unit name for a multi-instance installation")

    tunnel = subparsers.add_parser("tunnel", help="Print an ssh -L tunnel command for remote headless access")
    common(tunnel)
    tunnel.add_argument("--local-port", type=int)
    tunnel.add_argument("--target", help="SSH destination; defaults to current-user@hostname")
    tunnel.add_argument("--json", action="store_true")
    health = subparsers.add_parser("health", help="Probe local service health; exit 0 when healthy, otherwise 1")
    common(health)
    health.add_argument("--port", type=int)
    health.add_argument("--timeout", type=float, default=2.0)
    uninstall = subparsers.add_parser("uninstall", help="Stop and remove the owned unit and service configuration; preserve account data")
    common(uninstall)
    uninstall.add_argument("--yes", action="store_true")
    subparsers.add_parser("rollback", help="Roll back a source installation to the revision before its last update")


def handle(args) -> int:
    try:
        return {"tunnel": _tunnel, "health": _health, "uninstall": _uninstall,
                "rollback": _rollback}[args.command](args)
    except SeatMuxError as exc:
        print(f"SeatMux: {exc.message}", file=sys.stderr)
        return exc.exit_code
