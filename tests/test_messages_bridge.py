"""原生模型桥接不执行客户端工具；调用结果只能由持有者交回。"""
import asyncio
import json

import pytest

from seatmux.messages import ModelClient, ToolRelay


@pytest.mark.asyncio
async def test_only_registered_mcp_transport_is_allowed_not_business_tools():
    from acp.schema import PermissionOption, ToolCall
    client = ModelClient(lambda event: None)
    client.relay_tools = {"mcp_seatmux_t0"}
    options = [PermissionOption(option_id="once", name="仅一次", kind="allow_once")]
    result = await client.request_permission("s", ToolCall(tool_call_id="x", name="mcp_seatmux_t0", title="relay"), options)
    assert result.outcome.outcome == "selected"
    assert not client.permission_required
    result = await client.request_permission("s", ToolCall(tool_call_id="y", name="run_shell_command", title="native"), options)
    assert result.outcome.outcome != "selected"
    assert client.permission_required


@pytest.mark.asyncio
async def test_mcp_tool_roundtrip_preserves_name_arguments_and_error():
    events = []
    relay = ToolRelay([{"name": "Read", "description": "读文件", "input_schema": {"type": "object"}}], events.append)
    task = asyncio.create_task(relay.call("t0", {"path": "a"}))
    await asyncio.sleep(0)
    call = events[0]
    assert call["type"] == "tool"
    assert call["name"] == "Read" and call["input"] == {"path": "a"}
    relay.resolve({"id": call["id"], "content": "未授权", "is_error": True})
    assert await task == {"content": [{"type": "text", "text": "未授权"}], "isError": True}
    with pytest.raises(ValueError, match="未知"):
        relay.resolve({"id": call["id"], "content": "重复"})


@pytest.mark.asyncio
async def test_mcp_http_checks_token_and_returns_only_declared_tools():
    relay = ToolRelay([{"name": "Bash", "input_schema": {"type": "object"}}], lambda e: None)
    async with relay:
        async def post(token, method):
            reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
            data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method}).encode()
            writer.write((f"POST /mcp HTTP/1.1\r\nAuthorization: Bearer {token}\r\nContent-Length: {len(data)}\r\n\r\n").encode() + data)
            await writer.drain()
            response = await reader.read()
            writer.close()
            await writer.wait_closed()
            return response
        assert b"401" in await post("wrong", "tools/list")
        result = await post(relay.token, "tools/list")
        body = json.loads(result.split(b"\r\n\r\n", 1)[1])
        assert body["result"]["tools"][0]["name"] == "t0"
        assert len(body["result"]["tools"]) == 1
        assert body["result"]["tools"][0]["description"] == "Bash"


@pytest.mark.asyncio
async def test_unknown_tool_is_not_dispatched_and_close_cancels_waiters():
    relay = ToolRelay([{"name": "Read", "input_schema": {}}], lambda e: None)
    with pytest.raises(ValueError, match="未知"):
        await relay.call("shell", {})
    task = asyncio.create_task(relay.call("t0", {}))
    await asyncio.sleep(0)
    await relay.close()
    with pytest.raises(asyncio.CancelledError):
        await task
