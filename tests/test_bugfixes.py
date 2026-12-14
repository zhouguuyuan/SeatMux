"""Regressions for permission interaction, MCP boundaries, and repeated cancellation."""

import asyncio
import json
import os
import sys

import pytest
from acp.schema import AgentMessageChunk, PermissionOption, TextContentBlock, ToolCall
from fastapi.testclient import TestClient

from seatmux import runtime
from seatmux.adapters.acp import _Client, execute_acp
from seatmux.adapters.native import parse_native_output
from seatmux.messages import ModelClient, ToolRelay
from seatmux.models import Account, RunRequest, RunResult, SeatMuxError
from seatmux.web import Jobs, create_app

OPTIONS = [PermissionOption(option_id="yes", name="Allow", kind="allow_once"),
           PermissionOption(option_id="no", name="Deny", kind="reject_once")]
CALL = ToolCall(tool_call_id="call", name="web_search", title="Search public documentation",
                kind="search", raw_input={"query": "ACP protocol"})


@pytest.mark.parametrize("subtype", ["error_max_turns", "error_during_execution", "unknown", None])
def test_claude_non_success_subtype_is_not_success(subtype):
    result = parse_native_output("claude", json.dumps({"type": "result", "subtype": subtype,
                                                      "is_error": False, "result": "partial"}), "one", None)
    assert result.status == "error" and result.error["code"] == "native_error"


def test_cli_tool_policy_is_explicit_and_schema_is_repeatable():
    from seatmux.cli import parser
    from seatmux.contract import build_schema
    root = parser()
    args = root.parse_args(["run", "--agent", "agy", "--allow-tool", "web_search", "--allow-tool", "read_file"])
    assert args.allow_tool == ["web_search", "read_file"]
    assert root.parse_args(["run", "--agent", "agy"]).allow_tool == []
    schema = build_schema(root)
    argument = next(a for a in schema["commands"]["run"]["arguments"] if a["name"] == "allow_tool")
    assert argument["type"] == "array" and argument["default"] == []


def test_http_task_tool_policy_is_explicit_and_scoped_to_acp(tmp_path, monkeypatch):
    import seatmux.gateway as gateway
    captured = []

    async def run(store, request, **kwargs):
        captured.append(request.allowed_tools)
        return RunResult(agent=request.agent, account="synthetic", status="success")

    monkeypatch.setattr(gateway, "run_request", run)
    with TestClient(create_app(tmp_path / "state", port=8765), base_url="http://127.0.0.1:8765") as client:
        data = {"prompt": "search", "cwd": str(tmp_path / "project"), "allowed_tools": ["web_search"]}
        (tmp_path / "project").mkdir()
        assert client.post("/v1/tasks", json=data).status_code == 200
        assert captured == [("web_search",)]
        assert client.post("/v1/tasks", json={**data, "agent": "cc"}).status_code == 400
        assert client.post("/v1/tasks", json={**data, "allowed_tools": [1]}).status_code == 400
        assert client.post("/v1/tasks", json={**data, "allowed_tools": [""]}).status_code == 400
        assert len(captured) == 1


async def test_permission_exact_tool_policy_and_explicit_rejection():
    client = _Client(allowed_tools=("web_search",))
    result = await client.request_permission("s", CALL, OPTIONS)
    assert result.outcome.option_id == "yes" and not client.permission_required
    result = await client.request_permission("s", ToolCall(tool_call_id="other", name="shell", title="Run"), OPTIONS)
    assert result.outcome.outcome == "cancelled" and client.permission_required
    for choice in ("no", "invented", "permanent"):
        async def handler(*args):
            return choice
        client = _Client(handler)
        options = [*OPTIONS, PermissionOption(option_id="permanent", name="Always", kind="allow_always")]
        result = await client.request_permission("s", CALL, options)
        assert result.outcome.outcome == "cancelled" and client.permission_required


async def test_concurrent_permissions_are_bound_to_job_and_consumed_once(tmp_path):
    jobs = Jobs(tmp_path)
    ready = asyncio.Queue()
    rows = []

    def operation(index):
        async def run(store):
            await ready.put(index)
            selected = await jobs.request_permission(rows[index]["id"], "s", CALL, OPTIONS)
            return {"status": "success", "selected": selected}
        return run

    try:
        rows.extend(jobs.start("run", operation(i)) for i in range(2))
        await asyncio.wait_for(asyncio.gather(ready.get(), ready.get()), 2)
        first, second = rows
        ident = first["permissions"][0]["id"]
        with pytest.raises(SeatMuxError, match="already handled"):
            jobs.resolve_permission(second["id"], ident, "yes")
        with pytest.raises(SeatMuxError, match="Choose only"):
            jobs.resolve_permission(first["id"], ident, "invented")
        jobs.resolve_permission(first["id"], ident, "yes")
        with pytest.raises(SeatMuxError):
            jobs.resolve_permission(first["id"], ident, "yes")
        await jobs.wait(first["id"])
        assert first["result"]["selected"] == "yes" and not first["permissions"]
        assert second["status"] == "running" and second["permissions"]
        await jobs.cancel(second["id"])
        assert not second["permissions"] and not jobs.permissions
    finally:
        await jobs.close()


def test_web_permission_route_continues_same_execution_and_preserves_denial(tmp_path, monkeypatch):
    import seatmux.web as web
    entered = []

    async def run(store, request, *, permission_handler, **kwargs):
        entered.append(request.prompt)
        client = _Client(permission_handler)
        await client.request_permission("session", CALL, OPTIONS)
        return RunResult(agent="antigravity", account="one",
                         status="error" if client.permission_required else "success",
                         error={"code": "permission_required", "message": "Denied"} if client.permission_required else None)

    monkeypatch.setattr(web, "run_request", run)
    with TestClient(create_app(tmp_path / "state", port=8765), base_url="http://127.0.0.1:8765") as client:
        for option, expected in (("yes", "success"), ("no", "error")):
            row = client.post("/api/runs", json={"agent": "agy", "prompt": "search", "cwd": str(tmp_path)}).json()["job"]
            key = row["id"]
            for _ in range(100):
                row = client.get(f"/api/jobs/{key}").json()["job"]
                if row.get("permissions"):
                    break
            ident = row["permissions"][0]["id"]
            assert client.post(f"/api/jobs/{key}/permissions/{ident}", json={"option_id": "invalid"}).status_code == 400
            assert client.post(f"/api/jobs/{key}/permissions/{ident}", json={"option_id": option}).status_code == 200
            for _ in range(100):
                row = client.get(f"/api/jobs/{key}").json()["job"]
                if row["status"] != "running":
                    break
            assert row["status"] == expected and not row["permissions"]
            assert client.post(f"/api/jobs/{key}/permissions/{ident}", json={"option_id": "yes"}).status_code == 409
    assert entered == ["search", "search"]


@pytest.mark.parametrize("message", [[], {}, {"jsonrpc": "2.0", "method": 3},
                                     {"jsonrpc": "2.0", "method": "tools/call", "params": []}])
async def test_malformed_mcp_is_rejected_without_unhandled_connection_error(message):
    async with ToolRelay([], lambda e: None) as relay:
        reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
        data = json.dumps(message).encode()
        writer.write((f"POST /mcp HTTP/1.1\r\nAuthorization: Bearer {relay.token}\r\nContent-Length: {len(data)}\r\n\r\n").encode() + data)
        await writer.drain()
        response = await asyncio.wait_for(reader.read(), 2)
        writer.close()
        await writer.wait_closed()
        assert response.startswith(b"HTTP/1.1 400")


async def test_model_stream_does_not_emit_over_limit_text(monkeypatch):
    import seatmux.adapters.acp as adapter
    monkeypatch.setattr(adapter, "MAX_TEXT_BYTES", 3)
    events = []
    client = ModelClient(events.append)
    await client.session_update("s", AgentMessageChunk(content=TextContentBlock(text="ab")))
    await client.session_update("s", AgentMessageChunk(content=TextContentBlock(text="cd")))
    await client.session_update("s", AgentMessageChunk(content=TextContentBlock(text="e")))
    assert events == [{"type": "text", "text": "ab"}]
    assert client.output_exceeded and client.text == ["ab"]


async def test_repeated_cancel_waits_for_native_cleanup(tmp_path, monkeypatch):
    original = runtime.terminate_process
    cleanup_entered, release = asyncio.Event(), asyncio.Event()
    processes = []

    async def delayed(process, *args, **kwargs):
        processes.append(process)
        cleanup_entered.set()
        await release.wait()
        return await original(process, *args, **kwargs)

    monkeypatch.setattr(runtime, "terminate_process", delayed)
    task = asyncio.create_task(runtime.run_process([sys.executable, "-c", "import time; time.sleep(60)"],
                                                  cwd=str(tmp_path), env=dict(os.environ)))
    try:
        # Cancel after stdout waiting begins, exercising cleanup rather than a startup race.
        async with asyncio.timeout(2):
            while not any(t.get_coro().__name__ == "read" for t in asyncio.all_tasks()):
                await asyncio.sleep(.001)
        task.cancel()
        await asyncio.wait_for(cleanup_entered.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert processes and processes[0].returncode is not None
        with pytest.raises(ProcessLookupError):
            os.kill(processes[0].pid, 0)
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for process in processes:
            await original(process)


async def test_acp_end_turn_does_not_hide_abnormal_exit(tmp_path):
    executable = tmp_path / "agent.py"
    executable.write_text('''import json, sys
for line in sys.stdin:
    r = json.loads(line)
    m = r.get('method')
    if m == 'initialize':
        result = {'protocolVersion':1,'agentCapabilities':{},'authMethods':[]}
    elif m == 'session/new':
        result = {'sessionId':'s'}
    elif m == 'session/prompt':
        result = {'stopReason':'end_turn'}
    else:
        continue
    print(json.dumps({'jsonrpc':'2.0','id':r['id'],'result':result}), flush=True)
    if m == 'session/prompt':
        sys.exit(7)
''')
    result = await execute_acp([sys.executable, str(executable)],
                              RunRequest("fixture", "hello", cwd=str(tmp_path)),
                              Account("one", "fixture"), dict(os.environ))
    assert result.status == "error" and result.native_exit_code == 7
    assert result.error["code"] == "process_cleanup_failed"
