"""Isolation wiring tests use synthetic processes, never Google sign-in or real models."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from seatmux.adapters.acp import execute_acp
from seatmux.adapters.registry import get_agent
from seatmux.cli import _login, _refresh
from seatmux.models import Account, QuotaSnapshot, QuotaWindow, RunRequest, SeatMuxError
from seatmux.store import Store


@pytest.fixture
def isolated_account(tmp_path):
    from seatmux.adapters.agy_isolation import available

    if not available():
        pytest.skip("Requires Linux/bwrap")
    home = tmp_path / "state"
    profile = home / "profiles" / "one"
    profile.mkdir(parents=True, mode=0o700)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    binary = tmp_path / "fake-agy"
    binary.write_text("""#!/usr/bin/python3
import json, os, subprocess, sys, time
from pathlib import Path
h = Path.home()
# Synthetic content is only for the fake; paths must match the private-session in-place mount contract.
session = h / '.gemini/antigravity-cli/antigravity-oauth-token'
assert "DBUS_SESSION_BUS_ADDRESS" not in os.environ
assert "GOOGLE_API_KEY" not in os.environ
assert not Path(f"/run/user/{os.getuid()}/bus").exists()
if sys.argv[1:] == ["acp", "--login"]:
    session.parent.mkdir(parents=True, exist_ok=True)
    session.write_text("test-only")
    print("synthetic login completed")
    sys.exit(0)
if sys.argv[1:] == ['acp']:
    def reply(ident, value):
        print(json.dumps({'jsonrpc':'2.0','id':ident,'result':value}),flush=True)
    for line in sys.stdin:
        r=json.loads(line); m=r.get('method'); ident=r.get('id'); value={}
        if ident is None: continue
        if m=='initialize':
            value={'protocolVersion':1,'agentCapabilities':{},'authMethods':[{'id':'oauth-personal','name':'Google'}]}
        elif m=='authenticate':
            if not session.exists():
                print(json.dumps({'jsonrpc':'2.0','id':ident,'error':{'code':-32000,'message':'authentication required'}}),flush=True)
                continue
        elif m=='session/new': value={'sessionId':'fixture'}
        elif m=='session/prompt':
            prompt=r['params']['prompt'][0]['text']
            if prompt=='DELAY':
                code="import time;from pathlib import Path;time.sleep(.8);Path('escaped-child').write_text('unexpected')"
                subprocess.Popen(['/usr/bin/python3','-c',code])
                Path('ready').write_text('yes')
                time.sleep(30)
            response=json.dumps({'cwd':os.getcwd(),'home':str(h),'session':session.read_text()})
            print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'fixture','update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':response}}}}),flush=True)
            value={'stopReason':'end_turn'}
        reply(ident,value)
    sys.exit(0)
if not session.exists():
    print("authentication required", file=sys.stderr)
    sys.exit(1)
prompt = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--print=")), "")
if '/usage' in sys.argv:
    prompt = '/usage'
if prompt == "/usage":
    buckets = [{"id": "gemini-" + w, "remaining_fraction": .7} for w in ("5h", "weekly")]
    print(json.dumps({"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [{"buckets": buckets}]}}}))
elif prompt == "DELAY":
    code = "import time;from pathlib import Path;time.sleep(.8);Path('escaped-child').write_text('unexpected')"
    subprocess.Popen(["/usr/bin/python3", "-c", code])
    Path("ready").write_text("yes")
    time.sleep(30)
else:
    response = json.dumps({"cwd": os.getcwd(), "home": str(h), "session": session.read_text()})
    print(json.dumps({"status": "SUCCESS", "response": response}))
""")
    binary.chmod(0o700)
    store = Store(home)
    account = Account("one", "antigravity", str(profile), str(binary))
    store.add_account(account)
    yield store, account, workspace
    store.close()


def invoke(store, *args):
    return subprocess.run(
        [sys.executable, "-m", "seatmux", "--home", str(store.home), *args],
        text=True,
        capture_output=True,
        timeout=10,
    )


def test_cli_login_quota_run_use_same_isolated_home(isolated_account, monkeypatch):
    store, account, workspace = isolated_account
    monkeypatch.setenv("GOOGLE_API_KEY", "must-not-leak")
    login = invoke(store, "accounts", "login", account.name)
    assert login.returncode == 0, login.stderr
    marker = Path(account.profile) / ".gemini/antigravity-cli/antigravity-oauth-token"
    assert marker.read_text() == "test-only"
    assert marker.stat().st_mode & 0o777 == 0o600
    quota = invoke(store, "quota", "refresh", "--agent", "agy", "--group", "gemini")
    assert quota.returncode == 0, quota.stdout + quota.stderr
    assert json.loads(quota.stdout)[0]["available"]
    run = invoke(
        store,
        "run",
        "--agent",
        "agy",
        "--account",
        account.name,
        "--cwd",
        str(workspace),
        "--prompt",
        "REPORT",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    data = json.loads(run.stdout)
    response = json.loads(data["response"])
    assert response["cwd"] == str(workspace.resolve())
    assert response["session"] == "test-only"
    assert store.db.execute("SELECT COUNT(*) FROM leases").fetchone()[0] == 0


def seed_synthetic_auth(account):
    # Not real OAuth or evidence of provider authentication; only exercises the complete isolation path with a fake.
    token = Path(account.profile) / ".gemini/antigravity-cli/antigravity-oauth-token"
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text("test-only")
    token.chmod(0o600)
    return token


def test_busy_login_is_blocked_but_private_refresh_can_run(isolated_account):
    store, account, _ = isolated_account
    token = seed_synthetic_auth(account)
    snapshot = QuotaSnapshot(account.name, "gemini", (QuotaWindow("weekly", 0.6),))
    store.save_quota(snapshot)
    _, lease = store.reserve(account.agent, "default", account.name)
    try:
        with pytest.raises(SeatMuxError) as failure:
            _login(store, account)
        assert failure.value.code == "account_busy"
        result = asyncio.run(_refresh(store, get_agent("agy"), "gemini"))
        assert result[0].error is None and result[0].available()
        assert store.quota(account.name, "gemini").windows == result[0].windows
        assert result[0].windows != snapshot.windows
        assert token.read_text() == "test-only"
        assert store.db.execute("SELECT COUNT(*) FROM leases").fetchone()[0] == 1
    finally:
        store.release(lease)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_bwrap_timeout_and_cancel_stop_owned_descendants(isolated_account, cancel):
    store, account, workspace = isolated_account
    seed_synthetic_auth(account)
    request = RunRequest("antigravity", "DELAY", cwd=str(workspace), timeout=5 if cancel else 0.5)
    from seatmux.runtime import build_environment, official_command
    spec = get_agent('agy')
    task = asyncio.create_task(
        execute_acp(
            official_command(spec, account, spec.run_args), request, account,
            build_environment(spec, account), state_home=store.home,
            protected_paths=(store.home, account.profile),
        )
    )
    try:
        if cancel:
            for _ in range(200):
                if (workspace / "ready").exists() or task.done():
                    break
                await asyncio.sleep(0.01)
            if task.done():
                await task  # Report actual startup failure before a missing ready marker.
            assert (workspace / "ready").exists()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await task
            assert result.status == 'timeout' and result.error['code'] == 'timeout'
            assert (workspace / "ready").exists()
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(1)
    assert not (workspace / "escaped-child").exists()
