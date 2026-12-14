"""Thin systemd --user lifecycle manager for the local SeatMux UI.

This module deliberately owns only a generated user unit and a small, secret-free
configuration file.  Account state remains in the normal SeatMux data home.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from seatmux import __version__
from seatmux.models import SeatMuxError
from seatmux.store import default_home

COMMANDS = {"start", "stop", "restart", "status", "logs", "open", "autostart", "update"}
DEFAULT_UNIT = "seatmux-local.service"
UNIT_MARKER = "# SeatMux-managed-unit: do not edit"
CONFIG_VERSION = 1
_PORT_MIN = 1
_PORT_MAX = 65535
_UNIT_RE = re.compile(r"[A-Za-z0-9_.@-]+\.service\Z")
_PROXY_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy")


class ServiceFailure(SeatMuxError):
    """An expected service-manager failure with a useful CLI exit code."""


def _config_root() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))).expanduser()


def config_path(unit: str = DEFAULT_UNIT) -> Path:
    """One secret-free config per unit, so several instances never share state."""
    name = "service.json" if unit == DEFAULT_UNIT else f"service-{_validate_unit(unit)[:-8]}.json"
    return _config_root() / "seatmux" / name


def unit_path(unit: str = DEFAULT_UNIT) -> Path:
    return _config_root() / "systemd" / "user" / unit


def _validate_unit(unit: str) -> str:
    if not isinstance(unit, str) or not _UNIT_RE.fullmatch(unit):
        raise ServiceFailure("invalid_unit", "unit must be a safe .service file name", 2)
    return unit


def _validate_port(port: int) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not _PORT_MIN <= port <= _PORT_MAX:
        raise ServiceFailure("invalid_port", "systemd service port must be 1–65535", 2)
    return port


def _normal_home(value: str | Path) -> str:
    return str(Path(value).expanduser().resolve())


def _read_config(unit: str = DEFAULT_UNIT) -> dict[str, object]:
    path = config_path(unit)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ServiceFailure("invalid_service_config", f"Cannot read service configuration: {exc}") from exc
    if not isinstance(data, dict):
        raise ServiceFailure("invalid_service_config", "Service configuration must be a JSON object")
    unit = _validate_unit(str(data.get("unit", unit)))
    home = data.get("home")
    port = data.get("port", 8765)
    if home is not None and not isinstance(home, str):
        raise ServiceFailure("invalid_service_config", "service.json home must be a path")
    _validate_port(port)
    return {"version": CONFIG_VERSION, "unit": unit, "home": home, "port": port}


def _write_config(data: dict[str, object]) -> None:
    path = config_path(_validate_unit(data.get("unit", DEFAULT_UNIT)))
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(path.parent, 0o700)
    payload = {
        "version": CONFIG_VERSION,
        "home": _normal_home(data["home"]),
        "port": _validate_port(data["port"]),
        "unit": _validate_unit(data.get("unit", DEFAULT_UNIT)),
    }
    fd, temporary = tempfile.mkstemp(prefix=".service.", suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _service_config(args) -> dict[str, object]:
    requested = _validate_unit(getattr(args, "unit", None) or DEFAULT_UNIT)
    existing = _read_config(requested)
    home_arg = getattr(args, "home", None)
    port_arg = getattr(args, "port", None)
    home = _normal_home(home_arg) if home_arg is not None else existing.get("home")
    if home is None:
        home = _normal_home(default_home())
    port = port_arg if port_arg is not None else existing.get("port", 8765)
    unit = _validate_unit(str(existing.get("unit", requested)))
    return {"home": home, "port": _validate_port(port), "unit": unit}


def _systemd_quote(value: str) -> str:
    """Quote one systemd value, including literal percent specifiers."""
    value = str(value).replace("%", "%%")
    escaped = []
    for char in value:
        if char == "\\":
            escaped.append("\\\\")
        elif char == '"':
            escaped.append('\\"')
        elif char == "\n":
            escaped.append("\\n")
        elif char == "\r":
            escaped.append("\\r")
        elif char == "\t":
            escaped.append("\\t")
        else:
            escaped.append(char)
    return '"' + "".join(escaped) + '"'


def _exec_start(config: dict[str, object]) -> str:
    argv = [
        sys.executable,
        "-m",
        "seatmux",
        "--home",
        str(config["home"]),
        "ui",
        "--port",
        str(config["port"]),
        "--no-open",
    ]
    return " ".join(_systemd_quote(arg.replace("$", "$$")) for arg in argv)


def _unit_environment() -> dict[str, str]:
    env = {}
    if os.environ.get("PATH"):
        env["PATH"] = os.environ["PATH"]
    for name in _PROXY_NAMES:
        if os.environ.get(name):
            env[name] = os.environ[name]
    return env


def render_unit(config: dict[str, object]) -> str:
    lines = [
        UNIT_MARKER,
        f"# SeatMux version: {__version__}",
        "[Unit]",
        "Description=SeatMux local account console",
        "StartLimitIntervalSec=60",
        "StartLimitBurst=3",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={_exec_start(config)}",
    ]
    for name, value in _unit_environment().items():
        lines.append(f"Environment={_systemd_quote(name + '=' + value)}")
    lines.extend(
        [
            "UMask=0077",
            "KillMode=control-group",
            "Restart=on-failure",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
    )
    return "\n".join(lines)


def _owns_unit(path: Path) -> bool:
    try:
        return UNIT_MARKER in path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False


def _backup_unit(path: Path) -> Path:
    candidate = path.with_name(path.name + ".seatmux-backup")
    index = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.seatmux-backup.{index}")
        index += 1
    shutil.copy2(path, candidate)
    os.chmod(candidate, 0o600)
    return candidate


def _write_unit(config: dict[str, object], *, adopt: bool = False) -> tuple[Path, Path | None]:
    path = unit_path(str(config["unit"]))
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(path.parent, 0o700)
    backup = None
    if path.exists() and not _owns_unit(path):
        if not adopt:
            raise ServiceFailure(
                "unit_not_owned",
                f"Refusing to overwrite existing non-SeatMux unit {path}; to take it over, pass --adopt, --home, and --port together",
                2,
            )
        backup = _backup_unit(path)
    temporary = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    temporary.write_text(render_unit(config), encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    os.chmod(path, 0o600)
    return path, backup


def _which(name: str) -> str | None:
    return shutil.which(name)


def _run(argv: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ServiceFailure("systemd_unavailable", "systemd user manager not found; use seatmux ui", 69) from exc
    except OSError as exc:
        raise ServiceFailure("service_command_failed", f"Service command failed: {exc}") from exc


def _systemd_required() -> str:
    binary = _which("systemctl")
    if not binary:
        raise ServiceFailure("systemd_unavailable", "systemd user manager not found; use seatmux ui", 69)
    return binary


def _systemctl(*arguments: str) -> subprocess.CompletedProcess[str]:
    result = _run([_systemd_required(), "--user", *arguments])
    if result.returncode and any(
        phrase in result.stderr.lower()
        for phrase in ("failed to connect to bus", "no medium found", "no such file or directory")
    ):
        raise ServiceFailure("systemd_unavailable", "systemd user manager unavailable; use seatmux ui", 69)
    return result


def _print_result(result: subprocess.CompletedProcess[str]) -> None:
    if result.stdout:
        print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
    if result.stderr:
        print(result.stderr, end="" if result.stderr.endswith("\n") else "\n", file=sys.stderr)


def _require_success(result: subprocess.CompletedProcess[str], action: str) -> None:
    if result.returncode:
        _print_result(result)
        raise ServiceFailure(
            "service_command_failed",
            f"systemd {action} failed (exit code {result.returncode})",
            result.returncode,
        )


def _reload() -> None:
    _require_success(_systemctl("daemon-reload"), "daemon-reload")


def _unit_owned_or_fail(config: dict[str, object]) -> Path:
    path = unit_path(str(config["unit"]))
    if not path.exists():
        raise ServiceFailure("unit_not_found", f"SeatMux unit does not exist: {path}; run seatmux start first")
    if not _owns_unit(path):
        raise ServiceFailure("unit_not_owned", f"Refusing to operate on non-SeatMux unit: {path}", 2)
    return path


def _show(config: dict[str, object]) -> dict[str, str]:
    result = _systemctl(
        "show",
        str(config["unit"]),
        "--property=ActiveState,SubState,MainPID,UnitFileState",
    )
    if result.returncode and not result.stdout.strip():
        # systemctl show returns nonzero for a unit that has not been generated yet.
        if "not found" in result.stderr.lower() or "could not be found" in result.stderr.lower():
            return {
                "ActiveState": "inactive",
                "SubState": "dead",
                "MainPID": "0",
                "UnitFileState": "disabled",
            }
        _require_success(result, "show")
    values = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return values


def _main_pid(values: dict[str, str]) -> int:
    try:
        return int(values.get("MainPID", "0"))
    except ValueError:
        return 0


def _health(port: int, pid: int, timeout: float = 0.8) -> dict[str, object]:
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise ServiceFailure("service_not_ready", f"Service failed the health check: {exc}") from exc
    if not isinstance(data, dict) or data.get("status") != "ok" or data.get("app") != "seatmux":
        raise ServiceFailure("service_not_ready", "Health check returned an invalid SeatMux response")
    try:
        health_pid = int(data["pid"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ServiceFailure("service_not_ready", "Health check lacks a valid pid") from exc
    if not pid or health_pid != pid:
        raise ServiceFailure(
            "service_not_ready", f"Health check pid {health_pid} does not match systemd MainPID {pid}"
        )
    return data


def _wait_ready(config: dict[str, object], timeout: float = 12.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout
    last: Exception | None = None
    while time.monotonic() < deadline:
        values = _show(config)
        if values.get("ActiveState") == "active":
            try:
                return _health(int(config["port"]), _main_pid(values))
            except ServiceFailure as exc:
                last = exc
        else:
            last = ServiceFailure(
                "service_not_ready",
                f"Service state is {values.get('ActiveState', 'unknown')}/{values.get('SubState', 'unknown')}",
            )
        time.sleep(0.15)
    raise ServiceFailure("service_not_ready", f"Service not ready after start: {last or 'timed out'}")


def _open(config: dict[str, object]) -> bool:
    url = f"http://127.0.0.1:{config['port']}/"
    return bool(webbrowser.open(url))


def _status(config: dict[str, object]) -> dict[str, object]:
    values = _show(config)
    home = Path(str(config["home"]))
    state_ok = home.is_dir() and os.access(home, os.R_OK | os.W_OK)
    row: dict[str, object] = {
        "unit": config["unit"],
        "owned": _owns_unit(unit_path(str(config["unit"]))),
        "active": values.get("ActiveState") == "active",
        "active_state": values.get("ActiveState", "unknown"),
        "sub_state": values.get("SubState", "unknown"),
        "enabled": values.get("UnitFileState") in {"enabled", "enabled-runtime"},
        "main_pid": _main_pid(values),
        "linger": None,
        "url": f"http://127.0.0.1:{config['port']}/",
        "state_home": str(home),
        "state_home_ok": state_ok,
    }
    if not state_ok:
        row["state_home_error"] = "State directory does not exist or is not readable and writable"
    from seatmux import deploy

    row["install_method"] = deploy.install_method()
    row["installed_version"] = deploy.installed_version()
    row["unit_proxy"] = deploy.unit_environment(str(config["unit"]))
    if row["active"]:
        try:
            row["running_version"] = _health(int(config["port"]), row["main_pid"])["version"]
        except ServiceFailure:
            row["running_version"] = None
    loginctl = _which("loginctl")
    if loginctl:
        result = _run(
            [
                loginctl,
                "show-user",
                os.environ.get("USER", str(os.getuid())),
                "-p",
                "Linger",
                "--value",
            ]
        )
        if result.returncode == 0:
            row["linger"] = result.stdout.strip().lower() == "yes"
    return row


def _ensure_adopt_arguments(args) -> None:
    if getattr(args, "adopt", False) and (
        getattr(args, "home", None) is None or getattr(args, "port", None) is None
    ):
        raise ServiceFailure(
            "adopt_requires_explicit_config", "--adopt requires explicit --home and --port", 2
        )


def _start(args, *, restart: bool = False) -> int:
    _ensure_adopt_arguments(args)
    config = _service_config(args)
    from seatmux.deploy import service_configs
    for other in service_configs():
        if other.get('unit') != config['unit'] and (
            _normal_home(str(other['home'])) == config['home'] or other.get('port') == config['port']
        ):
            raise ServiceFailure('instance_conflict', 'Another instance already registered the same port or state directory; use a different --home and --port', 2)
    _systemd_required()
    path = unit_path(str(config["unit"]))
    was_active = False
    if path.exists() and _owns_unit(path):
        was_active = _show(config).get("ActiveState") == "active"
    existing = _read_config(str(config["unit"]))
    if was_active and not restart:
        old_home = existing.get("home")
        old_port = existing.get("port")
        if old_home is not None and (
            _normal_home(old_home) != config["home"] or old_port != config["port"]
        ):
            raise ServiceFailure(
                "active_config_change", "Service is running; use seatmux restart to change parameters", 2
            )
        try:
            _wait_ready(config)
        except ServiceFailure as exc:
            print(exc.message, file=sys.stderr)
            return exc.exit_code
        print(f"SeatMux service is already running: {path}")
        if not getattr(args, "no_open", False):
            url = f"http://127.0.0.1:{config['port']}/"
            if _open(config):
                print(f"Requested to open: {url}")
            else:
                print(f"Could not open a browser automatically; visit: {url}", file=sys.stderr)
        return 0
    path, backup = _write_unit(config, adopt=getattr(args, "adopt", False))
    _write_config(config)
    _reload()
    action = "restart" if restart else "start"
    result = _systemctl(action, str(config["unit"]))
    if result.returncode:
        _print_result(result)
        return result.returncode
    try:
        _wait_ready(config)
    except ServiceFailure as exc:
        print(exc.message, file=sys.stderr)
        return exc.exit_code
    if backup:
        print(f"Backed up and took over the original unit: {backup}")
    print(f"SeatMux service {('restarted' if restart else 'started')}: {path}")
    if not getattr(args, "no_open", False):
        url = f"http://127.0.0.1:{config['port']}/"
        if _open(config):
            print(f"Requested to open: {url}")
        else:
            print(f"Could not open a browser automatically; visit: {url}", file=sys.stderr)
    return 0


def _stop(args) -> int:
    config = _service_config(args)
    _unit_owned_or_fail(config)
    result = _systemctl("stop", str(config["unit"]))
    _print_result(result)
    return result.returncode


def _logs(args) -> int:
    config = _service_config(args)
    _unit_owned_or_fail(config)
    _systemd_required()
    journalctl = _which("journalctl")
    if not journalctl:
        raise ServiceFailure("systemd_unavailable", "journalctl not found; use seatmux ui", 69)
    command = [journalctl, "--user", "-u", str(config["unit"]), "--no-pager", "-n", "100"]
    if getattr(args, "follow", False):
        command.append("-f")
    try:
        return subprocess.call(command)
    except KeyboardInterrupt:
        return 130
    except FileNotFoundError as exc:
        raise ServiceFailure("systemd_unavailable", "journalctl not found; use seatmux ui", 69) from exc
    except OSError as exc:
        raise ServiceFailure("service_command_failed", f"Log command failed: {exc}") from exc


def _open_running(args) -> int:
    config = _service_config(args)
    _unit_owned_or_fail(config)
    try:
        _wait_ready(config, timeout=1.5)
    except ServiceFailure as exc:
        print(f"Service is not running or is not a SeatMux instance: {exc.message}; run seatmux start first", file=sys.stderr)
        return exc.exit_code
    url = f"http://127.0.0.1:{config['port']}/"
    if _open(config):
        print(f"Requested to open: {url}")
    else:
        print(f"Could not open a browser automatically; visit: {url}", file=sys.stderr)
    return 0


def _autostart(args) -> int:
    config = _service_config(args)
    action = getattr(args, "autostart_action", None)
    if action == "status":
        row = _status(config)
        print(json.dumps(row, ensure_ascii=False, allow_nan=False))
        return 0 if row["enabled"] else 3
    unit = _unit_owned_or_fail(config)
    if action == "enable":
        result = _systemctl("enable", str(config["unit"]))
        if result.returncode:
            _print_result(result)
            return result.returncode
        loginctl = _which("loginctl")
        linger: bool | None = None
        if loginctl:
            linger_result = _run(
                [
                    loginctl,
                    "show-user",
                    os.environ.get("USER", str(os.getuid())),
                    "-p",
                    "Linger",
                    "--value",
                ]
            )
            if linger_result.returncode == 0:
                linger = linger_result.stdout.strip().lower() == "yes"
        if getattr(args, "linger", False):
            if not loginctl:
                print("loginctl not found; cannot set linger", file=sys.stderr)
                return 69
            if linger is not True:
                result = _run(
                    [loginctl, "enable-linger", os.environ.get("USER", str(os.getuid()))]
                )
                if result.returncode:
                    _print_result(result)
                    return result.returncode
                linger = True
        print(f"Enabled start on user login: {unit.name}")
        if linger is True:
            print("User linger enabled: the user service manager can run without a login session; startup after a full machine reboot is not guaranteed.")
        elif linger is False:
            print("User linger not enabled: the service starts when the user logs in; startup after a full machine reboot is not guaranteed.")
        else:
            print("Cannot query user linger state; start on login is enabled, but startup after a full machine reboot is not guaranteed.")
        return 0
    if action == "disable":
        result = _systemctl("disable", str(config["unit"]))
        _print_result(result)
        return result.returncode
    raise ServiceFailure("invalid_arguments", "autostart requires enable, disable, or status", 2)


def _source_root() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        if (parent / ".git").exists() and (parent / "pyproject.toml").exists():
            return parent
    return None


def _update(args) -> int:
    root = _source_root()
    if root is not None:
        git = _which("git")
        uv = _which("uv")
        if not git or not uv:
            raise ServiceFailure("update_tools_missing", "Source update requires git and uv", 69)
        dirty = _run([git, "-C", str(root), "status", "--porcelain"])
        if dirty.returncode:
            _print_result(dirty)
            return dirty.returncode
        if dirty.stdout.strip():
            raise ServiceFailure("source_dirty", "The source working tree has uncommitted changes; commit or clean them before updating", 2)
        head = _run([git, "-C", str(root), "rev-parse", "HEAD"])
        from seatmux import deploy

        before = deploy.installed_version()
        if head.returncode:
            _print_result(head)
            return head.returncode
        pulled = _run([git, "-C", str(root), "pull", "--ff-only"])
        _print_result(pulled)
        if pulled.returncode:
            return pulled.returncode
        after = _run([git, '-C', str(root), 'rev-parse', 'HEAD'])
        if after.returncode:
            return after.returncode
        if after.stdout.strip() != head.stdout.strip():
            deploy.record_update(head.stdout.strip(), before)
        synced = _run(
            [
                uv,
                "sync",
                "--project",
                str(root),
                "--frozen",
                "--extra",
                "web",
                "--no-dev",
                "--inexact",
                "--no-python-downloads",
            ]
        )
        _print_result(synced)
        if synced.returncode:
            return synced.returncode
    else:
        uv = _which("uv")
        if not uv:
            raise ServiceFailure("update_tools_missing", "uv unavailable; cannot update the uv tool installation", 69)
        from seatmux import deploy

        before = deploy.installed_version()
        result = _run([uv, "tool", "upgrade", "seatmux"])
        _print_result(result)
        if result.returncode:
            return result.returncode
        if deploy.installed_version() != before:
            deploy.record_update(None, before)
    print(f"Version: {before} → {deploy.installed_version()}; rollback: seatmux rollback")
    print("Update complete; the service is not restarted automatically. Run seatmux restart explicitly.")
    return 0


def _status_command(args) -> int:
    config = _service_config(args)
    row = _status(config)
    if getattr(args, "json", False):
        print(json.dumps(row, ensure_ascii=False, allow_nan=False))
    else:
        print(f"unit: {row['unit']} ({'SeatMux' if row['owned'] else 'non-SeatMux'})")
        print(f"active: {row['active_state']}/{row['sub_state']}")
        print(f"enabled: {'yes' if row['enabled'] else 'no'}")
        print(f"linger: {row['linger'] if row['linger'] is not None else 'unknown'}")
        print(f"url: {row['url']}")
        print(f"state_home: {row['state_home']} ({'ok' if row['state_home_ok'] else 'fault'})")
        print(f"version: installed={row['installed_version']} running={row.get('running_version', '-')}"
              f" ({row['install_method']})")
        print(f"unit_proxy: {', '.join(row['unit_proxy'] or {}) or 'none'}")
        if row["main_pid"]:
            print(f"main_pid: {row['main_pid']}")
    return 0 if row["active"] else 3


def configure_parser(subparsers) -> None:
    """Register service subcommands on the main parser's subparsers object."""
    start_help = "Start the local SeatMux service (the default when no subcommand is given)"
    for name, help_text in (
        ("start", start_help),
        ("stop", "Stop the local SeatMux service"),
        ("restart", "Restart the local SeatMux service"),
        ("status", "Show local SeatMux service status"),
        ("logs", "Show local SeatMux service logs"),
        ("open", "Open the running local SeatMux console"),
        ("update", "Update the source checkout or uv tool installation"),
    ):
        parser = subparsers.add_parser(name, help=help_text)
        parser.add_argument("--home", type=Path, default=argparse.SUPPRESS)
        parser.add_argument("--unit", default=argparse.SUPPRESS, help="Multiple instances: owned unit name, default seatmux-local.service")
        if name in {"start", "restart"}:
            parser.add_argument("--port", type=int, default=None)
            parser.add_argument("--no-open", action="store_true")
            parser.add_argument("--adopt", action="store_true")
        if name == "status":
            parser.add_argument("--json", action="store_true")
        if name == "logs":
            parser.add_argument("-f", "--follow", action="store_true")
    autostart = subparsers.add_parser("autostart", help="Manage systemd start on user login")
    autostart.add_argument("autostart_action", choices=("enable", "disable", "status"))
    autostart.add_argument("--home", type=Path, default=argparse.SUPPRESS)
    autostart.add_argument("--unit", default=argparse.SUPPRESS)
    autostart.add_argument("--linger", action="store_true", help="With enable, request loginctl enable-linger")


def handle(args) -> int:
    """Dispatch a parsed service namespace and return its process exit code."""
    try:
        command = getattr(args, "command", None) or "start"
        if command == "start":
            return _start(args)
        if command == "stop":
            return _stop(args)
        if command == "restart":
            return _start(args, restart=True)
        if command == "status":
            return _status_command(args)
        if command == "logs":
            return _logs(args)
        if command == "open":
            return _open_running(args)
        if command == "autostart":
            return _autostart(args)
        if command == "update":
            return _update(args)
        raise ServiceFailure("invalid_arguments", f"Unknown service command: {command}", 2)
    except SeatMuxError as exc:
        if getattr(args, "command", None) == "status" and getattr(args, "json", False):
            print(
                json.dumps(
                    {"active": False, "error": {"code": exc.code, "message": exc.message}},
                    ensure_ascii=False,
                )
            )
        else:
            print(f"SeatMux service: {exc.message}", file=sys.stderr)
        return exc.exit_code


__all__ = [
    "COMMANDS",
    "DEFAULT_UNIT",
    "UNIT_MARKER",
    "configure_parser",
    "config_path",
    "handle",
    "render_unit",
    "unit_path",
]
