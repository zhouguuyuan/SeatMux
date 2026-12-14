"""bubblewrap isolation for managed Antigravity accounts.

Only the selected profile is exposed to the official binary; authentication content is never read, and nothing is installed or signed in.
"""

from __future__ import annotations

import os
import pwd
import shutil
import stat
import sys
from pathlib import Path

from seatmux.models import Account, SeatMuxError

_BWRAP = "bwrap"
_NAMESPACE_BINARY = "/opt/seatmux/agy"
_NAMESPACE_BRIDGE = "/opt/seatmux/bridge"
_PATH_ENV_NAMES = {"LANG", "TZ", "TERM", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"}


def launch_error(stderr: str) -> str | None:
    """Classify only known isolation start failures; raw stderr that may contain authentication URLs is never exposed."""
    value = stderr.lower()
    if "bwrap" in value and any(text in value for text in (
        "operation not permitted", "permission denied", "no permissions to create",
    )):
        return "isolation_permission_denied"
    return None


def available() -> bool:
    """Detect only whether Linux/bwrap exists; actual namespace availability must be proven by a start result."""

    return sys.platform.startswith("linux") and shutil.which(_BWRAP) is not None


def _error(code: str, message: str) -> SeatMuxError:
    return SeatMuxError(code, message)


def _absolute(value: str | Path, label: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise _error("invalid_path", f"{label} must be an absolute path")
    return path


def _canonical(value: str | Path, label: str, *, strict: bool) -> Path:
    path = _absolute(value, label)
    try:
        return path.resolve(strict=strict)
    except OSError as exc:
        raise _error("invalid_path", f"Cannot resolve {label}: {exc}") from exc


def _has_symlink_component(path: Path) -> bool:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            if current.is_symlink():
                return True
        except OSError:
            return True
    return False


def _passwd_home() -> Path:
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir).resolve(strict=True)
    except (KeyError, OSError) as exc:
        raise _error("home_unavailable", "Cannot determine the current user's HOME from passwd") from exc


def _dangerous_path(path: Path, home: Path) -> bool:
    if path == Path("/") or path == home or home.is_relative_to(path):
        return True
    # Common native CLI authentication/keyring directories and their parents or children can never be a workspace or state root.
    credential_roots = (
        home / ".gemini",
        home / ".config",
        home / ".claude",
        home / ".codex",
        home / ".local/share/keyrings",
        home / ".local/share/antigravity",
        home / ".local/share/antigravity-cli",
        home / ".cache",
        home / ".aws",
        home / ".ssh",
    )
    # Protect real credential directories without treating all of .local as credentials: the default seatmux state lives there.
    return any(_overlap(path, root.resolve(strict=False)) for root in credential_roots)


def _overlap(left: Path, right: Path) -> bool:
    return left == right or left.is_relative_to(right) or right.is_relative_to(left)


def _protected(protected_paths: tuple[str | Path, ...]) -> list[Path]:
    result = []
    for value in protected_paths:
        result.append(_canonical(value, "protected path", strict=False))
    return result


def _validate_profile_shape(account: Account, state_home: str | Path) -> tuple[Path, Path]:
    if account.agent not in {"antigravity", "claude", "codex"} or account.mode != "managed":
        raise _error("oauth_profile_required", "OAuth-only requires an independent managed profile.")
    if not account.name or Path(account.name).name != account.name or account.name in {".", ".."}:
        raise _error("invalid_account_name", "Account name cannot be used as a profile directory name")

    if state_home is None:
        raise _error("auth_isolation_unavailable", "Missing SeatMux state boundary; the default session is never used as a fallback")
    raw_state = _absolute(state_home, "state_home")
    if _has_symlink_component(raw_state):
        raise _error("unsafe_path", "state_home contains a symbolic link; rejected as a possible path escape")
    state = _canonical(raw_state, "state_home", strict=False)
    home = _passwd_home()
    if _dangerous_path(state, home):
        raise _error("unsafe_path", "state_home is HOME, an ancestor of HOME, or a default credential directory")

    profile = state / "profiles" / account.name
    if _has_symlink_component(profile):
        raise _error("unsafe_path", "profile contains a symbolic link; rejected as a possible path escape")
    if account.profile is not None:
        configured = _canonical(account.profile, "account.profile", strict=False)
        if configured != profile:
            raise _error(
                "invalid_profile", "managed agy profile must be exactly state_home/profiles/account.name"
            )
    if _dangerous_path(profile, home):
        raise _error("unsafe_path", "profile is HOME or a default credential directory")
    return state, profile


def validate_profile(
    account: Account,
    state_home: str | Path,
    *,
    create: bool = False,
    protected_paths: tuple[str | Path, ...] = (),
) -> Path:
    """Validate the account's unique canonical profile path; create the directory only when explicitly requested."""

    state, profile = _validate_profile_shape(account, state_home)
    protected = _protected(protected_paths)
    if protected.count(profile) > 1:
        raise _error("profile_overlap", "The same profile is registered by multiple accounts")
    for other in protected:
        # The state root may be an ancestor of the profile; this account's own path in the registry is also allowed.
        if other == profile:
            continue
        if other == state and profile.is_relative_to(state):
            continue
        if _overlap(profile, other):
            raise _error("profile_overlap", "profile overlaps another registered profile")

    if _has_symlink_component(state) or _has_symlink_component(profile):
        raise _error("unsafe_path", "profile path contains a symbolic link; rejected as a possible path escape")
    try:
        state_exists = state.exists()
        profiles_dir = state / "profiles"
        if state.exists() and not state.is_dir():
            raise _error("invalid_state_home", "state_home is not a directory")
        if profiles_dir.exists() and not profiles_dir.is_dir():
            raise _error("invalid_state_home", "state_home/profiles is not a directory")
        if profile.exists():
            if profile.is_symlink():
                raise _error("unsafe_path", "profile cannot be a symbolic link")
            if not profile.is_dir():
                raise _error("invalid_profile", "profile is not a directory")
        elif not create:
            raise _error("profile_missing", "profile directory does not exist; create the account isolation profile first")
        else:
            # Validate before creating; chmod only the dedicated leaf directory and never change permissions of existing shared parents.
            state.mkdir(parents=True, mode=0o700, exist_ok=True)
            profiles_dir.mkdir(mode=0o700, exist_ok=True)
            if _has_symlink_component(state) or _has_symlink_component(profile):
                raise _error("unsafe_path", "Symbolic link found during creation; rejected as a possible path escape")
            profile.mkdir(mode=0o700, exist_ok=True)
        if profile.stat().st_uid != os.getuid():
            raise _error("unsafe_profile_permissions", "profile is not owned by the current user")
        if create:
            os.chmod(profile, stat.S_IRWXU)
        if stat.S_IMODE(profile.stat().st_mode) != 0o700:
            raise _error("unsafe_profile_permissions", "profile directory must be 0700; fix permissions and retry")
        if not state_exists and not state.exists():
            raise _error("invalid_state_home", "Cannot create state_home")
    except SeatMuxError:
        raise
    except OSError as exc:
        raise _error("profile_create_failed", f"Cannot prepare profile directory: {exc}") from exc
    return profile


# Host Claude authentication, cross-session records, and runtime state can never be re-exposed as a project.
_CLAUDE_PRIVATE_DIRS = frozenset({
    "projects", "sessions", "session", "session-env", "shell-snapshots", "todos",
    "tasks", "teams", "jobs", "state", "daemon", "debug", "backups", "cache",
    "file-history", "history", "telemetry", "usage-data", "memory", "plans",
    "paste-cache", "downloads", "tmp", "artifacts", "instruction-history",
    "feedback", "plugins", "worktrees", "PROJECT_MEMORY", "credentials", "auth",
    "keyring", "keyrings",
})


def _claude_private_path(path: Path, root: Path) -> bool:
    relative = path.relative_to(root)
    if not relative.parts:
        return False
    first = relative.parts[0]
    entry = root / first
    # Only explicit hand-written instruction files are exposed at the root; settings and their backups are hidden by default.
    return (
        first.startswith((".", "settings", "claudex.settings", "history", "stats-", "daemon."))
        or first in _CLAUDE_PRIVATE_DIRS
        or (not entry.is_dir() and first != "CLAUDE.md")
    )


def _safe_workspace(
    workspace: str | Path,
    *,
    state_home: Path,
    profile: Path,
    protected_paths: tuple[str | Path, ...],
) -> Path:
    raw = _absolute(workspace, "workspace")
    if _has_symlink_component(raw):
        raise _error("unsafe_workspace", "workspace contains a symbolic link; path escape rejected")
    path = _canonical(raw, "workspace", strict=True)
    # The workspace cannot cover private proc/runtime/dev or official binary mount points.
    reserved = ("/proc", "/run", "/dev", "/sys", "/etc", "/opt/seatmux")
    if any(_overlap(path, Path(root)) for root in reserved) or path in {
        Path("/tmp"),
        Path("/var"),
        Path("/var/tmp"),
        Path("/usr"),
        Path("/root"),
    }:
        raise _error("unsafe_workspace", "workspace cannot expose host runtime directories or cover isolation mount points")
    home = _passwd_home()
    claude_root = home / ".claude"
    in_claude = path.is_relative_to(claude_root)
    if not path.is_dir() or (
        _claude_private_path(path, claude_root) if in_claude else _dangerous_path(path, home)
    ):
        raise _error("unsafe_workspace", "workspace is not a safe project directory; authentication/session entry points cannot be exposed")
    all_protected = [state_home, profile, *_protected(protected_paths)]
    if any(_overlap(path, other) for other in all_protected):
        raise _error("workspace_overlap", "workspace cannot overlap state/profile or other protected paths")
    return path


def _workspace_path(workspace: Path, value: str) -> Path:
    relative = Path(value)
    if not value or relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise _error("invalid_workspace_path", "include/exclude must be non-empty relative paths inside the workspace without ..")
    raw = workspace / relative
    if _has_symlink_component(raw):
        raise _error("unsafe_workspace", "include/exclude path contains a symbolic link")
    path = _canonical(raw, "workspace include/exclude", strict=True)
    if not path.is_relative_to(workspace) or path == workspace:
        raise _error("invalid_workspace_path", "include/exclude cannot leave the workspace or point at the whole workspace")
    if not (path.is_dir() or path.is_file()):
        raise _error("invalid_workspace_path", "include/exclude target must be an existing regular file or directory")
    return path


def _workspace_mounts(
    workspace: Path, includes: tuple[str, ...], excludes: tuple[str, ...]
) -> list[str]:
    claude_root = _passwd_home() / ".claude"
    projected = workspace == claude_root
    if includes and not projected:
        raise _error("invalid_workspace_include", "include is only for the .claude synthetic root; ordinary projects use --cwd directly")
    exposed = []
    for value in includes:
        path = _workspace_path(workspace, value)
        if _claude_private_path(path, claude_root):
            raise _error("unsafe_workspace", "include cannot expose Claude authentication, configuration, or other session state")
        if any(_overlap(path, other) for other in exposed):
            raise _error("invalid_workspace_include", "include paths are duplicated or overlap")
        exposed.append(path)
    if not projected:
        exposed = [workspace]

    hidden = []
    for value in excludes:
        path = _workspace_path(workspace, value)
        if not any(path.is_relative_to(other) for other in exposed):
            raise _error("invalid_workspace_exclude", "exclude must be inside an explicitly exposed project")
        if any(_overlap(path, other) for other in hidden):
            raise _error("invalid_workspace_exclude", "exclude paths are duplicated or overlap")
        hidden.append(path)

    command = ["--tmpfs", str(workspace)] if projected else []
    for path in exposed:
        command += ["--bind", str(path), str(path)]
    for path in hidden:
        if path.is_dir():
            command += ["--tmpfs", str(path), "--remount-ro", str(path)]
        else:
            command += ["--ro-bind", "/dev/null", str(path)]
    if projected:
        # Non-recursive: the synthetic root is read-only without changing read/write access of explicit subproject binds.
        command += ["--remount-ro", str(workspace)]
    return command


def _filtered_environment() -> dict[str, str]:
    env: dict[str, str] = {}
    for name, value in os.environ.items():
        upper = name.upper()
        if (upper in _PATH_ENV_NAMES or upper.startswith("LC_")) and (
            name == upper or name == name.lower()
        ):
            env[name] = value
    # Inherit only egress the user explicitly configured; a development machine's proxy port must never become a deployment default.
    return env


def prepare_agy_launch(
    account: Account,
    argv: list[str],
    *,
    state_home: str | Path,
    workspace: str | Path | None = None,
    protected_paths: tuple[str | Path, ...] = (),
    workspace_include: tuple[str, ...] = (),
    workspace_exclude: tuple[str, ...] = (),
    private_runtime: bool = False,
    browser_bridge_dir: str | Path | None = None,
) -> tuple[list[str], dict[str, str], str]:
    """Build the isolated argv/env and host launch cwd; bwrap sets the working directory inside the namespace."""

    if not available():
        raise _error("sandbox_unavailable", "bwrap not found; agy is never started without isolation as a fallback")
    if account.allowed_env:
        raise _error("allowed_env_unsupported", "Isolated agy does not accept allowed_env, so authentication secrets cannot be inherited silently")
    if not argv or not argv[0]:
        raise _error("invalid_argv", "agy launch arguments lack the resolved official binary")
    profile = validate_profile(account, state_home, protected_paths=protected_paths)
    try:
        executable = Path(argv[0]).resolve(strict=True)
    except OSError as exc:
        raise _error("invalid_executable", f"Official agy binary unavailable: {exc}") from exc
    if not executable.is_file():
        raise _error("invalid_executable", "argv[0] is not the official agy file")

    bridge_dir: Path | None = None
    if browser_bridge_dir is not None:
        raw_bridge = _absolute(browser_bridge_dir, "browser_bridge_dir")
        if _has_symlink_component(raw_bridge):
            raise _error("unsafe_path", "browser_bridge_dir contains a symbolic link; path escape rejected")
        bridge_dir = _canonical(raw_bridge, "browser_bridge_dir", strict=True)
        if not bridge_dir.is_dir() or bridge_dir.stat().st_uid != os.getuid():
            raise _error("unsafe_path", "browser_bridge_dir must be a directory owned by the current user")
        if stat.S_IMODE(bridge_dir.stat().st_mode) != 0o700:
            raise _error("unsafe_path", "browser_bridge_dir permissions must be 0700")

    home = _passwd_home()
    namespace_workspace = None
    if workspace is None and (workspace_include or workspace_exclude):
        raise _error("invalid_workspace_path", "include/exclude requires an explicit workspace")
    if workspace is not None:
        state = _canonical(state_home, "state_home", strict=False)
        namespace_workspace = _safe_workspace(
            workspace,
            state_home=state,
            profile=profile,
            protected_paths=protected_paths,
        )

    env = _filtered_environment()
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / ".config"),
        XDG_DATA_HOME=str(home / ".local/share"),
        XDG_STATE_HOME=str(home / ".local/state"),
        XDG_CACHE_HOME=str(home / ".cache"),
        XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}",
        TMPDIR="/tmp",
        BROWSER=f"{_NAMESPACE_BRIDGE}/browser-helper" if bridge_dir is not None else "/usr/bin/false",
        PATH=f"{_NAMESPACE_BRIDGE}:/usr/local/bin:/usr/bin:/bin"
        if bridge_dir is not None
        else "/usr/local/bin:/usr/bin:/bin",
    )

    if bridge_dir is not None:
        # agy 1.5 checks DISPLAY before calling xdg-open; only the private link helper is enabled here,
        # without mounting a display socket or inheriting the host DISPLAY. agy still handles the official loopback callback.
        env["DISPLAY"] = ":seatmux-browser-bridge"

    command = [
        shutil.which(_BWRAP) or _BWRAP,
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
    ]
    for path in ("/usr", "/etc", "/lib", "/lib64"):
        if Path(path).exists():
            command += ["--ro-bind", path, path]
    uid_runtime = f"/run/user/{os.getuid()}"
    command += [
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/sbin",
        "/sbin",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--tmpfs",
        "/run",
        "--dir",
        uid_runtime,
        "--dir",
        "/opt/seatmux",
        "--ro-bind",
        str(executable),
        _NAMESPACE_BINARY,
        "--bind",
        str(profile),
        str(home),
    ]
    if bridge_dir is not None:
        command += ["--bind", str(bridge_dir), _NAMESPACE_BRIDGE]
    if private_runtime:
        # Session state is destroyed with the namespace; authentication is mounted in place so the official CLI can write back, and tokens are never read or copied.
        data = profile / ".gemini" / "antigravity-cli"
        token = data / "antigravity-oauth-token"
        if _has_symlink_component(token) or not token.is_file():
            raise _error("auth_required", "Parallel tasks require existing official authentication storage for the selected account; sign in officially first")
        runtime = home / ".gemini" / "antigravity-cli"
        command += ["--perms", "0700", "--tmpfs", str(runtime),
                    "--bind", str(token), str(runtime / token.name)]
        for name in ("bin", "builtin", "installation_id", "settings.json"):
            resource = data / name
            if resource.exists() or resource.is_symlink():
                valid_kind = resource.is_dir() if name in {"bin", "builtin"} else resource.is_file()
                if _has_symlink_component(resource) or not valid_kind:
                    raise _error("unsafe_path", "Official static resources must be real files or directories inside the selected profile")
                command += ["--ro-bind", str(resource), str(runtime / name)]
    if namespace_workspace is not None:
        command += _workspace_mounts(namespace_workspace, workspace_include, workspace_exclude)
        host_cwd = str(namespace_workspace)
    else:
        host_cwd = str(home)
    command += ["--chdir", host_cwd, "--", _NAMESPACE_BINARY, *argv[1:]]
    return command, env, "/"
