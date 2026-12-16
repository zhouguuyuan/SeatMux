"""Discover lazy MCP tools without native file access; business calls remain caller-executed."""
import asyncio
import copy
import json

import pytest
from acp.schema import PermissionOption, ToolCall

from seatmux.messages import CATALOG_TOOL, DISPATCH_TOOL, ModelClient, ToolRelay

TOOLS = [
    {"name": "Read", "description": "Read caller-owned files", "input_schema": {
        "type": "object", "properties": {"file_path": {"type": "string"}},
        "required": ["file_path"]}},
    {"name": "Bash", "description": "Run caller-owned commands", "input_schema": {
        "type": "object", "properties": {"command": {"type": "string"}}}},
]


async def rpc(relay, method, params=None):
    reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
    data = json.dumps({"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}}).encode()
    writer.write((f"POST /mcp HTTP/1.1\r\nAuthorization: Bearer {relay.token}\r\n"
                  f"Content-Length: {len(data)}\r\n\r\n").encode() + data)
    await writer.drain()
    response = await reader.read()
    writer.close()
    await writer.wait_closed()
    status, body = response.split(b"\r\n\r\n", 1)
    assert b"200" in status
    value = json.loads(body)
    assert value["id"] == 7
    return value["result"]


INVALID_CATALOGS = [
    None, {}, "Read", [None], ["Read"], [{}], [{"name": ""}], [{"name": []}],
    [{"name": "Read"}, {"name": "Read", "input_schema": {"type": "object"}}],
    [{"name": "Read", "input_schema": None}], [{"name": "Read", "input_schema": []}],
    [{"name": "Read", "description": {}}],
]


@pytest.mark.parametrize("tools", INVALID_CATALOGS)
def test_invalid_tool_catalog_is_rejected_without_emitting_or_opening_server(tools):
    with pytest.raises(ValueError, match="Tool"):
        ToolRelay(tools, lambda event: pytest.fail("Invalid catalogs must not emit events"))


@pytest.mark.asyncio
@pytest.mark.parametrize("tools", INVALID_CATALOGS)
async def test_invalid_tool_catalog_fails_before_account_reservation_or_native_spawn(monkeypatch, tools):
    from seatmux import messages

    async def forbidden(*args, **kwargs):
        pytest.fail("Invalid tool catalogs must not acquire an account or start native processes")

    monkeypatch.setattr(messages, "reserve_request", forbidden)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden)
    with pytest.raises(ValueError, match="Tool"):
        await messages.execute_model(None, {"model": "gemini-test", "prompt": "test", "tools": tools},
            asyncio.StreamReader(), lambda event: pytest.fail("Invalid catalogs must not emit events"))


def test_optional_tool_metadata_defaults_are_preserved_without_mutating_catalog():
    tools = [{"name": "Read"}, {"name": "ToolSearch", "defer_loading": True, "input_schema": {}}]
    original = copy.deepcopy(tools)
    relay = ToolRelay(tools, lambda event: pytest.fail("Constructing a catalog must not emit events"))
    definitions = relay.definitions()
    assert definitions[0]["inputSchema"] == {"type": "object"}
    assert definitions[0]["description"] == "Read"
    assert definitions[1]["inputSchema"] == {}
    assert tools == original
    assert relay.server is None and relay.pending == {}


@pytest.mark.asyncio
async def test_only_small_discovery_and_dispatch_schemas_are_eager():
    relay = ToolRelay(TOOLS, lambda e: None)
    async with relay:
        definitions = (await rpc(relay, "tools/list"))["tools"]
        eager = [t for t in definitions if t.get("_meta", {}).get("antigravity/alwaysLoad")]
        assert {t["name"] for t in eager} == {CATALOG_TOOL, DISPATCH_TOOL}
        assert "t0=Read" in eager[0]["description"]
        assert "t1=Bash" in eager[0]["description"]
        assert "file_path" not in json.dumps(eager)
        assert definitions[0]["inputSchema"] == TOOLS[0]["input_schema"]
        assert relay.registered_names == {"t0", "t1", CATALOG_TOOL, DISPATCH_TOOL}


@pytest.mark.asyncio
async def test_catalog_discovery_needs_no_caller_tool_or_filesystem_access():
    events = []
    relay = ToolRelay(TOOLS, events.append)
    async with relay:
        result = await rpc(relay, "tools/call", {"name": CATALOG_TOOL})
        summary = json.loads(result["content"][0]["text"])["tools"]
        assert [t["name"] for t in summary] == ["Read", "Bash"]
        assert all("input_schema" not in t for t in summary)
        result = await rpc(relay, "tools/call", {"name": CATALOG_TOOL, "arguments": {"names": ["Read"]}})
        assert json.loads(result["content"][0]["text"])["tools"] == [TOOLS[0]]
        assert events == [] and relay.pending == {}


@pytest.mark.asyncio
async def test_large_catalog_single_lookup_returns_only_selected_compact_schema():
    tools = [{**TOOLS[0], 'name': f'Lookup_{i}'} for i in range(128)]
    relay = ToolRelay(tools, lambda event: pytest.fail('目录查询不得执行工具'))
    result = await relay.call(CATALOG_TOOL, {'names': ['Lookup_70', 'Lookup_70']})
    text = result['content'][0]['text']
    expected = {'tools': [tools[70]]}
    assert json.loads(text) == expected
    assert len(text) < len(json.dumps(expected, ensure_ascii=False))


@pytest.mark.asyncio
async def test_catalog_selection_keeps_declaration_order_and_original_names():
    tools = copy.deepcopy(TOOLS)
    relay = ToolRelay(tools, lambda event: pytest.fail("查询不得执行工具"))
    tools[0]["name"] = "renamed"
    result = await relay.call(CATALOG_TOOL, {"names": ["Bash", "Read", "Bash"]})
    assert json.loads(result["content"][0]["text"])["tools"] == TOOLS
    with pytest.raises(ValueError, match="Unknown tool or invalid arguments"):
        await relay.call(DISPATCH_TOOL, {"name": "renamed", "arguments": {}})


@pytest.mark.asyncio
async def test_dispatch_preserves_original_tool_identity_and_waits_for_caller():
    events = asyncio.Queue()
    relay = ToolRelay(TOOLS, events.put_nowait)
    async with relay:
        task = asyncio.create_task(rpc(relay, "tools/call", {"name": DISPATCH_TOOL, "arguments": {
            "name": "Read", "arguments": {"file_path": "/caller/project/file"}}}))
        event = await asyncio.wait_for(events.get(), 1)
        assert event["name"] == "Read"
        assert event["input"] == {"file_path": "/caller/project/file"}
        assert not task.done()
        relay.resolve({"id": event["id"], "content": "User denied", "is_error": True})
        assert await asyncio.wait_for(task, 1) == {
            "content": [{"type": "text", "text": "User denied"}], "isError": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("name,arguments", [
    (CATALOG_TOOL, {"names": ["Unknown"]}),
    (CATALOG_TOOL, {"names": "Read"}),
    (CATALOG_TOOL, {"names": [{}]}),
    (CATALOG_TOOL, {"names": [], "path": "/etc/passwd"}),
    (DISPATCH_TOOL, {"name": "Unknown", "arguments": {}}),
    (DISPATCH_TOOL, {"name": {}, "arguments": {}}),
    (DISPATCH_TOOL, {"name": "Read", "arguments": []}),
    (DISPATCH_TOOL, {"name": "Read", "arguments": {}, "extra": True}),
    (DISPATCH_TOOL, {"name": "Read"}),
    ("unknown", {}),
    ([], {}),
])
async def test_bad_calls_return_recoverable_mcp_errors_without_dispatch(name, arguments):
    events = []
    relay = ToolRelay(TOOLS, events.append)
    async with relay:
        result = await rpc(relay, "tools/call", {"name": name, "arguments": arguments})
        assert result["isError"] is True and "tool_catalog" in result["content"][0]["text"]
        assert events == [] and relay.pending == {}
        # The same relay can continue discovery without replay or expanded permissions.
        assert (await rpc(relay, "tools/list"))["tools"]


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapper", [False, True])
@pytest.mark.parametrize("name", [CATALOG_TOOL, DISPATCH_TOOL])
async def test_transport_allows_discovery_but_still_denies_native_tools(wrapper, name):
    relay = ToolRelay(TOOLS, lambda e: None)
    client = ModelClient(lambda e: None)
    client.relay_tools = {"mcp_seatmux_" + n for n in relay.registered_names}
    options = [PermissionOption(option_id="once", name="Allow once", kind="allow_once")]
    call = ToolCall(tool_call_id="x", title="transport", name="call_mcp_tool" if wrapper else "mcp_seatmux_" + name,
                    raw_input={"ServerName": "seatmux", "ToolName": name, "Arguments": {}} if wrapper else None)
    assert (await client.request_permission("s", call, options)).outcome.outcome == "selected"
    assert not client.permission_required
    native = ToolCall(tool_call_id="y", title="native", name="view_file", raw_input={"AbsolutePath": "/etc/passwd"})
    assert (await client.request_permission("s", native, options)).outcome.outcome != "selected"
    assert client.permission_required


@pytest.mark.asyncio
async def test_tool_search_reference_expands_declared_schema_to_mcp_text():
    events = []
    relay = ToolRelay([{"name": "ToolSearch", "input_schema": {"type": "object"}}, *TOOLS], events.append)
    task = asyncio.create_task(relay.call("t0", {"query": "Read"}))
    await asyncio.sleep(0)
    blocks = [{"type": "text", "text": "Found tool"}, {"type": "tool_reference", "tool_name": "Read"}]
    relay.resolve({"id": events[0]["id"], "content": blocks})
    result = await task
    assert result["content"][0] == blocks[0]
    assert result["content"][1]["type"] == "text"
    definition = json.loads(result["content"][1]["text"])
    assert definition["name"] == "Read"
    assert definition["input_schema"] == TOOLS[0]["input_schema"]
    assert definition["mcp_tool"] == "t1"
    assert definition["dispatch_tool"] == DISPATCH_TOOL
    assert blocks[1]["type"] == "tool_reference"  # Do not rewrite caller history
    assert not result["isError"]
    assert len(events) == 1 and not relay.pending


@pytest.mark.asyncio
@pytest.mark.parametrize("reference", [
    {"type": "tool_reference", "tool_name": "Unknown"},
    {"type": "tool_reference", "tool_name": []},
    {"type": "tool_reference"},
])
async def test_unknown_references_cannot_register_tools_and_leave_result_retryable(reference):
    events = []
    relay = ToolRelay(TOOLS, events.append)
    task = asyncio.create_task(relay.call("t0", {}))
    await asyncio.sleep(0)
    try:
        with pytest.raises(ValueError, match="Tool reference"):
            relay.resolve({"id": events[0]["id"], "content": [reference]})
        assert not task.done()
        assert relay.registered_names == {"t0", "t1", CATALOG_TOOL, DISPATCH_TOOL}
        relay.resolve({"id": events[0]["id"], "content": "Tool discovery failed", "is_error": True})
        assert (await task)["isError"] is True
    finally:
        await relay.close()
        await asyncio.gather(task, return_exceptions=True)


def test_empty_tools_do_not_create_discovery_or_dispatch_capabilities():
    relay = ToolRelay([], lambda e: None)
    assert relay.definitions() == []
    assert relay.registered_names == set()


@pytest.mark.asyncio
async def test_multiple_tool_references_and_text_preserve_order_schemas_error_and_input():
    events = []
    relay = ToolRelay([{"name": "ToolSearch", "input_schema": {"type": "object"}}, *TOOLS], events.append)
    task = asyncio.create_task(relay.call("t0", {"query": "Read Bash"}))
    await asyncio.sleep(0)
    blocks = [
        {"type": "text", "text": "Before"},
        {"type": "tool_reference", "tool_name": "Bash"},
        {"type": "text", "text": "Middle"},
        {"type": "tool_reference", "tool_name": "Read"},
        {"type": "text", "text": "After"},
    ]
    snapshot = copy.deepcopy(blocks)
    relay.resolve({"id": events[0]["id"], "content": blocks, "is_error": True})
    result = await task
    assert result["isError"] is True
    assert len(result["content"]) == 5
    assert result["content"][0] == snapshot[0]
    assert result["content"][2] == snapshot[2]
    assert result["content"][4] == snapshot[4]
    assert result["content"][1]["type"] == "text"
    assert json.loads(result["content"][1]["text"]) == {
        "name": "Bash",
        "description": "Run caller-owned commands",
        "input_schema": TOOLS[1]["input_schema"],
        "mcp_tool": "t2",
        "dispatch_tool": DISPATCH_TOOL,
    }
    assert result["content"][3]["type"] == "text"
    assert json.loads(result["content"][3]["text"]) == {
        "name": "Read",
        "description": "Read caller-owned files",
        "input_schema": TOOLS[0]["input_schema"],
        "mcp_tool": "t1",
        "dispatch_tool": DISPATCH_TOOL,
    }
    assert blocks == snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize("target_name", [CATALOG_TOOL, DISPATCH_TOOL])
async def test_caller_tools_named_like_relay_entries_dispatch_without_conflict(target_name):
    caller_tools = [
        {"name": CATALOG_TOOL, "description": "Caller catalog",
         "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}}},
        {"name": DISPATCH_TOOL, "description": "Caller dispatch",
         "input_schema": {"type": "object", "properties": {"x": {"type": "integer"}}}},
    ]
    events = asyncio.Queue()
    relay = ToolRelay(caller_tools, events.put_nowait)
    async with relay:
        catalog = await rpc(relay, "tools/call", {"name": CATALOG_TOOL, "arguments": {"names": [target_name]}})
        expected_tool = next(t for t in caller_tools if t["name"] == target_name)
        assert json.loads(catalog["content"][0]["text"])["tools"] == [expected_tool]

        task = asyncio.create_task(rpc(relay, "tools/call", {
            "name": DISPATCH_TOOL, "arguments": {"name": target_name, "arguments": {"arg": 1}}}))
        event = await asyncio.wait_for(events.get(), 1)
        assert event["name"] == target_name
        assert event["input"] == {"arg": 1}
        relay.resolve({"id": event["id"], "content": f"ok:{target_name}"})
        assert await asyncio.wait_for(task, 1) == {
            "content": [{"type": "text", "text": f"ok:{target_name}"}], "isError": False}
