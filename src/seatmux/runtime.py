"""无常驻服务的进程监督与环境隔离；不处理任何OAuth token文件。"""

from __future__ import annotations

import asyncio
import os
import re
import signal
from collections.abc import Mapping
from dataclasses import dataclass

from seatmux.models import Account, AgentSpec, SeatMuxError

_PROVIDER_PREFIXES = (
    "ANTHROPIC_",
    "CLAUDE_",
    "OPENAI_",
    "CODEX_",
    "GEMINI_",
    "GOOGLE_",
    "GCLOUD_",
    "COPILOT_",
    "GITHUB_",
    "GH_",
    "CURSOR_",
    "AMP_",
    "KIMI_",
    "MOONSHOT_",
    "QWEN_",
    "DASHSCOPE_",
    "DEEPSEEK_",
    "FACTORY_",
    "OPENCODE_",
    "GOOSE_",
    "KILO_",
    "KILOCODE_",
    "DROID_",
    "DSH_",
)
_ENDPOINT_NAMES = {
    "ANTHROPIC_BASE_URL",
    "OPENAI_BASE_URL",
    "OPENAI_API_BASE",
    "GOOGLE_GEMINI_BASE_URL",
    "GEMINI_API_BASE",
    "ANTHROPIC_API_URL",
}
_AUTH_NAMES = {
    "GOOGLE_APPLICATION_CREDENTIALS",
    "AGY_ADC_AUTH",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
}


def _endpoint(name):
    return name in _ENDPOINT_NAMES or (
        name.startswith(_PROVIDER_PREFIXES)
        and any(part in name for part in ("BASE_URL", "API_BASE", "ENDPOINT"))
    )


def _auth(name):
    return name in _AUTH_NAMES or (
        name.startswith(_PROVIDER_PREFIXES)
        and any(part in name for part in ("TOKEN", "API_KEY", "AUTH_TOKEN", "PASSWORD", "SECRET"))
    )


def build_environment(
    spec: AgentSpec, account: Account, parent: Mapping[str, str] | None = None
) -> dict[str, str]:
    source = os.environ if parent is None else parent
    if account.allowed_env:
        raise SeatMuxError("oauth_env_forbidden", "OAuth-only不接受认证环境放行；请创建独立OAuth登记。")
    # 整个provider命名空间默认不继承，避免云平台选择、profile和bare模式绕过OAuth。
    env = {
        name: value
        for name, value in source.items()
        if not name.upper().startswith(_PROVIDER_PREFIXES)
        and not _endpoint(name.upper()) and not _auth(name.upper())
        and not name.upper().startswith(("AGY_", "AWS_", "AZURE_", "ANTIGRAVITY_"))
    }
    if account.mode == "managed" and spec.profile_env and account.profile:
        env[spec.profile_env] = account.profile
    return env


def validate_oauth_config(spec: AgentSpec, account: Account, *, cwd=None) -> None:
    """只检查普通配置中的认证选择器；不读任何凭据文件。"""
    import json
    import tomllib
    from pathlib import Path

    if not account.profile:
        raise SeatMuxError("oauth_profile_required", "OAuth-only需要独立profile。")
    root = Path(account.profile)
    paths = {
        "codex": ["config.toml"],
        "antigravity": [".gemini/antigravity-cli/settings.json", ".gemini/config/config.json"],
    }.get(spec.name, [])
    configs = [root / relative for relative in paths]
    if spec.name == "codex" and cwd is not None:
        workspace = Path(cwd).absolute()
        configs.extend(parent / ".codex/config.toml" for parent in (workspace, *workspace.parents))
    for path in dict.fromkeys(configs):
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise SeatMuxError("oauth_config_conflict", "认证配置不能通过符号链接加载外部内容。")
        if not path.exists():
            continue
        try:
            if path.stat().st_size > 131072:
                raise ValueError("config size")
            data = tomllib.loads(path.read_text()) if path.suffix == ".toml" else json.loads(path.read_text())
            if not isinstance(data, dict):
                raise ValueError("config type")
        except (OSError, ValueError):
            raise SeatMuxError("oauth_config_conflict", "无法安全确认profile的普通认证配置。") from None
        if spec.name == "codex":
            for key, value in data.items():
                if key in {"forced_login_method", "model_provider", "cli_auth_credentials_store"}:
                    expected = {"forced_login_method": "chatgpt", "model_provider": "openai",
                                "cli_auth_credentials_store": "file"}[key]
                    conflict = value != expected
                else:
                    conflict = any(part in key.lower() for part in (
                        "auth", "token", "api_key", "provider", "base_url", "endpoint", "issuer",
                    ))
                if conflict:
                    raise SeatMuxError("oauth_config_conflict", "独立profile存在非官方OAuth认证/路由配置。")
        else:
            auth = data.get("auth", {})
            user = data.get("userSettings", {})
            if (not isinstance(auth, dict) or not isinstance(user, dict)
                    or auth.get("type", "oauth-personal") != "oauth-personal"
                    or data.get("modelProvider", "") != ""
                    or data.get("gcp") or user.get("enableAdc")
                    or data.get("useG1Credits")):
                raise SeatMuxError("oauth_config_conflict", "agy仅支持个人OAuth；禁止API/ADC/Cloud和额外credits。")


def official_command(spec: AgentSpec, account: Account, args, *, cwd=None) -> list[str]:
    """固定认证策略；登录、核验和执行共用，不修改官方凭据。"""
    from seatmux.adapters.registry import resolve_executable

    validate_oauth_config(spec, account, cwd=cwd)
    binary = resolve_executable(spec, account)
    if spec.name == "claude":
        return [binary, "--setting-sources", "", "--settings",
                '{"forceLoginMethod":"claudeai"}', *args]
    if spec.name == "codex":
        return [binary, "-c", 'forced_login_method="chatgpt"',
                "-c", 'model_provider="openai"',
                "-c", 'cli_auth_credentials_store="file"',
                "-c", 'chatgpt_base_url="https://chatgpt.com/backend-api/"', *args]
    return [binary, *args]


def redact(text: str) -> str:
    text = re.sub(r"(?i)\bBearer\s+[^\s\"']+", "Bearer [REDACTED]", text)
    text = re.sub(
        r"(?i)(\b(?:access_token|refresh_token|id_token|api[_-]?key|auth[_-]?token|password)"
        r"[\"']?\s*[:=]\s*[\"']?)[^\s,\"'&}]+",
        r"\1[REDACTED]",
        text,
    )
    return re.sub(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,})", "[REDACTED]", text)


@dataclass
class ProcessResult:
    stdout: str = ""
    stderr: str = ""
    returncode: int | None = None
    status: str = "completed"


async def terminate_process(process: asyncio.subprocess.Process, grace: float = 0.3) -> str:
    """回收自有进程组；返回实际信号操作与真实退出码共同证明的清理结果。"""
    running = process.returncode is None
    sent_term = False
    try:
        os.killpg(process.pid, signal.SIGTERM)
        sent_term = True
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(process.wait(), grace)
    except TimeoutError:
        pass
    killed_main = process.returncode is None
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await process.wait()
    if killed_main:
        return "killed"
    if process.returncode == 0:
        return "exited"
    if running and sent_term and process.returncode == -signal.SIGTERM:
        return "terminated"
    return "failed"


async def run_process(
    argv: list[str],
    *,
    cwd: str,
    env: dict[str, str],
    input_text: str | None = None,
    timeout: float = 300,
    max_output_bytes: int = 8388608,
    umask: int = -1,
    deadline: float | None = None,
) -> ProcessResult:
    if timeout <= 0 or max_output_bytes <= 0:
        raise SeatMuxError("invalid_process_limits", "进程超时和输出上限必须为正数")
    loop = asyncio.get_running_loop()
    deadline = min(loop.time() + timeout, deadline) if deadline is not None else loop.time() + timeout
    if loop.time() >= deadline:
        return ProcessResult(status="timeout")
    try:
        async with asyncio.timeout_at(deadline):
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                umask=umask,
            )
    except TimeoutError:
        return ProcessResult(status="timeout")
    except OSError as exc:
        raise SeatMuxError("spawn_failed", f"无法启动官方CLI：{redact(str(exc))}", 69) from exc
    out, err = bytearray(), bytearray()
    total = 0

    class OutputLimit(Exception):
        pass

    async def read(stream, target):
        nonlocal total
        while chunk := await stream.read(65536):
            total += len(chunk)
            if total > max_output_bytes:
                raise OutputLimit
            target.extend(chunk)

    async def feed():
        try:
            if input_text is not None:
                process.stdin.write(input_text.encode())
                await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.stdin.close()

    tasks = [
        asyncio.create_task(read(process.stdout, out)),
        asyncio.create_task(read(process.stderr, err)),
        asyncio.create_task(feed()),
        asyncio.create_task(process.wait()),
    ]
    status = "completed"
    try:
        async with asyncio.timeout_at(deadline):
            await asyncio.gather(*tasks)
    except TimeoutError:
        status = "timeout"
    except OutputLimit:
        status = "output_limit"
    finally:
        async def cleanup():
            # 即使leader正常退出，也不留下它派生的后台进程。
            try:
                await terminate_process(process)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        cleanup_task = asyncio.create_task(cleanup(), name="seatmux.process.cleanup")
        cancelled = False
        while True:
            try:
                await asyncio.shield(cleanup_task)
                break
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError
    return ProcessResult(
        out.decode(errors="replace"),
        redact(err.decode(errors="replace")),
        process.returncode,
        status,
    )
