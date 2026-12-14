"""可选跨包验收：显式提供 Orchestra 源码或在同一解释器安装 Orchestra 后运行。"""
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
    # 合成 ACP 理解 Orchestra 原生历史封装；仍走真实 ACP/MCP 与独立子进程。
    executable = tmp_path / "fake-acp"
    source = executable.read_text()
    executable.write_text(source.replace(
        "raw.startswith('继续以下结构化')",
        "raw.startswith(('继续以下结构化', '你是通过 SeatMux'))",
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
