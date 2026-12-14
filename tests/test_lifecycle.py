import asyncio
import os
import sys
from pathlib import Path

import pytest

from seatmux.adapters.registry import get_agent
from seatmux.models import Account
from seatmux.runtime import build_environment, redact, run_process


def test_environment_isolation_without_changing_parent(tmp_path):
    parent = {
        "PATH": os.environ["PATH"],
        "HTTP_PROXY": "http://localhost:7890",
        "HTTPS_PROXY": "http://localhost:7890",
        "NO_PROXY": "localhost",
        "ANTHROPIC_BASE_URL": "https://old-relay.invalid",
        "OPENAI_BASE_URL": "https://relay.invalid",
        "GOOGLE_GEMINI_BASE_URL": "https://relay.invalid",
        "ANTHROPIC_AUTH_TOKEN": "private",
        "OPENAI_API_KEY": "explicit",
        "GOOGLE_APPLICATION_CREDENTIALS": "/private/path",
        "CLAUDE_CONFIG_DIR": "/previous/profile",
    }
    account = Account("new", "codex", str(tmp_path))
    env = build_environment(get_agent("codex"), account, parent)
    assert env["CODEX_HOME"] == str(tmp_path)
    assert 'OPENAI_API_KEY' not in env
    assert 'CLAUDE_CONFIG_DIR' not in env
    assert "OPENAI_BASE_URL" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert "GOOGLE_GEMINI_BASE_URL" not in env and "GOOGLE_APPLICATION_CREDENTIALS" not in env
    assert env["HTTP_PROXY"] == parent["HTTP_PROXY"]
    assert env["HTTPS_PROXY"] == parent["HTTPS_PROXY"]
    assert parent["OPENAI_BASE_URL"] == "https://relay.invalid"


def test_redaction():
    value = redact('Bearer bearer-secret access_token=token-secret api_key="key-secret"')
    assert "bearer-secret" not in value
    assert "token-secret" not in value
    assert "key-secret" not in value


@pytest.mark.asyncio
async def test_stdin_cwd_streams_and_native_exit(tmp_path):
    result = await run_process(
        [
            sys.executable,
            "-c",
            "import os,sys; print(os.getcwd()); print(sys.stdin.read()); "
            "print('diagnostic',file=sys.stderr); sys.exit(7)",
        ],
        cwd=str(tmp_path),
        env=dict(os.environ),
        input_text="Task",
    )
    assert result.status == "completed" and result.returncode == 7
    assert str(tmp_path) in result.stdout and "Task" in result.stdout
    assert result.stderr.strip() == "diagnostic"


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


@pytest.mark.asyncio
async def test_timeout_kills_owned_child_group(tmp_path):
    marker = tmp_path / "child"
    source = (
        "import subprocess,sys,time; from pathlib import Path; "
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']); "
        f"Path({str(marker)!r}).write_text(str(p.pid)); time.sleep(60)"
    )
    result = await run_process(
        [sys.executable, "-c", source], cwd=str(tmp_path), env=dict(os.environ), timeout=0.3
    )
    assert result.status == "timeout"
    assert not alive(int(marker.read_text()))


@pytest.mark.asyncio
async def test_cancellation_cleans_owned_process(tmp_path):
    marker = tmp_path / "pid"
    source = (
        "import os,time; from pathlib import Path; "
        f"Path({str(marker)!r}).write_text(str(os.getpid())); time.sleep(60)"
    )
    task = asyncio.create_task(
        run_process([sys.executable, "-c", source], cwd=str(tmp_path), env=dict(os.environ))
    )
    for _ in range(100):
        if marker.exists():
            break
        await asyncio.sleep(0.01)
    assert marker.exists()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not alive(int(marker.read_text()))


@pytest.mark.asyncio
async def test_output_limit_and_stderr_do_not_deadlock(tmp_path):
    result = await run_process(
        [sys.executable, "-c", "import sys; sys.stderr.write('x'*1000000); sys.stderr.flush()"],
        cwd=str(tmp_path),
        env=dict(os.environ),
        max_output_bytes=1024,
        timeout=3,
    )
    assert result.status == "output_limit"
    assert len(result.stderr) <= 1024


@pytest.mark.asyncio
async def test_process_startup_obeys_total_budget(tmp_path, monkeypatch):
    entered = asyncio.Event()

    async def delayed_spawn(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_spawn)
    result = await asyncio.wait_for(run_process(
        [sys.executable, "-c", "pass"], cwd=str(tmp_path), env={}, timeout=0.05,
    ), 1)
    assert entered.is_set() and result.status == "timeout" and result.returncode is None


@pytest.mark.asyncio
async def test_expired_deadline_does_not_start_process(tmp_path, monkeypatch):
    async def unexpected_spawn(*args, **kwargs):
        pytest.fail("Budget exhausted; must not start the official process")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", unexpected_spawn)
    result = await run_process(
        [sys.executable, "-c", "pass"], cwd=str(tmp_path), env={}, timeout=300,
        deadline=asyncio.get_running_loop().time() - 1,
    )
    assert result.status == "timeout" and result.returncode is None
