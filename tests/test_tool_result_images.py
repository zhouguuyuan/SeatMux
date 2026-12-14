"""Convert caller image results to MCP content without fetching URLs or executing extra tools."""
import asyncio
import copy

import pytest

from seatmux.messages import ToolRelay

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j/k0AAAAASUVORK5CYII="


async def pending_call():
    events = asyncio.Queue()
    relay = ToolRelay([{"name": "screenshot", "input_schema": {"type": "object"}}], events.put_nowait)
    task = asyncio.create_task(relay.call("t0", {}))
    event = await asyncio.wait_for(events.get(), 1)
    return relay, task, event


@pytest.mark.asyncio
async def test_base64_image_result_converts_to_mcp_and_preserves_text_order_and_error():
    relay, task, event = await pending_call()
    blocks = [
        {"type": "text", "text": "Before screenshot"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}},
        {"type": "text", "text": "After screenshot"},
    ]
    original = copy.deepcopy(blocks)
    try:
        relay.resolve({"id": event["id"], "content": blocks, "is_error": True})
        result = await task
        assert result == {"content": [blocks[0], {"type": "image", "data": PNG, "mimeType": "image/png"}, blocks[2]],
                          "isError": True}
        assert blocks == original
    finally:
        await relay.close()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_existing_mcp_image_and_other_mcp_content_remain_unchanged():
    relay, task, event = await pending_call()
    blocks = [
        {"type": "image", "data": PNG, "mimeType": "image/png", "annotations": {"audience": ["assistant"]}},
        {"type": "resource_link", "uri": "file:///caller/image.png", "name": "image"},
    ]
    try:
        relay.resolve({"id": event["id"], "content": blocks})
        assert (await task)["content"] == blocks
    finally:
        await relay.close()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_image_result_is_normalized_on_the_actual_mcp_http_response():
    from test_tool_discovery import rpc

    events = asyncio.Queue()
    relay = ToolRelay([{"name": "screenshot", "input_schema": {"type": "object"}}], events.put_nowait)
    async with relay:
        task = asyncio.create_task(rpc(relay, "tools/call", {"name": "t0", "arguments": {}}))
        event = await asyncio.wait_for(events.get(), 1)
        relay.resolve({"id": event["id"], "content": [{"type": "image", "source": {
            "type": "base64", "media_type": "image/png", "data": PNG},
            "annotations": {"audience": ["assistant"]}}]})
        assert await asyncio.wait_for(task, 1) == {"content": [{"type": "image", "data": PNG,
            "mimeType": "image/png", "annotations": {"audience": ["assistant"]}}], "isError": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("source", [
    None,
    "not-an-object",
    {"type": "url", "url": "https://example.invalid/image.png"},
    {"type": "base64", "media_type": "image/png"},
    {"type": "base64", "media_type": "image/png", "data": 1},
    {"type": "base64", "media_type": "image/png", "data": ""},
    {"type": "base64", "data": PNG},
    {"type": "base64", "media_type": None, "data": PNG},
    {"type": "base64", "media_type": [], "data": PNG},
    {"type": "base64", "media_type": {}, "data": PNG},
    {"type": "base64", "media_type": "text/plain", "data": PNG},
])
async def test_invalid_image_source_fails_without_completing_or_dispatching_another_call(source):
    relay, task, event = await pending_call()
    try:
        with pytest.raises(ValueError, match="Image"):
            relay.resolve({"id": event["id"], "content": [{"type": "image", "source": source}]})
        assert not task.done()
        relay.resolve({"id": event["id"], "content": "Caller could not provide a valid image", "is_error": True})
        assert (await task)["isError"] is True
    finally:
        await relay.close()
        await asyncio.gather(task, return_exceptions=True)
