"""Host-independent session versioning and capability discovery; legacy NDJSON without a version defaults to v1."""
from __future__ import annotations

from typing import Any, Protocol

from seatmux.models import SeatMuxError


class ModelSessionProtocol(Protocol):
    """Hosts depend only on the object event contract, not on SeatMux internals or process handles."""

    completion_success: bool

    async def send(self, command: dict[str, Any]) -> None: ...

    async def receive(self) -> dict[str, Any] | None: ...

    async def wait(self) -> None: ...

    async def close(self) -> None: ...

API_VERSION = 1
CAPABILITIES = ("model_session", "native_task", "caller_tools", "cancellation")


def validate_version(message):
    version = message.get("protocol_version", API_VERSION)
    if type(version) is not int or version != API_VERSION:
        raise SeatMuxError(
            "unsupported_protocol_version", "Unsupported SeatMux protocol version; use protocol_version=1.", 2,
        )


def capabilities():
    return {
        "protocol": "seatmux", "protocol_version": API_VERSION,
        "capabilities": list(CAPABILITIES),
        "transports": {
            "http": {"capabilities": "/v1/capabilities", "task": "/v1/tasks",
                     "chat": "/v1/chat/completions"},
            "ndjson": {"command": "seatmux model-session", "version_optional": True},
            "python": {"module": "seatmux.sdk", "session": "ModelSession", "task": "run_task"},
            "orchestra": {"entry_point_group": "orchestra.backends", "entry_point": "seatmux",
                          "api_version": API_VERSION, "transport": "plugin"},
        },
        "commands": ["start", "tool_result", "cancel"],
        "events": ["ready", "text", "tool", "usage", "done", "error"],
        "ownership": {"accounts": "seatmux", "oauth": "official_cli",
                      "caller_tools": "caller", "native_process_isolation": "seatmux"},
        "replay": "never_after_native_start",
    }
