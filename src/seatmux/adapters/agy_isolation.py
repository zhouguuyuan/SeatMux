"""managed Antigravity账号的bubblewrap隔离。

只向官方二进制提供所选profile；不读取认证内容、不安装或执行登录。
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
    """仅分类已知隔离启动失败，不将可能含认证地址的原始stderr公开。"""
    value = stderr.lower()
    if "bwrap" in value and any(text in value for text in (
        "operation not permitted", "permission denied", "no permissions to create",
    )):
        return "isolation_permission_denied"
    return None


def available() -> bool:
    """仅检测Linux/bwrap是否存在；namespace实际可用性须由启动结果证明。"""

    return sys.platform.startswith("linux") and shutil.which(_BWRAP) is not None


def _error(code: str, message: str) -> SeatMuxError:
    return SeatMuxError(code, message)


def _absolute(value: str | Path, label: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise _error("invalid_path", f"{label}必须是绝对路径")
    return path


def _canonical(value: str | Path, label: str, *, strict: bool) -> Path:
    path = _absolute(value, label)
    try:
        return path.resolve(strict=strict)
    except OSError as exc:
        raise _error("invalid_path", f"无法解析{label}：{exc}") from exc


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
        raise _error("home_unavailable", "无法从passwd确定当前用户HOME") from exc


def _dangerous_path(path: Path, home: Path) -> bool:
    if path == Path("/") or path == home or home.is_relative_to(path):
        return True
    # 原生CLI常见认证/keyring目录及其父子目录均不得作为工作区或状态根。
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
    # 保护真实凭证目录，不把整个.local当凭证：默认seatmux状态就在其中。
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
        raise _error("oauth_profile_required", "OAuth-only需要独立managed profile。")
    if not account.name or Path(account.name).name != account.name or account.name in {".", ".."}:
        raise _error("invalid_account_name", "账号名不能作为profile目录名")

    if state_home is None:
        raise _error("auth_isolation_unavailable", "缺少SeatMux状态边界，不会回退默认会话")
    raw_state = _absolute(state_home, "state_home")
    if _has_symlink_component(raw_state):
        raise _error("unsafe_path", "state_home包含符号链接，拒绝可能的路径逃逸")
    state = _canonical(raw_state, "state_home", strict=False)
    home = _passwd_home()
    if _dangerous_path(state, home):
        raise _error("unsafe_path", "state_home是HOME、HOME祖先或默认凭证目录")

    profile = state / "profiles" / account.name
    if _has_symlink_component(profile):
        raise _error("unsafe_path", "profile包含符号链接，拒绝可能的路径逃逸")
    if account.profile is not None:
        configured = _canonical(account.profile, "account.profile", strict=False)
        if configured != profile:
            raise _error(
                "invalid_profile", "managed agy profile必须正好是state_home/profiles/account.name"
            )
    if _dangerous_path(profile, home):
        raise _error("unsafe_path", "profile是HOME或默认凭证目录")
    return state, profile


def validate_profile(
    account: Account,
    state_home: str | Path,
    *,
    create: bool = False,
    protected_paths: tuple[str | Path, ...] = (),
) -> Path:
    """校验账号唯一的规范profile路径，仅在明确指定时创建目录。"""

    state, profile = _validate_profile_shape(account, state_home)
    protected = _protected(protected_paths)
    if protected.count(profile) > 1:
        raise _error("profile_overlap", "同一个profile被多个账号登记")
    for other in protected:
        # 状态根可以是profile的祖先；注册列表中的本账号路径本身也允许。
        if other == profile:
            continue
        if other == state and profile.is_relative_to(state):
            continue
        if _overlap(profile, other):
            raise _error("profile_overlap", "profile与其它注册profile重叠")

    if _has_symlink_component(state) or _has_symlink_component(profile):
        raise _error("unsafe_path", "profile路径包含符号链接，拒绝可能的路径逃逸")
    try:
        state_exists = state.exists()
        profiles_dir = state / "profiles"
        if state.exists() and not state.is_dir():
            raise _error("invalid_state_home", "state_home不是目录")
        if profiles_dir.exists() and not profiles_dir.is_dir():
            raise _error("invalid_state_home", "state_home/profiles不是目录")
        if profile.exists():
            if profile.is_symlink():
                raise _error("unsafe_path", "profile不能是符号链接")
            if not profile.is_dir():
                raise _error("invalid_profile", "profile不是目录")
        elif not create:
            raise _error("profile_missing", "profile目录不存在；请先创建账号隔离profile")
        else:
            # 创建前先完成校验；只chmod专属叶目录，不修改已有共享父目录的权限。
            state.mkdir(parents=True, mode=0o700, exist_ok=True)
            profiles_dir.mkdir(mode=0o700, exist_ok=True)
            if _has_symlink_component(state) or _has_symlink_component(profile):
                raise _error("unsafe_path", "创建过程中发现符号链接，拒绝可能的路径逃逸")
            profile.mkdir(mode=0o700, exist_ok=True)
        if profile.stat().st_uid != os.getuid():
            raise _error("unsafe_profile_permissions", "profile不属于当前用户")
        if create:
            os.chmod(profile, stat.S_IRWXU)
        if stat.S_IMODE(profile.stat().st_mode) != 0o700:
            raise _error("unsafe_profile_permissions", "profile目录必须为0700；请修复权限后重试")
        if not state_exists and not state.exists():
            raise _error("invalid_state_home", "无法创建state_home")
    except SeatMuxError:
        raise
    except OSError as exc:
        raise _error("profile_create_failed", f"无法准备profile目录：{exc}") from exc
    return profile


# 宿主Claude认证、跨会话记录和运行状态不能作为项目重新暴露。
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
    # 根级文件只开放明确的手写指令；settings及其备份等默认不暴露。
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
        raise _error("unsafe_workspace", "workspace包含符号链接，拒绝路径逃逸")
    path = _canonical(raw, "workspace", strict=True)
    # 工作区不能覆盖私有proc/runtime/dev或官方二进制挂载点。
    reserved = ("/proc", "/run", "/dev", "/sys", "/etc", "/opt/seatmux")
    if any(_overlap(path, Path(root)) for root in reserved) or path in {
        Path("/tmp"),
        Path("/var"),
        Path("/var/tmp"),
        Path("/usr"),
        Path("/root"),
    }:
        raise _error("unsafe_workspace", "workspace不能暴露宿主运行目录或覆盖隔离挂载点")
    home = _passwd_home()
    claude_root = home / ".claude"
    in_claude = path.is_relative_to(claude_root)
    if not path.is_dir() or (
        _claude_private_path(path, claude_root) if in_claude else _dangerous_path(path, home)
    ):
        raise _error("unsafe_workspace", "workspace不是安全的项目目录；认证/会话入口不可暴露")
    all_protected = [state_home, profile, *_protected(protected_paths)]
    if any(_overlap(path, other) for other in all_protected):
        raise _error("workspace_overlap", "workspace不能与state/profile或其它保护路径重叠")
    return path


def _workspace_path(workspace: Path, value: str) -> Path:
    relative = Path(value)
    if not value or relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise _error("invalid_workspace_path", "include/exclude必须是工作区内非空相对路径，不能包含..")
    raw = workspace / relative
    if _has_symlink_component(raw):
        raise _error("unsafe_workspace", "include/exclude路径包含符号链接")
    path = _canonical(raw, "workspace include/exclude", strict=True)
    if not path.is_relative_to(workspace) or path == workspace:
        raise _error("invalid_workspace_path", "include/exclude不能越出工作区或指向整个工作区")
    if not (path.is_dir() or path.is_file()):
        raise _error("invalid_workspace_path", "include/exclude目标必须是已存在的普通文件或目录")
    return path


def _workspace_mounts(
    workspace: Path, includes: tuple[str, ...], excludes: tuple[str, ...]
) -> list[str]:
    claude_root = _passwd_home() / ".claude"
    projected = workspace == claude_root
    if includes and not projected:
        raise _error("invalid_workspace_include", "include仅用于.claude合成根；普通项目直接使用--cwd")
    exposed = []
    for value in includes:
        path = _workspace_path(workspace, value)
        if _claude_private_path(path, claude_root):
            raise _error("unsafe_workspace", "include不能暴露Claude认证、配置或其它会话状态")
        if any(_overlap(path, other) for other in exposed):
            raise _error("invalid_workspace_include", "include路径重复或重叠")
        exposed.append(path)
    if not projected:
        exposed = [workspace]

    hidden = []
    for value in excludes:
        path = _workspace_path(workspace, value)
        if not any(path.is_relative_to(other) for other in exposed):
            raise _error("invalid_workspace_exclude", "exclude必须位于显式暴露的项目中")
        if any(_overlap(path, other) for other in hidden):
            raise _error("invalid_workspace_exclude", "exclude路径重复或重叠")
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
        # 非递归：只读合成根，不改变显式子项目bind的读写权限。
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
    # 只继承用户明确配置的正常出口；不能把开发机代理端口写成部署默认值。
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
    """生成隔离argv/env及宿主启动cwd；namespace内工作目录由bwrap设置。"""

    if not available():
        raise _error("sandbox_unavailable", "未找到bwrap；不会回退到未隔离的agy启动")
    if account.allowed_env:
        raise _error("allowed_env_unsupported", "隔离agy不接受allowed_env，避免默默继承认证秘密")
    if not argv or not argv[0]:
        raise _error("invalid_argv", "agy启动参数缺少已解析的官方二进制")
    profile = validate_profile(account, state_home, protected_paths=protected_paths)
    try:
        executable = Path(argv[0]).resolve(strict=True)
    except OSError as exc:
        raise _error("invalid_executable", f"官方agy二进制不可用：{exc}") from exc
    if not executable.is_file():
        raise _error("invalid_executable", "argv[0]不是官方agy文件")

    bridge_dir: Path | None = None
    if browser_bridge_dir is not None:
        raw_bridge = _absolute(browser_bridge_dir, "browser_bridge_dir")
        if _has_symlink_component(raw_bridge):
            raise _error("unsafe_path", "browser_bridge_dir包含符号链接，拒绝路径逃逸")
        bridge_dir = _canonical(raw_bridge, "browser_bridge_dir", strict=True)
        if not bridge_dir.is_dir() or bridge_dir.stat().st_uid != os.getuid():
            raise _error("unsafe_path", "browser_bridge_dir必须是当前用户拥有的目录")
        if stat.S_IMODE(bridge_dir.stat().st_mode) != 0o700:
            raise _error("unsafe_path", "browser_bridge_dir权限必须为0700")

    home = _passwd_home()
    namespace_workspace = None
    if workspace is None and (workspace_include or workspace_exclude):
        raise _error("invalid_workspace_path", "include/exclude需要明确的workspace")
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
        # agy 1.5先检查DISPLAY才调用xdg-open；此处只启用私有链接助手，
        # 不挂载显示socket、不继承宿主DISPLAY，官方loopback回调仍由agy处理。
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
        # 会话状态随namespace销毁；认证原位挂载，可由官方CLI写回，不读取或复制token。
        data = profile / ".gemini" / "antigravity-cli"
        token = data / "antigravity-oauth-token"
        if _has_symlink_component(token) or not token.is_file():
            raise _error("auth_required", "并行任务需要所选账号已有官方认证存储；请先官方登录")
        runtime = home / ".gemini" / "antigravity-cli"
        command += ["--perms", "0700", "--tmpfs", str(runtime),
                    "--bind", str(token), str(runtime / token.name)]
        for name in ("bin", "builtin", "installation_id", "settings.json"):
            resource = data / name
            if resource.exists() or resource.is_symlink():
                valid_kind = resource.is_dir() if name in {"bin", "builtin"} else resource.is_file()
                if _has_symlink_component(resource) or not valid_kind:
                    raise _error("unsafe_path", "官方静态资源须为所选profile内的真实文件或目录")
                command += ["--ro-bind", str(resource), str(runtime / name)]
    if namespace_workspace is not None:
        command += _workspace_mounts(namespace_workspace, workspace_include, workspace_exclude)
        host_cwd = str(namespace_workspace)
    else:
        host_cwd = str(home)
    command += ["--chdir", host_cwd, "--", _NAMESPACE_BINARY, *argv[1:]]
    return command, env, "/"
