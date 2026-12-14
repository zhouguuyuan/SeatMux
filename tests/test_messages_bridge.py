"""Native model bridging never executes client tools; only the owner may return results."""
import asyncio
import json
import sys

import pytest

from seatmux.messages import ModelClient, ToolRelay


@pytest.mark.asyncio
async def test_only_registered_mcp_transport_is_allowed_not_business_tools():
    from acp.schema import PermissionOption, ToolCall
    client = ModelClient(lambda event: None)
    client.relay_tools = {"mcp_seatmux_t0"}
    options = [PermissionOption(option_id="once", name="Allow once", kind="allow_once")]
    result = await client.request_permission("s", ToolCall(tool_call_id="x", name="mcp_seatmux_t0", title="relay"), options)
    assert result.outcome.outcome == "selected"
    assert not client.permission_required
    result = await client.request_permission("s", ToolCall(tool_call_id="y", name="run_shell_command", title="native"), options)
    assert result.outcome.outcome != "selected"
    assert client.permission_required


@pytest.mark.asyncio
async def test_denied_native_tool_diagnostic_omits_command_title_and_arguments():
    from acp.schema import PermissionOption, ToolCall

    secret = "synthetic-secret-must-not-be-echoed"
    client = ModelClient(lambda event: None)
    result = await client.request_permission("s", ToolCall(tool_call_id="x", name="run_command", kind="execute",
        title=f"curl --password {secret}", raw_input={"command": f"curl --password {secret}"}),
        [PermissionOption(option_id="once", name="Allow once", kind="allow_once")])
    assert result.outcome.outcome != "selected" and client.permission_required
    assert client.denied_tool == {"name": "run_command", "kind": "execute"}
    assert secret not in json.dumps(client.denied_tool)


@pytest.mark.asyncio
async def test_mcp_tool_roundtrip_preserves_name_arguments_and_error():
    events = []
    relay = ToolRelay([{"name": "Read", "description": "Read a file", "input_schema": {"type": "object"}}], events.append)
    task = asyncio.create_task(relay.call("t0", {"path": "a"}))
    await asyncio.sleep(0)
    call = events[0]
    assert call["type"] == "tool"
    assert call["name"] == "Read" and call["input"] == {"path": "a"}
    relay.resolve({"id": call["id"], "content": "Not authorized", "is_error": True})
    assert await task == {"content": [{"type": "text", "text": "Not authorized"}], "isError": True}
    with pytest.raises(ValueError, match="Unknown"):
        relay.resolve({"id": call["id"], "content": "Duplicate"})


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_id", [[], {}, None, "", 1, True])
async def test_bad_result_id_does_not_complete_or_replace_pending_call(bad_id):
    events = []
    relay = ToolRelay([{"name": "Read", "input_schema": {"type": "object"}}], events.append)
    task = asyncio.create_task(relay.call("t0", {}))
    await asyncio.sleep(0)
    try:
        with pytest.raises(ValueError):
            relay.resolve({"id": bad_id, "content": "bad"})
        assert not task.done() and len(events) == 1
        relay.resolve({"id": events[0]["id"], "content": "corrected"})
        assert await task == {"content": [{"type": "text", "text": "corrected"}], "isError": False}
    finally:
        await relay.close()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [None, [], 1, "start", {"type": "start"},
    {"type": "start", "prompt": "x"}, {"type": "start", "prompt": [], "model": "gemini-test"},
    {"type": "start", "prompt": "x", "model": []}])
async def test_model_session_bad_start_returns_structured_error(tmp_path, initial):
    process = await asyncio.create_subprocess_exec(sys.executable, "-m", "seatmux", "--home", str(tmp_path / "state"),
        "model-session", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate((json.dumps(initial) + "\n").encode()), 10)
        assert process.returncode == 1
        events = [json.loads(line) for line in stdout.splitlines()]
        assert len(events) == 1
        assert events[0]["type"] == "error" and events[0]["status"] == "error"
        expected_code = "model_required" if isinstance(initial, dict) and isinstance(initial.get("prompt"), str) else "model_bridge_failed"
        assert events[0]["error"]["code"] == expected_code
        assert events[0].get("native_started") is not True
        assert b"Traceback" not in stderr
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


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
        assert {tool["name"] for tool in body["result"]["tools"]} == {"t0", "tool_catalog", "tool_dispatch"}
        assert body["result"]["tools"][0]["description"] == "Bash"


@pytest.mark.asyncio
async def test_unknown_tool_is_not_dispatched_and_close_cancels_waiters():
    relay = ToolRelay([{"name": "Read", "input_schema": {}}], lambda e: None)
    with pytest.raises(ValueError, match="Unknown"):
        await relay.call("shell", {})
    task = asyncio.create_task(relay.call("t0", {}))
    await asyncio.sleep(0)
    await relay.close()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "title", "raw_input", "allowed"),
    [
        # Positive cases: legacy direct names and agy 1.5.26 lazy wrappers with empty or nonempty arguments
        pytest.param("mcp_seatmux_t0", "relay", None, True, id="direct_registered"),
        pytest.param(
            "call_mcp_tool",
            "Call tool",
            {"ServerName": "seatmux", "ToolName": "t0", "Arguments": {}},
            True,
            id="lazy_empty_args",
        ),
        pytest.param(
            "call_mcp_tool",
            "Call tool",
            {"ServerName": "seatmux", "ToolName": "t0", "Arguments": {"path": "a", "limit": 1}},
            True,
            id="lazy_nonempty_args",
        ),
        # Negative cases: other servers, unknown tools, missing or invalid raw_input
        pytest.param(
            "call_mcp_tool",
            "relay",
            {"ServerName": "other", "ToolName": "t0", "Arguments": {}},
            False,
            id="lazy_other_server",
        ),
        pytest.param(
            "call_mcp_tool",
            "relay",
            {"ServerName": "seatmux", "ToolName": "t1", "Arguments": {}},
            False,
            id="lazy_unknown_tool",
        ),
        pytest.param("call_mcp_tool", "relay", None, False, id="lazy_no_raw_input"),
        pytest.param("call_mcp_tool", "relay", "seatmux", False, id="lazy_non_dict_str"),
        pytest.param("call_mcp_tool", "relay", ["seatmux", "t0", {}], False, id="lazy_non_dict_list"),
        pytest.param(
            "call_mcp_tool",
            "relay",
            {"ServerName": "seatmux", "ToolName": "t0"},
            False,
            id="lazy_missing_key",
        ),
        pytest.param(
            "call_mcp_tool",
            "relay",
            {"ServerName": "seatmux", "ToolName": "t0", "Arguments": {}, "Extra": 1},
            False,
            id="lazy_extra_key",
        ),
        # Negative cases: wrong case, invalid field types, forged titles, native commands
        pytest.param(
            "call_mcp_tool",
            "relay",
            {"serverName": "seatmux", "ToolName": "t0", "Arguments": {}},
            False,
            id="lazy_wrong_key_case",
        ),
        pytest.param(
            "call_mcp_tool",
            "relay",
            {"ServerName": "SeatMux", "ToolName": "t0", "Arguments": {}},
            False,
            id="lazy_wrong_server_case",
        ),
        pytest.param(
            "call_mcp_tool",
            "relay",
            {"ServerName": "seatmux", "ToolName": "T0", "Arguments": {}},
            False,
            id="lazy_wrong_tool_case",
        ),
        pytest.param(
            "Call_Mcp_Tool",
            "relay",
            {"ServerName": "seatmux", "ToolName": "t0", "Arguments": {}},
            False,
            id="lazy_wrong_wrapper_case",
        ),
        pytest.param(
            "call_mcp_tool",
            "relay",
            {"ServerName": "seatmux", "ToolName": 0, "Arguments": {}},
            False,
            id="lazy_wrong_tool_type",
        ),
        pytest.param(
            "call_mcp_tool",
            "relay",
            {"ServerName": "seatmux", "ToolName": "t0", "Arguments": None},
            False,
            id="lazy_wrong_arguments_none",
        ),
        pytest.param(
            "call_mcp_tool",
            "relay",
            {"ServerName": "seatmux", "ToolName": "t0", "Arguments": []},
            False,
            id="lazy_wrong_arguments_list",
        ),
        pytest.param("call_mcp_tool", "mcp_seatmux_t0", None, False, id="forged_title_lazy"),
        pytest.param(
            "other_tool",
            "mcp_seatmux_t0",
            {"ServerName": "seatmux", "ToolName": "t0", "Arguments": {}},
            False,
            id="forged_title_other_tool",
        ),
        pytest.param("shell", "Run command", {"command": "ls"}, False, id="native_shell"),
    ],
)
async def test_lazy_mcp_permission_mapping(name, title, raw_input, allowed):
    from acp.schema import PermissionOption, ToolCall

    events = []
    client = ModelClient(events.append)
    client.relay_tools = {"mcp_seatmux_t0"}
    # Offer allow_always/allow_once/reject_once; select only allow_once on a match
    options = [
        PermissionOption(option_id="always", name="Always allow", kind="allow_always"),
        PermissionOption(option_id="once", name="Allow once", kind="allow_once"),
        PermissionOption(option_id="reject", name="Deny", kind="reject_once"),
    ]
    tool_call = ToolCall(tool_call_id="tc-1", name=name, title=title, raw_input=raw_input)
    result = await client.request_permission("s", tool_call, options)
    if allowed:
        assert result.outcome.outcome == "selected"
        assert result.outcome.option_id == "once"
        assert not client.permission_required
    else:
        assert result.outcome.outcome != "selected"
        assert client.permission_required
    # Permission selection must not emit or execute client business tools
    assert events == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "raw_input"),
    [
        pytest.param("mcp_seatmux_t0", None, id="direct_without_allow_once"),
        pytest.param(
            "call_mcp_tool",
            {"ServerName": "seatmux", "ToolName": "t0", "Arguments": {}},
            id="lazy_without_allow_once",
        ),
    ],
)
async def test_registered_mcp_denied_when_allow_once_missing(name, raw_input):
    from acp.schema import PermissionOption, ToolCall

    events = []
    client = ModelClient(events.append)
    client.relay_tools = {"mcp_seatmux_t0"}
    # Continue to deny when only allow_always and reject_once exist without allow_once
    options = [
        PermissionOption(option_id="always", name="Always allow", kind="allow_always"),
        PermissionOption(option_id="reject", name="Deny", kind="reject_once"),
    ]
    tool_call = ToolCall(tool_call_id="tc-no-once", name=name, title="relay", raw_input=raw_input)
    result = await client.request_permission("s", tool_call, options)
    assert result.outcome.outcome != "selected"
    assert client.permission_required
    assert events == []


@pytest.mark.asyncio
async def test_lazy_permission_does_not_execute_tool_and_relay_waits_for_result():
    from acp.schema import PermissionOption, ToolCall

    events = []
    relay = ToolRelay([{"name": "Read", "description": "Read a file", "input_schema": {"type": "object"}}], events.append)
    client = ModelClient(events.append)
    client.relay_tools = {"mcp_seatmux_" + name for name in relay.tools}
    options = [PermissionOption(option_id="once", name="Allow once", kind="allow_once")]
    tool_call = ToolCall(
        tool_call_id="tc-lazy-relay",
        name="call_mcp_tool",
        title="Call tool",
        raw_input={"ServerName": "seatmux", "ToolName": "t0", "Arguments": {"path": "a"}},
    )
    result = await client.request_permission("s", tool_call, options)
    assert result.outcome.outcome == "selected"
    assert result.outcome.option_id == "once"
    # Permission approval alone must not trigger a tool event
    assert events == []

    # Actual relay calls must still wait for the caller tool_result
    task = asyncio.create_task(relay.call("t0", {"path": "a"}))
    await asyncio.sleep(0)
    assert len(events) == 1
    assert events[0]["type"] == "tool" and events[0]["name"] == "Read"
    assert not task.done()
    relay.resolve({"id": events[0]["id"], "content": "ok"})
    assert await task == {"content": [{"type": "text", "text": "ok"}], "isError": False}
