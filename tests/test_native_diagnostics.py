"""Native failures preserve actual causes; nonzero exit, denial, and cancellation cannot masquerade as success."""

import json
import signal
from pathlib import Path

import pytest

from seatmux.adapters.native import execute_native, parse_native_output
from seatmux.adapters.registry import get_agent
from seatmux.contract import error_hint
from seatmux.models import RunRequest
from seatmux.runtime import ProcessResult


@pytest.mark.parametrize("agent,payload,code,detail", [
    ("codex", {"type": "turn.failed", "error": {"message": "model is unavailable"}},
     "native_error", "model is unavailable"),
    ("codex", {"type": "error", "message": "Not logged in"},
     "auth_required", "Not logged in"),
    ("claude", {"type": "result", "subtype": "error_max_turns", "is_error": True,
                "errors": ["Reached max turns"]}, "native_error", "Reached max turns"),
    ("claude", {"type": "result", "is_error": True,
                "result": "Authentication required"}, "auth_required", "Authentication required"),
    ("claude", {"type": "result", "error": {"message": "Permission denied"}},
     "permission_required", "Permission denied"),
    ("claude", {"type": "result", "is_error": True,
                "errors": [None, {}, "Service unavailable"]}, "native_error", "Service unavailable"),
])
def test_structured_error_retains_official_reason(agent, payload, code, detail):
    result = parse_native_output(agent, json.dumps(payload), "one", None)
    assert result.status != "success"
    assert result.error["code"] == code
    assert detail in result.error["message"]
    assert error_hint(code)


def test_structured_diagnostics_are_bounded_redacted_and_not_tool_input():
    payload = {"type": "turn.failed", "error": {
        "message": "x" * 1000 + " access_token=private-token",
        "input": "private user task",
    }}
    result = parse_native_output("codex", json.dumps(payload), "one", None)
    message = result.error["message"]
    assert "[REDACTED]" in message and "private-token" not in message
    assert "private user task" not in message
    assert len(message) < 900


@pytest.mark.asyncio
@pytest.mark.parametrize("agent,stdout,stderr,exit_code,code,detail", [
    ("claude", {"type": "result", "subtype": "error_max_turns", "is_error": True,
                "errors": ["Reached max turns"], "session_id": "session-one"}, "", 1,
     "native_error", "Reached max turns"),
    ("codex", {"type": "turn.failed", "error": {"message": "Not logged in"}}, "", 1,
     "auth_required", "Not logged in"),
    ("claude", "official service unavailable", "", 23,
     "native_error", "official service unavailable"),
    ("claude", {"type": "result", "subtype": "success", "result": "partial reply"},
     "Permission denied", 23, "permission_required", "Permission denied"),
    ("claude", {"type": "result", "permission_denials": ["write_file"]}, "", 1,
     "permission_required", "tool permission"),
    ("claude", {"type": "result", "is_error": True, "errors": ["model unavailable"]},
     "request rejected", 23, "native_error", "model unavailable"),
    ("claude", "", "", 23, "native_error", "no error output provided"),
])
async def test_actual_nonzero_process_preserves_stdout_diagnostics_and_exit_code(
    oauth_account, tmp_path, agent, stdout, stderr, exit_code, code, detail,
):
    account = oauth_account(agent)
    output = json.dumps(stdout) if isinstance(stdout, dict) else stdout
    Path(account.executable).write_text(
        "#!/usr/bin/env python3\nimport sys\nsys.stdin.read()\n"
        f"print({output!r})\nprint({stderr!r}, file=sys.stderr)\nsys.exit({exit_code})\n"
    )
    result = await execute_native(
        get_agent(agent), account, RunRequest(agent, "task", cwd=str(tmp_path)),
        state_home=tmp_path / "state",
    )
    assert result.status != "success"
    assert result.native_exit_code == exit_code
    assert result.error["code"] == code
    assert detail in result.error["message"]
    if isinstance(stdout, dict) and stdout.get("session_id"):
        assert result.session_id == stdout["session_id"]
    if stderr:
        assert stderr in result.error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sig,code,status", [
    (signal.SIGTERM, "native_error", "error"),
    (signal.SIGINT, "cancelled", "cancelled"),
])
async def test_actual_signal_is_named_not_reported_as_opaque_negative_exit(
    oauth_account, tmp_path, sig, code, status,
):
    account = oauth_account("claude")
    Path(account.executable).write_text(
        "#!/usr/bin/env python3\nimport os, signal, sys\nsys.stdin.read()\n"
        f"signal.signal({int(sig)}, signal.SIG_DFL)\nos.kill(os.getpid(), {int(sig)})\n"
    )
    result = await execute_native(
        get_agent("claude"), account, RunRequest("claude", "task", cwd=str(tmp_path)),
        state_home=tmp_path / "state",
    )
    assert result.native_exit_code == -sig
    assert result.status == status
    assert result.error["code"] == code
    assert sig.name in result.error["message"]


def test_error_result_does_not_leak_credential_through_response():
    result = parse_native_output("claude", json.dumps({
        "type": "result", "is_error": True, "result": "access_token=private-token rejected",
    }), "one", None)
    assert result.status == "error"
    assert "private-token" not in json.dumps(result.to_dict())
    assert "[REDACTED]" in result.response


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["timeout", "output_limit"])
async def test_interrupted_process_cannot_be_promoted_by_success_json(
    oauth_account, tmp_path, monkeypatch, status,
):
    account = oauth_account("claude")

    async def process(*args, **kwargs):
        return ProcessResult(
            stdout=json.dumps({"type": "result", "subtype": "success", "result": "partial"}),
            returncode=-15, status=status,
        )

    monkeypatch.setattr("seatmux.adapters.native.run_process", process)
    result = await execute_native(
        get_agent("claude"), account, RunRequest("claude", "task", cwd=str(tmp_path)),
        state_home=tmp_path / "state",
    )
    assert result.status == status and result.error["code"] == status
    assert result.native_exit_code == -15
    assert result.response == "partial"
    assert "owned processes were reaped" in result.error["message"]


@pytest.mark.parametrize("code", [
    "auth_required", "native_error", "spawn_failed", "invalid_output", "incomplete_output",
    "output_limit", "timeout", "permission_required",
])
def test_common_failure_has_actionable_hint(code):
    assert error_hint(code)
