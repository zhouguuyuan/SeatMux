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
    allowed = set(account.allowed_env)
    env = {
        name: value
        for name, value in source.items()
        if not _endpoint(name.upper()) and (not _auth(name.upper()) or name in allowed)
    }
    if account.mode == "managed" and spec.profile_env and account.profile:
        env[spec.profile_env] = account.profile
    return env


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


async def terminate_process(process: asyncio.subprocess.Process, grace: float = 0.3) -> None:
    """只对start_new_session创建的自有进程组使用；同时回收持有pipe的子孙。"""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(process.wait(), grace)
    except TimeoutError:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await process.wait()


async def run_process(
    argv: list[str],
    *,
    cwd: str,
    env: dict[str, str],
    input_text: str | None = None,
    timeout: float = 300,
    max_output_bytes: int = 8388608,
    umask: int = -1,
) -> ProcessResult:
    if timeout <= 0 or max_output_bytes <= 0:
        raise SeatMuxError("invalid_process_limits", "进程超时和输出上限必须为正数")
    try:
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
        async with asyncio.timeout(timeout):
            await asyncio.gather(*tasks)
    except TimeoutError:
        status = "timeout"
        await terminate_process(process)
    except OutputLimit:
        status = "output_limit"
        await terminate_process(process)
    except asyncio.CancelledError:
        await asyncio.shield(terminate_process(process))
        raise
    except BaseException:
        await terminate_process(process)
        raise
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # 即使leader正常退出，也不留下它派生的后台进程。
        await terminate_process(process)
    return ProcessResult(
        out.decode(errors="replace"),
        redact(err.decode(errors="replace")),
        process.returncode,
        status,
    )
