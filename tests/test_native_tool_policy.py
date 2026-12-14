"""Task-wide native tool authorization avoids provider-tool enumeration without expanding to other tasks or model relays."""

import pytest
from acp.schema import PermissionOption, ToolCall
from fastapi.testclient import TestClient

from seatmux.adapters.acp import _Client
from seatmux.cli import parser
from seatmux.contract import build_schema
from seatmux.messages import ModelClient
from seatmux.models import RunResult
from seatmux.web import create_app

OPTIONS = [PermissionOption(option_id="permanent", name="Always", kind="allow_always"),
           PermissionOption(option_id="once", name="Allow", kind="allow_once"),
           PermissionOption(option_id="no", name="Deny", kind="reject_once")]


@pytest.mark.parametrize("name", ["read_file", "write_file", "edit_file", "run_command",
                                  "future_native_tool", None])
async def test_task_policy_uses_native_once_option_without_name_allowlist(name):
    async def unexpected_prompt(*args):
        pytest.fail("Tasks with authorized native tools must not request per-tool approval again")

    client = _Client(unexpected_prompt, allowed_tools=("*",))
    call = ToolCall(tool_call_id="test", name=name, title="Synthetic native action")
    result = await client.request_permission("session", call, OPTIONS)
    assert result.outcome.option_id == "once"
    assert not client.permission_required


@pytest.mark.parametrize("options", [[], [OPTIONS[0]], [OPTIONS[2]], [OPTIONS[0], OPTIONS[2]]])
async def test_task_policy_never_invents_native_permission_or_accepts_permanent(options):
    client = _Client(allowed_tools=("*",))
    result = await client.request_permission("session", ToolCall(tool_call_id="test", name="read_file", title="Synthetic read"), options)
    assert result.outcome.outcome == "cancelled"
    assert client.permission_required


async def test_task_grant_does_not_leak_to_ungranted_tasks_or_model_relay():
    call = ToolCall(tool_call_id="test", name="edit_file", title="Synthetic edit")
    granted = _Client(allowed_tools=("*",))
    assert (await granted.request_permission("s", call, OPTIONS)).outcome.option_id == "once"
    for client in (_Client(), _Client(allowed_tools=("read_file",)), _Client(allowed_tools=("edit_*",)),
                   ModelClient(lambda event: None)):
        result = await client.request_permission("s", call, OPTIONS)
        assert result.outcome.outcome == "cancelled"
        assert client.permission_required


def test_cli_and_schema_document_explicit_task_wide_grant():
    root = parser()
    args = root.parse_args(["run", "--agent", "agy", "--allow-tool", "*"])
    assert args.allow_tool == ["*"]
    assert root.parse_args(["run", "--agent", "agy"]).allow_tool == []
    assert "['*']" in build_schema(root)["gateway"]["tasks"]["permissions"]


def test_http_task_consumes_grant_without_changing_defaults_or_other_backends(tmp_path, monkeypatch):
    import seatmux.gateway as gateway

    observed = []

    async def run(store, request, **kwargs):
        observed.append(request.allowed_tools)
        return RunResult(agent=request.agent, account="synthetic", status="success")

    monkeypatch.setattr(gateway, "run_request", run)
    project = tmp_path / "project"
    project.mkdir()
    data = {"prompt": "synthetic task", "cwd": str(project)}
    with TestClient(create_app(tmp_path / "state", port=8765), base_url="http://127.0.0.1:8765") as client:
        assert client.post("/v1/tasks", json={**data, "allowed_tools": ["*"]}).status_code == 200
        assert client.post("/v1/tasks", json=data).status_code == 200
        assert observed == [("*",), ()]
        assert client.post("/v1/tasks", json={**data, "agent": "cc", "allowed_tools": ["*"]}).status_code == 400
        assert observed == [("*",), ()]
