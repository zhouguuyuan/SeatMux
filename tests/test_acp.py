from __future__ import annotations

import asyncio
import os
import stat
import sys
from pathlib import Path

import pytest

from seatmux.adapters.acp import execute_acp
from seatmux.models import Account, RunRequest

FAKE_AGENT = r"""#!/usr/bin/env python3
import json
import os
import sys
import time

mode = os.environ.get("FAKE_ACP_MODE", "normal")
model_supported = os.environ.get("FAKE_ACP_MODEL", "good")


def send(value):
    sys.stdout.write(json.dumps(value, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def result(request_id, value):
    send({"jsonrpc": "2.0", "id": request_id, "result": value})


def error(request_id, message):
    send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": message}})

for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}
    if method == "initialize":
        result(request_id, {
            "protocolVersion": 1,
            "agentCapabilities": {
                "sessionCapabilities": {"options": {}},
                "promptCapabilities": {"image": False, "audio": False, "embeddedContext": False},
            },
            "authMethods": [],
            "agentInfo": {"name": "fake", "version": "1"},
        })
    elif method == "session/new":
        value = {"sessionId": "fake-session"}
        if model_supported:
            value["configOptions"] = [{
                "id": "model",
                "name": "Model",
                "category": "model",
                "type": "select",
                "currentValue": model_supported,
                "options": [{"value": model_supported, "name": model_supported}],
            }]
        result(request_id, value)
    elif method == "session/set_config_option":
        result(request_id, {"configOptions": []})
    elif method == "session/request_permission":
        result(request_id, {"outcome": "cancelled"})
    elif method == "session/prompt":
        if mode == "timeout":
            time.sleep(60)
        elif mode == "exception":
            error(request_id, "fake native failure")
        elif mode == "cancelled":
            result(request_id, {"stopReason": "cancelled"})
        elif mode == "permission":
            send({
                "jsonrpc": "2.0",
                "id": "permission-1",
                "method": "session/request_permission",
                "params": {
                    "sessionId": params["sessionId"],
                    "toolCall": {"toolCallId": "tool-1", "title": "write file", "kind": "edit"},
                    "options": [{"optionId": "reject", "name": "Reject", "kind": "reject_once"}],
                },
            })
            for permission_line in sys.stdin:
                permission_response = json.loads(permission_line)
                if permission_response.get("id") == "permission-1":
                    break
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": params["sessionId"], "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "native end turn after denial"},
                }},
            })
            result(request_id, {"stopReason": "end_turn"})
        else:
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": params["sessionId"], "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "hello "},
                }},
            })
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": params["sessionId"], "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "world"},
                }},
            })
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": params["sessionId"], "update": {
                    "sessionUpdate": "usage_update", "used": 7, "size": 99,
                }},
            })
            result(request_id, {
                "stopReason": "end_turn",
                "usage": {"totalTokens": 9, "inputTokens": 5, "outputTokens": 4},
            })
"""


@pytest.fixture
def fake_agent(tmp_path: Path) -> list[str]:
    path = tmp_path / "fake_acp.py"
    path.write_text(FAKE_AGENT, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return [sys.executable, str(path)]


@pytest.fixture
def account() -> Account:
    return Account(name="acct", agent="copilot", mode="current")


def request(tmp_path: Path, **kwargs) -> RunRequest:
    kwargs.setdefault("timeout", 2)
    return RunRequest(agent="copilot", prompt="say hello", cwd=str(tmp_path), **kwargs)


@pytest.mark.asyncio
async def test_acp_end_to_end_collects_updates_and_usage(fake_agent, account, tmp_path):
    result = await execute_acp(
        fake_agent, request(tmp_path, model="good"), account, dict(os.environ)
    )

    assert result.status == "success"
    assert result.response == "hello world"
    assert result.session_id == "fake-session"
    assert result.usage == {"total_tokens": 9, "input_tokens": 5, "output_tokens": 4}


@pytest.mark.asyncio
async def test_acp_rejects_unadvertised_model(fake_agent, account, tmp_path):
    result = await execute_acp(
        fake_agent, request(tmp_path, model="bad"), account, dict(os.environ)
    )

    assert result.status == "error"
    assert result.error and result.error["code"] == "model_unsupported"


@pytest.mark.asyncio
async def test_acp_permission_denial_wins_over_native_end_turn(fake_agent, account, tmp_path):
    env = dict(os.environ, FAKE_ACP_MODE="permission")
    result = await execute_acp(fake_agent, request(tmp_path), account, env)

    assert result.status == "error"
    assert result.error and result.error["code"] == "permission_required"
    assert result.response == "native end turn after denial"


@pytest.mark.asyncio
async def test_acp_timeout_reaps_process_and_stderr_reader(fake_agent, account, tmp_path):
    env = dict(os.environ, FAKE_ACP_MODE="timeout")
    result = await execute_acp(fake_agent, request(tmp_path, timeout=0.1), account, env)

    assert result.status == "error"
    assert result.error and result.error["code"] == "timeout"


@pytest.mark.asyncio
async def test_acp_native_error_is_returned(fake_agent, account, tmp_path):
    env = dict(os.environ, FAKE_ACP_MODE="exception")
    result = await execute_acp(fake_agent, request(tmp_path), account, env)

    assert result.status == "error"
    assert result.error and result.error["code"] == "acp_error"
    assert "fake native failure" in result.error["message"]


@pytest.mark.asyncio
async def test_acp_cancellation_reaps_process(fake_agent, account, tmp_path):
    env = dict(os.environ, FAKE_ACP_MODE="timeout")
    task = asyncio.create_task(execute_acp(fake_agent, request(tmp_path, timeout=30), account, env))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_acp_output_is_bounded(fake_agent, account, tmp_path, monkeypatch):
    monkeypatch.setattr("seatmux.adapters.acp.MAX_TEXT_BYTES", 5)
    result = await execute_acp(fake_agent, request(tmp_path), account, dict(os.environ))
    assert result.status == "error"
    assert result.error["code"] == "output_limit"


@pytest.mark.asyncio
async def test_acp_cancelled_turn_is_not_success(fake_agent, account, tmp_path):
    result = await execute_acp(
        fake_agent, request(tmp_path), account, dict(os.environ, FAKE_ACP_MODE="cancelled")
    )
    assert result.status == "error"
    assert result.error["code"] == "incomplete_turn"
