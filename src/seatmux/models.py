"""公共数据契约；账号记录不包含认证秘密。"""

from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


class SeatMuxError(Exception):
    def __init__(self, code: str, message: str, exit_code: int = 1):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code


@dataclass(frozen=True)
class AgentSpec:
    name: str
    binaries: tuple[str, ...]
    backend: str
    run_args: tuple[str, ...] = ()
    login_args: tuple[str, ...] | None = None
    profile_env: str | None = None
    profile_supported: bool = False
    quota_supported: bool = False
    model_flag: str | None = "--model"
    install_url: str = ""
    note: str = ""
    login_hint: str = ""
    login_url: str = ""
    login_mode: str = "terminal"
    auth_hosts: tuple[str, ...] = ()


@dataclass(frozen=True)
class Account:
    name: str
    agent: str
    profile: str | None = None
    executable: str | None = None
    enabled: bool = True
    max_parallel: int = 1
    allowed_env: tuple[str, ...] = ()
    # current 表示显式使用官方默认会话，而不是承诺独立账号。
    mode: str = "managed"
    label: str = ""


@dataclass(frozen=True)
class QuotaWindow:
    name: str
    remaining: float
    resets_at: float | None = None

    def __post_init__(self):
        if isinstance(self.remaining, bool) or not math.isfinite(self.remaining):
            raise ValueError("额度必须是有限数")
        if not 0 <= self.remaining <= 1:
            raise ValueError("remaining 必须介于 0 与 1")
        if self.resets_at is not None and not math.isfinite(self.resets_at):
            raise ValueError("额度重置时间必须是有限数")


@dataclass(frozen=True)
class QuotaSnapshot:
    account: str
    group: str
    windows: tuple[QuotaWindow, ...] = ()
    observed_at: float = field(default_factory=time.time)
    ttl: float = 120.0
    source: str = "official-cli"
    error: str | None = None

    def available(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return bool(
            self.windows
            and self.error is None
            and math.isfinite(self.observed_at)
            and math.isfinite(self.ttl)
            and self.ttl > 0
            and self.observed_at <= now < self.observed_at + self.ttl
            and all(w.resets_at is None or now < w.resets_at for w in self.windows)
        )

    @property
    def headroom(self) -> float | None:
        return min((w.remaining for w in self.windows), default=None)


@dataclass(frozen=True)
class RunRequest:
    agent: str
    prompt: str
    model: str | None = None
    account: str = "auto"
    cwd: str = field(default_factory=lambda: str(Path.cwd()))
    timeout: float = 300.0


@dataclass
class RunResult:
    agent: str
    account: str
    model: str | None = None
    status: str = "error"
    response: str = ""
    native_exit_code: int | None = None
    session_id: str | None = None
    usage: dict[str, Any] | None = None
    error: dict[str, str] | None = None
    duration_seconds: float = 0.0
    schema_version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def model_group(agent: str, model: str | None) -> str:
    if agent != "antigravity":
        return model or "default"
    if not model:
        raise SeatMuxError("model_required", "Antigravity 自动选路需要明确模型 ID")
    lowered = model.lower()
    if lowered.startswith("gemini"):
        return "gemini"
    if lowered.startswith(("claude", "gpt")):
        return "3p"
    raise SeatMuxError("unknown_quota_group", f"未确认模型 {model!r} 所属的官方配额组")
