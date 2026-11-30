"""官方入口目录；登记、已安装与真实运行验收是不同状态。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from seatmux.models import Account, AgentSpec, SeatMuxError

AGENTS = {
    "claude": AgentSpec(
        "claude",
        ("claude",),
        "native",
        ("--print", "--output-format", "json"),
        ("auth", "login"),
        "CLAUDE_CONFIG_DIR",
        True,
        install_url="https://code.claude.com/docs/en/setup",
        note="原生 print JSON；配置目录由官方 CLAUDE_CONFIG_DIR 选择；剩余额度未知。",
    ),
    "codex": AgentSpec(
        "codex",
        ("codex",),
        "native",
        ("exec", "--json"),
        ("login",),
        "CODEX_HOME",
        True,
        install_url="https://developers.openai.com/codex/cli/",
        note="原生 exec JSONL；CODEX_HOME 隔离；配置profile不等于账号。",
    ),
    "antigravity": AgentSpec(
        "antigravity",
        ("agy",),
        "native",
        ("--print", "--output-format", "json"),
        ("acp", "--login"),
        quota_supported=True,
        install_url="https://antigravity.google/docs/cli/overview/",
        note="managed使用Linux/bwrap隔离，不是官方账号selector；登录持久化及四账号未验收，失败不回退宿主。current仍是默认会话。",
    ),
    "gemini": AgentSpec(
        "gemini",
        ("gemini",),
        "native",
        ("--prompt", "", "--output-format", "json"),
        (),
        install_url="https://geminicli.com/docs/",
        note="原生headless；多账号隔离及剩余额度未验证。",
    ),
    "cursor": AgentSpec(
        "cursor",
        ("cursor-agent", "agent"),
        "native",
        ("--print", "--output-format", "json"),
        ("login",),
        install_url="https://cursor.com/docs/cli/overview",
        note="Cursor官方agent/cursor-agent；需doctor核实实际二进制身份。",
    ),
    "copilot": AgentSpec(
        "copilot",
        ("copilot",),
        "acp",
        ("--acp", "--stdio"),
        install_url="https://docs.github.com/en/copilot/how-tos/copilot-cli",
        note="官方ACP；PATH中的copilot可能只是未安装的启动shim。",
    ),
    "opencode": AgentSpec(
        "opencode",
        ("opencode",),
        "acp",
        ("acp",),
        ("auth", "login"),
        install_url="https://opencode.ai/docs/acp/",
    ),
    "qwen": AgentSpec(
        "qwen",
        ("qwen",),
        "acp",
        ("--acp",),
        (),
        install_url="https://qwenlm.github.io/qwen-code-docs/",
    ),
    "kimi": AgentSpec(
        "kimi",
        ("kimi",),
        "acp",
        ("acp",),
        ("login",),
        install_url="https://moonshotai.github.io/kimi-cli/",
    ),
    "droid": AgentSpec(
        "droid",
        ("droid",),
        "acp",
        ("exec", "--output-format", "acp"),
        install_url="https://docs.factory.ai/cli/",
    ),
    "goose": AgentSpec(
        "goose",
        ("goose",),
        "acp",
        ("acp",),
        ("configure",),
        install_url="https://block.github.io/goose/",
    ),
    "kilo": AgentSpec(
        "kilo",
        ("kilo",),
        "acp",
        ("acp",),
        install_url="https://kilo.ai/docs/",
    ),
    "deepseek": AgentSpec(
        "deepseek",
        ("dsh",),
        "acp",
        ("--profile", "acp"),
        install_url="https://github.com/deepseek-ai/DeepSeek-Harness",
    ),
    "amp": AgentSpec(
        "amp",
        ("amp",),
        "native",
        ("--execute", "--stream-json"),
        ("login",),
        model_flag=None,
        install_url="https://ampcode.com/manual",
        note="原生执行事件流；不假设支持任意--model或配额接口。",
    ),
}
ALIASES = {
    "agy": "antigravity",
    "claude-code": "claude",
    "github-copilot": "copilot",
    "deepseek-harness": "deepseek",
    "kilocode": "kilo",
    "factory-droid": "droid",
}


def get_agent(name: str) -> AgentSpec:
    key = ALIASES.get(name, name)
    try:
        return AGENTS[key]
    except KeyError:
        raise SeatMuxError(
            "unknown_agent", f"未知Agent {name!r}；运行 seatmux agents list"
        ) from None


def resolve_executable(spec: AgentSpec, account: Account | None = None) -> str:
    candidates = (account.executable,) if account and account.executable else spec.binaries
    for candidate in candidates:
        if candidate:
            resolved = shutil.which(candidate)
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
    if account.mode == "managed":
        if spec.name == "antigravity":
            from seatmux.adapters.agy_isolation import available, validate_profile

            if account.max_parallel != 1:
                raise SeatMuxError(
                    "invalid_parallel_limit",
                    "agy隔离账号每个profile只允许一个原生进程；不同账号可并行。",
                )
            if state_home is None or not available():
                raise SeatMuxError(
                    "auth_isolation_unavailable",
                    "agy独立账号需要Linux/bwrap和明确的SeatMux状态边界；不会回退默认会话。",
                )
            validate_profile(account, state_home, protected_paths=protected_paths)
            return
        if not spec.profile_supported or not spec.profile_env:
            raise SeatMuxError(
                "auth_isolation_unavailable",
                f"{spec.name} 尚无已验证的独立认证选择器；不能把多个别名当独立账号。"
                "可显式登记 --current 使用官方默认会话；不会覆盖keyring或搬运token。",
            )
        if not account.profile or not Path(account.profile).is_absolute():
            raise SeatMuxError("invalid_profile", "独立profile必须是绝对路径")
        if not os.path.isdir(account.profile):
            raise SeatMuxError("profile_missing", "profile目录不存在；请先 accounts login")
    elif account.mode != "current":
        raise SeatMuxError("invalid_account_mode", "未知账号模式")
