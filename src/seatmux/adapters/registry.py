"""三家官方 CLI 入口；安装、登录状态与真实运行分别验证。"""

from __future__ import annotations

import shutil
from pathlib import Path

from seatmux.models import Account, AgentSpec, SeatMuxError

AGENTS = {
    "antigravity": AgentSpec(
        "antigravity", ("agy",), "acp", ("acp",),
        ("acp", "--login"), quota_supported=True,
        install_url="https://antigravity.google/docs/cli/overview/",
        note="managed 使用 Linux/bwrap 隔离；通过官方 /usage 检查远程额度，不回退宿主会话。",
        login_hint="在官方浏览器完成 Google OAuth 认证；managed 不转发宿主 keyring，结束后检查官方 /usage。",
        login_url="https://antigravity.google/docs/install/",
        login_mode="browser",
        auth_hosts=("accounts.google.com/o/oauth2", "accounts.google.com/signin/oauth"),
    ),
    "claude": AgentSpec(
        "claude", ("claude",), "native", ("--print", "--output-format", "json"),
        ("auth", "login", "--claudeai"), "CLAUDE_CONFIG_DIR", True,
        install_url="https://code.claude.com/docs/en/setup",
        note="原生 print JSON；CLAUDE_CONFIG_DIR 隔离；auth status 检查登录态，不代表生成或额度验收。",
        login_hint="按官方认证流程完成登录；此账号的CLAUDE_CONFIG_DIR profile仅用于边界隔离。",
        login_url="https://code.claude.com/docs/en/authentication",
        login_mode="browser",
        auth_hosts=("claude.ai/oauth", "claude.ai/login"),
    ),
    "codex": AgentSpec(
        "codex", ("codex",), "native", ("exec", "--json", "--ignore-user-config"),
        ("login",), "CODEX_HOME", True,
        install_url="https://developers.openai.com/codex/cli/",
        note="原生 exec JSONL；CODEX_HOME 隔离；login status 检查登录态，不代表生成或额度验收。",
        login_hint="按官方认证流程完成登录；此账号的CODEX_HOME profile仅用于边界隔离。",
        login_url="https://developers.openai.com/codex/auth/",
        login_mode="browser",
        auth_hosts=("auth.openai.com/oauth", "chatgpt.com/auth"),
    ),
}
ALIASES = {"agy": "antigravity", "cc": "claude", "claude-code": "claude"}


def get_agent(name: str) -> AgentSpec:
    key = ALIASES.get(name, name)
    try:
        return AGENTS[key]
    except KeyError:
        raise SeatMuxError(
            "unknown_agent", f"未支持的Agent {name!r}；当前仅支持 agy、cc、codex"
        ) from None


def resolve_executable(spec: AgentSpec, account: Account | None = None) -> str:
    candidates = (account.executable,) if account and account.executable else spec.binaries
    for candidate in candidates:
        if candidate:
            resolved = shutil.which(candidate)
            if not resolved and not (account and account.executable) and Path(candidate).name == candidate:
                # 用户服务PATH可能不含官方CLI的默认用户安装目录；显式配置绝不回退。
                resolved = shutil.which(str(Path.home() / ".local" / "bin" / candidate))
            if resolved:
                return str(Path(resolved).absolute())
    raise SeatMuxError(
        "agent_not_installed", f"未找到官方 {spec.name} CLI；安装说明：{spec.install_url}", 69
    )


def validate_account(
    spec: AgentSpec, account: Account, *, state_home=None, protected_paths=()
) -> None:
    if spec.name != account.agent:
        raise SeatMuxError("account_agent_mismatch", "账号不属于所选Agent")
    if not account.enabled:
        raise SeatMuxError("account_disabled", f"账号 {account.name} 已停用")
    if account.mode != "managed":
        raise SeatMuxError("oauth_profile_required", "旧current会话仅保留记录；请创建独立OAuth账号。")
    if account.allowed_env:
        raise SeatMuxError("oauth_env_forbidden", "OAuth-only不接受认证环境放行。")
    from seatmux.models import validate_parallel_limit

    validate_parallel_limit(account)
    from seatmux.adapters.agy_isolation import available, validate_profile

    validate_profile(account, state_home, protected_paths=protected_paths)
    if spec.name == "antigravity":
        if not available():
            raise SeatMuxError("auth_isolation_unavailable", "agy需要Linux/bwrap；不会回退宿主会话。")
    elif not spec.profile_supported or not spec.profile_env:
        raise SeatMuxError("auth_isolation_unavailable", "缺少独立OAuth profile选择器。")
