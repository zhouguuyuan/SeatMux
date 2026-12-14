"""Public object protocol and legacy executor interoperability through real ACP/MCP without real accounts."""
import asyncio
import json

import pytest
from test_model_api import model_gateway as model_gateway

from seatmux import sdk
from seatmux.models import RunRequest, RunResult, SeatMuxError
from seatmux.protocol import capabilities, validate_version
from seatmux.store import Store


def start(prompt="hello", **extra):
    return {"type": "start", "protocol_version": 1, "model": "gemini-test",
            "prompt": prompt, "timeout": 3, **extra}


def test_capability_discovery_is_static_and_sdk_construction_does_not_create_state(tmp_path):
    home = tmp_path / "not-created"
    session = sdk.ModelSession(home=home)
    assert not home.exists() and not session.completion_success
    info = capabilities()
    assert info["protocol_version"] == 1
    assert info["transports"]["orchestra"]["entry_point_group"] == "orchestra.backends"


@pytest.mark.parametrize("version", [0, 2, "1", True, None])
@pytest.mark.asyncio
async def test_unsupported_version_is_rejected_before_state_or_native_start(tmp_path, version):
    home = tmp_path / "not-created"
    async with sdk.ModelSession(home=home) as session:
        with pytest.raises(SeatMuxError) as error:
            await session.send(start(protocol_version=version))
        assert error.value.code == "unsupported_protocol_version"
    assert not home.exists()


def test_omitted_ndjson_version_is_backward_compatible():
    validate_version({"type": "start"})


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", ["hello", "tools"])
async def test_sdk_uses_actual_acp_and_mcp_without_seatmux_wrapper(model_gateway, monkeypatch, prompt):
    _, home, _, _ = model_gateway
    spawned = []
    original = asyncio.create_subprocess_exec

    async def spawn(*argv, **kwargs):
        spawned.append(argv)
        return await original(*argv, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    types = []
    async with sdk.ModelSession(home=home) as session:
        await session.send(start(prompt, tools=[{"name": "Read", "input_schema": {"type": "object"}}]))
        while event := await asyncio.wait_for(session.receive(), 5):
            types.append(event["type"])
            if event["type"] == "ready":
                assert event["protocol_version"] == 1 and event["auth_method"] == "oauth-personal"
            if event["type"] == "tool":
                assert event["name"] == "Read"
                await session.send({"type": "tool_result", "id": event["id"], "content": "from-caller"})
            if event["type"] in ("done", "error"):
                terminal = event
        await session.wait()
        assert session.completion_success
    assert terminal["type"] == "done" and terminal["status"] == "success"
    assert terminal["stop_reason"] == "end_turn" and terminal["protocol"] == "acp"
    assert (terminal["native_exit_code"], terminal["process_cleanup"]) in [(0, "exited"), (-15, "terminated")]
    assert terminal["response"] == ("result:from-caller" if prompt == "tools" else "done:hello")
    assert len(spawned) == 1 and str(spawned[0][0]).endswith("fake-acp")
    assert types[0] == "ready" and types[-1] == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", ["DENY", "CRASH", "STREAM_ERROR"])
async def test_sdk_failures_preserve_native_failure_and_cleanup(model_gateway, prompt):
    _, home, _, _ = model_gateway
    async with sdk.ModelSession(home=home) as session:
        await session.send(start(prompt))
        events = []
        while event := await asyncio.wait_for(session.receive(), 5):
            events.append(event)
        await session.wait()
        assert not session.completion_success
    assert events[-1]["type"] == "error"
    assert events[-1]["native_started"] is True
    assert not any(event["type"] == "done" for event in events)
    store = Store(home)
    try:
        assert not store.inflight()
    finally:
        store.close()


@pytest.mark.asyncio
async def test_immediate_cancel_has_terminal_and_does_not_hang(model_gateway):
    _, home, _, _ = model_gateway
    session = sdk.ModelSession(home=home)
    await session.send(start("WAIT"))
    await session.send({"type": "cancel"})
    await asyncio.wait_for(session.wait(), 5)
    events = []
    while event := await session.receive():
        events.append(event)
    assert events[-1]["error"]["code"] == "cancelled" and not session.completion_success
    await session.close()
    await session.close()


@pytest.mark.asyncio
async def test_bounded_event_queue_stops_slow_consumer_without_losing_terminal(tmp_path, monkeypatch):
    cleaned = asyncio.Event()

    async def produce(store, initial, reader, emit, **kwargs):
        try:
            for _ in range(100):
                emit({"type": "text", "text": "x"})
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    monkeypatch.setattr(sdk, "execute_model", produce)
    session = sdk.ModelSession(home=tmp_path / "state", max_pending_events=2)
    await session.send(start())
    await session.wait()
    events = []
    while event := await session.receive():
        events.append(event)
    assert len(events) == 3 and events[-1]["error"]["code"] == "slow_consumer"
    assert cleaned.is_set() and not session.completion_success
    await session.close()


@pytest.mark.asyncio
async def test_command_queue_backpressure_does_not_silently_drop_results(tmp_path, monkeypatch):
    async def idle(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(sdk, "execute_model", idle)
    async with sdk.ModelSession(home=tmp_path / "state", max_pending_commands=1) as session:
        await session.send(start())
        await session.send({"type": "tool_result", "id": "one"})
        with pytest.raises(SeatMuxError) as error:
            await session.send({"type": "tool_result", "id": "two"})
        assert error.value.code == "command_queue_full"
        assert session._commands.qsize() == 1


@pytest.mark.asyncio
async def test_repeated_close_cancellation_waits_for_cleanup(tmp_path, monkeypatch):
    in_cleanup, release = asyncio.Event(), asyncio.Event()

    async def model(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            in_cleanup.set()
            await release.wait()

    monkeypatch.setattr(sdk, "execute_model", model)
    session = sdk.ModelSession(home=tmp_path / "state")
    await session.send(start())
    closing = asyncio.create_task(session.close())
    await in_cleanup.wait()
    closing.cancel()
    await asyncio.sleep(0)
    closing.cancel()
    assert not closing.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    await session.close()
    assert session._runner.done() and not session.completion_success


@pytest.mark.asyncio
async def test_run_task_reuses_gateway_pipeline_and_closes_own_store(tmp_path, monkeypatch):
    observed = {}

    async def run(store, request, **kwargs):
        observed.update(home=store.home, gateway=kwargs["gateway"], request=request)
        return RunResult(agent="codex", account="one", status="success")

    monkeypatch.setattr(sdk, "run_request", run)
    request = RunRequest("codex", "task", cwd=str(tmp_path))
    result = await sdk.run_task(request, home=tmp_path / "state")
    assert result.status == "success" and observed["gateway"]
    assert observed["request"] is request


@pytest.mark.asyncio
async def test_sdk_error_diagnostics_are_redacted_without_global_output(tmp_path, monkeypatch, capsys):
    async def fail(store, initial, reader, emit, **kwargs):
        kwargs["diagnostic_sink"]("access_token=private-token rejected")
        error = SeatMuxError("auth_required", "Official sign-in required")
        error.native_started = False
        raise error

    monkeypatch.setattr(sdk, "execute_model", fail)
    async with sdk.ModelSession(home=tmp_path / "state") as session:
        await session.send(start())
        terminal = await session.receive()
        await session.wait()
        assert terminal["native_started"] is False
        assert terminal["error"]["code"] == "auth_required"
        assert "private-token" not in json.dumps(terminal)
        assert "[REDACTED]" in terminal["error"]["diagnostic"]
        assert not session.completion_success
    assert capsys.readouterr() == ("", "")


def test_http_capabilities_match_python_discovery(model_gateway):
    client, _, _, _ = model_gateway
    response = client.get("/v1/capabilities")
    assert response.status_code == 200 and response.json() == capabilities()
    assert "private" not in json.dumps(response.json())
