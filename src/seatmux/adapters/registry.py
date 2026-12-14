"""Entry points for the three official CLIs; installation, sign-in state, and real runs are verified separately."""

from __future__ import annotations

import shutil
from pathlib import Path

from seatmux.models import Account, AgentSpec, SeatMuxError

AGENTS = {
    "antigravity": AgentSpec(
        "antigravity", ("agy",), "acp", ("acp",),
        ("acp", "--login"), quota_supported=True,
        install_url="https://antigravity.google/docs/cli/overview/",
        note="managed uses Linux/bwrap isolation; remote quota is checked through official /usage, never falling back to the host session.",
        login_hint="Complete Google OAuth in the official browser flow; managed does not forward the host keyring. Check official /usage afterwards.",
        login_url="https://antigravity.google/docs/install/",
        login_mode="browser",
        auth_hosts=("accounts.google.com/o/oauth2", "accounts.google.com/signin/oauth"),
    ),
    "claude": AgentSpec(
        "claude", ("claude",), "native", ("--print", "--output-format", "json"),
        ("auth", "login", "--claudeai"), "CLAUDE_CONFIG_DIR", True,
        install_url="https://code.claude.com/docs/en/setup",
        note="Native print JSON; CLAUDE_CONFIG_DIR isolation; auth status checks sign-in state, not generation or quota acceptance.",
        login_hint="Sign in through the official authentication flow; this account's CLAUDE_CONFIG_DIR profile is used only for isolation.",
        login_url="https://code.claude.com/docs/en/authentication",
        login_mode="browser",
        auth_hosts=("claude.ai/oauth", "claude.ai/login"),
    ),
    "codex": AgentSpec(
        "codex", ("codex",), "native", ("exec", "--json", "--ignore-user-config"),
        ("login",), "CODEX_HOME", True,
        install_url="https://developers.openai.com/codex/cli/",
        note="Native exec JSONL; CODEX_HOME isolation; login status checks sign-in state, not generation or quota acceptance.",
        login_hint="Sign in through the official authentication flow; this account's CODEX_HOME profile is used only for isolation.",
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
            "unknown_agent", f"Unsupported agent {name!r}; only agy, cc, and codex are supported"
        ) from None


def resolve_executable(spec: AgentSpec, account: Account | None = None) -> str:
    candidates = (account.executable,) if account and account.executable else spec.binaries
    for candidate in candidates:
        if candidate:
            resolved = shutil.which(candidate)
            if not resolved and not (account and account.executable) and Path(candidate).name == candidate:
                # A user service PATH may lack the official CLI's default user install directory; explicit configuration never falls back.
                resolved = shutil.which(str(Path.home() / ".local" / "bin" / candidate))
            if resolved:
                return str(Path(resolved).absolute())
    raise SeatMuxError(
        "agent_not_installed", f"Official {spec.name} CLI not found; installation: {spec.install_url}", 69
    )


def validate_account(
    spec: AgentSpec, account: Account, *, state_home=None, protected_paths=()
) -> None:
    if spec.name != account.agent:
        raise SeatMuxError("account_agent_mismatch", "Account does not belong to the selected agent")
    if not account.enabled:
        raise SeatMuxError("account_disabled", f"Account {account.name} is disabled")
    if account.mode != "managed":
        raise SeatMuxError("oauth_profile_required", "Legacy current sessions are kept for record only; create an independent OAuth account.")
    if account.allowed_env:
        raise SeatMuxError("oauth_env_forbidden", "OAuth-only does not accept authentication environment overrides.")
    from seatmux.models import validate_parallel_limit

    validate_parallel_limit(account)
    from seatmux.adapters.agy_isolation import available, validate_profile

    validate_profile(account, state_home, protected_paths=protected_paths)
    if spec.name == "antigravity":
        if not available():
            raise SeatMuxError("auth_isolation_unavailable", "agy requires Linux/bwrap; it never falls back to the host session.")
    elif not spec.profile_supported or not spec.profile_env:
        raise SeatMuxError("auth_isolation_unavailable", "Missing independent OAuth profile selector.")
