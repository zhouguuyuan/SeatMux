import json
import shutil
import subprocess
import sys
from dataclasses import fields
from pathlib import Path

import pytest

from seatmux import cli
from seatmux.adapters.registry import AGENTS, ALIASES
from seatmux.contract import build_schema
from seatmux.models import RunResult
from seatmux.store import Store


def invoke(home, *arguments, input_text=None):
    process = subprocess.run(
        [sys.executable, "-m", "seatmux", "--home", str(home), *arguments],
        input=input_text, capture_output=True, text=True, timeout=15,
    )
    assert len(process.stdout.splitlines()) == 1, process.stdout
    return process, json.loads(process.stdout)


def test_gateway_starts_shared_service_without_opening_browser(tmp_path, monkeypatch):
    from seatmux import web

    calls = []
    monkeypatch.setattr(web, "serve", lambda home, **kw: calls.append((home, kw)) or 0)
    assert cli.main(["--home", str(tmp_path), "gateway", "--port", "0"]) == 0
    assert calls == [(tmp_path, {"port": 0, "open_browser": False})]


def test_schema_is_read_only_and_derived_from_current_definitions(tmp_path, monkeypatch, capsys):
    home = tmp_path / "not-created"

    def forbidden(*args, **kwargs):
        pytest.fail("Discovery must not create state, probe CLIs, or start processes")

    monkeypatch.setattr(cli, "Store", forbidden)
    monkeypatch.setattr(cli, "detect_installations", forbidden)
    monkeypatch.setattr(shutil, "which", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    assert cli.main(["--home", str(home), "schema"]) == 0
    output = capsys.readouterr()
    assert output.err == "" and len(output.out.splitlines()) == 1
    schema = json.loads(output.out)
    assert not home.exists()
    assert schema["schema_version"] == 1
    assert [row["name"] for row in schema["agents"]] == list(AGENTS)
    for row in schema["agents"]:
        assert row["aliases"] == [alias for alias, name in ALIASES.items() if name == row["name"]]
        assert row["backend"] == AGENTS[row["name"]].backend
        assert "models" not in row and "installed" not in row
    assert schema["run"]["fields"] == [field.name for field in fields(RunResult)]
    assert str(tmp_path) not in output.out
    assert len(output.out.encode()) < 12_000


def test_schema_argument_defaults_follow_parser_without_leaking_paths(tmp_path):
    root = cli.parser()
    commands = next(action for action in root._actions if action.dest == "command")
    run = commands.choices["run"]
    next(action for action in run._actions if action.dest == "timeout").default = 42
    schema = build_schema(root)
    args = {argument["name"]: argument for argument in schema["commands"]["run"]["arguments"]}
    assert args["timeout"]["default"] == 42
    assert args["timeout"]["type"] == "number"
    assert args["agent"]["required"] is True
    assert args["account"]["default"] == "auto"
    assert args["cwd"]["default"] == "<caller-cwd>"
    assert schema["commands"]["run"]["mutually_exclusive"] == [
        {"required": False, "arguments": ["prompt", "prompt_file"]},
    ]


def test_schema_json_flag_is_optional_and_has_no_state(tmp_path):
    home = tmp_path / "missing"
    plain, first = invoke(home, "schema")
    explicit, second = invoke(home, "schema", "--json")
    assert plain.returncode == explicit.returncode == 0
    assert first == second
    assert not home.exists()


@pytest.mark.parametrize("arguments,expected", [
    (["--help"], ["schema", "accounts list", "run", "--home"]),
    (["run", "--help"], ["stdin", "UTF-8", "JSON", "300", "--account"]),
])
def test_help_explains_agent_path(tmp_path, arguments, expected):
    process = subprocess.run(
        [sys.executable, "-m", "seatmux", "--home", str(tmp_path / "missing"), *arguments],
        capture_output=True, text=True, timeout=15,
    )
    assert process.returncode == 0
    assert all(text in process.stdout for text in expected)
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize("kind", ["missing", "directory", "invalid_utf8"])
def test_prompt_file_errors_are_actionable_inputs_not_tasks(tmp_path, monkeypatch, capsys, kind):
    path = tmp_path / "task.txt"
    if kind == "directory":
        path.mkdir()
    elif kind == "invalid_utf8":
        path.write_bytes(b"\xff\xfe")

    async def forbidden(*args, **kwargs):
        pytest.fail("Invalid files must not dispatch business tasks")

    monkeypatch.setattr(cli, "run_request", forbidden)
    code = cli.main([
        "--home", str(tmp_path / "state"), "run", "--agent", "cc", "--account", "one",
        "--cwd", str(tmp_path), "--prompt-file", str(path),
    ])
    result = json.loads(capsys.readouterr().out)
    assert code == 2 and result["error"]["code"] == "prompt_file_error"
    assert "UTF-8" in result["error"]["hint"]
    assert str(path) not in json.dumps(result)


@pytest.mark.parametrize("arguments,code", [
    (["--timeout", "nan", "--prompt", "task"], "invalid_timeout"),
    (["--timeout", "0", "--prompt", "task"], "invalid_timeout"),
    (["--cwd", "/does-not-exist-seatmux", "--prompt", "task"], "invalid_cwd"),
    (["--prompt", " "], "prompt_required"),
    (["--prompt", "one", "--prompt-file", "two"], "invalid_arguments"),
])
def test_bad_input_never_dispatches(tmp_path, monkeypatch, capsys, arguments, code):
    async def forbidden(*args, **kwargs):
        pytest.fail("Invalid input must not dispatch business tasks")

    monkeypatch.setattr(cli, "run_request", forbidden)
    returned = cli.main([
        "--home", str(tmp_path / "state"), "run", "--agent", "cc",
        "--cwd", str(tmp_path), *arguments,
    ])
    result = json.loads(capsys.readouterr().out)
    assert returned == 2 and result["error"]["code"] == code
    assert result["error"]["hint"]


def test_preflight_error_has_hint_and_no_fake_native_facts(tmp_path):
    process, result = invoke(
        tmp_path / "state", "run", "--agent", "not-supported", "--prompt", "private-task",
    )
    assert process.returncode != 0
    assert result["error"]["code"] == "unknown_agent"
    assert "schema" in result["error"]["hint"]
    assert "private-task" not in process.stdout
    assert "native_exit_code" not in result


def test_execution_error_hint_preserves_result_and_diagnostics(tmp_path, monkeypatch, capsys):
    original = RunResult(
        agent="claude", account="one", status="permission_required", native_exit_code=17,
        error={"code": "permission_required", "message": "Official denial", "detail": "original"},
    )

    async def result(*args, **kwargs):
        return original

    monkeypatch.setattr(cli, "run_request", result)
    returned = cli.main([
        "--home", str(tmp_path / "state"), "run", "--agent", "cc",
        "--cwd", str(tmp_path), "--prompt", "task",
    ])
    output = json.loads(capsys.readouterr().out)
    assert returned == 1 and output["native_exit_code"] == 17
    assert output["error"]["message"] == "Official denial"
    assert output["error"]["detail"] == "original"
    assert "bypass" in output["error"]["hint"]
    assert "hint" not in original.error


def test_guide_path_from_discovery_to_stdin_success_and_native_failure(tmp_path, fake_agent):
    home = tmp_path / "state"
    process, schema = invoke(home, "schema")
    assert process.returncode == 0 and "cc" in schema["agents"][1]["aliases"]
    assert not home.exists()
    process, account = invoke(home, "accounts", "add", "--agent", "cc", "--binary", fake_agent)
    assert process.returncode == 0
    Path(account["profile"]).mkdir(parents=True, exist_ok=True, mode=0o700)
    process, accounts = invoke(home, "accounts", "list", "--agent", "cc")
    assert process.returncode == 0 and accounts[0]["name"] == account["name"]
    arguments = ["run", "--agent", "cc", "--account", account["name"], "--cwd", str(tmp_path)]
    process, success = invoke(home, *arguments, input_text="One stdin task\nSecond line")
    assert process.returncode == 0 and success["status"] == "success"
    assert success["response"] == "One stdin task\nSecond line"
    assert success["native_exit_code"] == 0
    process, failure = invoke(home, *arguments, "--json", input_text="FAIL_NATIVE")
    assert process.returncode == 1 and failure["status"] != "success"
    assert failure["native_exit_code"] == 23 and failure["error"]["code"]
    store = Store(home)
    try:
        assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
        assert store.db.execute("select count(*) from runs").fetchone()[0] == 2
        columns = {row[1] for row in store.db.execute("pragma table_info(runs)")}
        assert not {"prompt", "response"} & columns
    finally:
        store.close()
