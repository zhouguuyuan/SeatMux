"""Optional cross-package acceptance requires explicit Orchestra source or installation in the same interpreter."""
import asyncio
import time
from types import SimpleNamespace

import pytest
from test_model_api import model_gateway as model_gateway

native = pytest.importorskip("orchestra.native_messages")
plugins = pytest.importorskip("orchestra.seatmux_plugin")
from orchestra.external_sub import ExternalSub  # noqa: E402


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", ["hello", "tools", "CRASH", "DENY"])
async def test_actual_orchestra_session_consumes_actual_sdk_acp_mcp(
    model_gateway, tmp_path, monkeypatch, prompt,
):
    _, home, _, _ = model_gateway
    # Synthetic ACP understands Orchestra history wrapping while retaining real ACP/MCP and separate subprocesses.
    executable = tmp_path / "fake-acp"
    source = executable.read_text()
    executable.write_text(source.replace(
        "raw.startswith('Continue the following structured')",
        "raw.startswith(('Continue the following structured', 'You are connected through SeatMux'))",
    ))
    monkeypatch.setattr(plugins, "_loaded", None)
    session = native.NativeSession(
        ExternalSub("/must-not-spawn-seatmux", str(home), timeout=5, transport="plugin"),
        SimpleNamespace(model="gemini-test"),
    )
    try:
        first = await session.start({
            "messages": [{"role": "user", "content": prompt}],
            "tools": [{"name": "Read", "input_schema": {"type": "object"}}],
        })
        assert first["type"] == "ready" and first["protocol_version"] == 1
        assert session.process is None and session.exit_code() is None
        while True:
            event = await asyncio.wait_for(session.event(time.monotonic() + 5), 6)
            if event["type"] == "tool":
                assert event["name"] == "Read"
                await session.send({"type": "tool_result", "id": event["id"], "content": "real-bridge"})
            if event["type"] in ("done", "error"):
                break
        await session.wait_runner(5)
        if prompt in ("CRASH", "DENY"):
            assert event["type"] == "error" and not session.completed(event)
            assert event["native_started"] is True
        else:
            assert event["type"] == "done" and session.completed(event)
            assert event["response"] == ("result:real-bridge" if prompt == "tools" else "done:hello")
        assert plugins.describe()["verified"] is True
    finally:
        await session.close()
