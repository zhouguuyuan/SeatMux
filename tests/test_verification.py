"""Official commands use controlled local fixtures, never real authentication or generation requests."""
import asyncio
import json
import sys
import time

import pytest
from fastapi.testclient import TestClient

from seatmux.adapters.registry import AGENTS, get_agent
from seatmux.models import Account, SeatMuxError
from seatmux.operations import account_rows, register_account
from seatmux.runtime import ProcessResult
from seatmux.store import Store
from seatmux.verification import (
    invalidate_verification,
    parse_auth_status,
    public_verification,
    snapshot,
    verify_account,
)
from seatmux.web import create_app


def add(store, tmp_path, agent="claude", body=None, mode="managed"):
    script = tmp_path / (agent + "-fixture")
    script.write_text(f"#!{sys.executable}\n" + (body or
                      'import json,os\nprint(json.dumps({"loggedIn":True,"authMethod":"claude.ai",'
                      '"apiProvider":"firstParty","configDirectory":os.environ["CLAUDE_CONFIG_DIR"]}))\n'))
    script.chmod(0o700)
    account = register_account(store, agent, name=agent, executable=str(script), mode=mode)
    from seatmux.adapters.agy_isolation import validate_profile
    validate_profile(account, store.home, create=True)
    return account


@pytest.mark.parametrize("agent,out,err,code,status", [
    ("claude", '{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty","email":"private@example.invalid"}', "", 0, "authenticated"),
    ("claude", '{"loggedIn":false,"authMethod":"none"}', "", 1, "unauthenticated"),
    ("claude", '{"loggedIn":true,"authMethod":"api_key"}', "", 0, "blocked"),
    ("claude", '{"loggedIn":true,"authMethod":"third_party"}', "", 0, "blocked"),
    ("claude", '{"loggedIn":true,"authMethod":"claude.ai"}', "", 1, "error"),
    ("claude", '{"loggedIn":"true","authMethod":"claude.ai"}', "", 0, "error"),
    ("claude", '[]', "", 0, "error"),
    ("claude", 'not json', "", 0, "error"),
    ("codex", "", "Logged in using ChatGPT\n", 0, "authenticated"),
    ("codex", "", "Logged in using an API key - sk-synthetic***xxxxx\n", 0, "blocked"),
    ("codex", "Not logged in\n", "", 1, "unauthenticated"),
    ("codex", "Logged in using ChatGPT\n", "", 1, "error"),
    ("codex", "unknown status", "", 0, "error"),
])
def test_status_requires_recognized_output_and_exit(agent, out, err, code, status):
    result = parse_auth_status(agent, ProcessResult(out, err, code), time.time())
    assert result["status"] == status
    assert "private@" not in json.dumps(result)
    assert "sk-synthetic" not in json.dumps(result)
    assert result["native_exit_code"] == code


def test_cli_verify_uses_same_persisted_summary(tmp_path):
    import subprocess

    store = Store(tmp_path / 'state')
    add(store, tmp_path)
    home = store.home
    store.close()
    process = subprocess.run(
        [sys.executable, '-m', 'seatmux', '--home', str(home), 'accounts', 'verify', 'claude', '--json'],
        capture_output=True, text=True, timeout=5,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    result = json.loads(process.stdout)
    assert result['status'] == 'authenticated'
    store = Store(home)
    try:
        assert store.verification('claude')['checked_at'] == result['checked_at']
        assert not store.inflight()
    finally:
        store.close()


def test_registry_and_snapshot_expiry():
    assert set(AGENTS) == {"antigravity", "claude", "codex"}
    assert get_agent("cc") is get_agent("claude-code")
    with pytest.raises(SeatMuxError, match="only agy, cc, and codex are supported"):
        get_agent("deepseek")
    assert not public_verification()["fresh"]
    assert not public_verification(snapshot("authenticated", checked_at=time.time() - 301))["fresh"]
    assert not public_verification(snapshot("authenticated", checked_at=time.time() + 100))["fresh"]


@pytest.mark.asyncio
async def test_shared_operation_persists_only_summary_and_releases(tmp_path):
    store = Store(tmp_path / "state")
    try:
        add(store, tmp_path)
        result = await verify_account(store, "claude")
        assert result["status"] == "authenticated" and result["fresh"]
        assert account_rows(store)[0]["verification"] == result
        assert not store.inflight()
        store.remove_account("claude")
        assert store.verification("claude") is None
    finally:
        store.close()


@pytest.mark.asyncio
async def test_busy_preserves_previous_and_new_login_invalidates(tmp_path):
    store = Store(tmp_path / "state")
    try:
        add(store, tmp_path)
        await verify_account(store, "claude")
        previous = store.verification("claude")
        _, lease = store.reserve("claude", "run", "claude")
        try:
            with pytest.raises(SeatMuxError) as exc:
                await verify_account(store, "claude")
            assert exc.value.code == "account_busy"
            assert store.verification("claude") == previous
        finally:
            store.release(lease)
        invalidate_verification(store, "claude")
        store.save_verification("claude", previous)
        assert store.verification("claude")["status"] == "unverified"
        assert not store.inflight()
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_timeout_and_cancel_cleanup(tmp_path, cancel):
    store = Store(tmp_path / "state")
    try:
        add(store, tmp_path, body="import time\ntime.sleep(30)\n")
        if cancel:
            task = asyncio.create_task(verify_account(store, "claude"))
            while not store.inflight():
                await asyncio.sleep(.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert store.verification("claude") is None
        else:
            result = await verify_account(store, "claude", timeout=.1)
            assert result["status"] == "error" and result["error"]["code"] == "timeout"
        assert not store.inflight()
    finally:
        store.close()


@pytest.mark.asyncio
async def test_managed_check_uses_same_profile_not_parent(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/must-not-use-parent")
    store = Store(tmp_path / "state")
    try:
        account = add(store, tmp_path, mode="managed", body=(
            "import json,os,sys\n"
            "assert sys.argv[-2:]==['auth','status']\n"
            "assert os.environ['CLAUDE_CONFIG_DIR'].endswith('/profiles/claude')\n"
            "print(json.dumps({'loggedIn':False,'authMethod':'none'}))\nraise SystemExit(1)\n"
        ))
        result = await verify_account(store, account.name)
        assert result["status"] == "unauthenticated"
        assert not store.inflight()
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('partial', [False, True])
async def test_quota_success_does_not_establish_oauth(tmp_path, monkeypatch, partial):
    import seatmux.verification as verification
    from seatmux.models import QuotaSnapshot, QuotaWindow

    async def probe(*args, **kwargs):
        return snapshot("error", checked_at=time.time(), error="auth_mode_unverified")

    monkeypatch.setattr(verification, "probe_account", probe)
    monkeypatch.setattr(verification, "validate_account", lambda *a, **kw: None)
    store = Store(tmp_path / "state")
    try:
        register_account(store, "antigravity", name="antigravity")
        store.save_quota(QuotaSnapshot("antigravity", "gemini", (QuotaWindow("weekly", 0),),
                                      error='quota_incomplete' if partial else None))
        result = await verify_account(store, "antigravity")
        assert result["status"] == "error"
        assert not result["oauth_verified"]
        assert not store.inflight()
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('logged_in', [True, False])
async def test_browser_login_verifies_after_releasing_auth_lease(tmp_path, logged_in):
    from seatmux.login import LoginSessions

    store = Store(tmp_path / 'state')
    account = add(store, tmp_path, body=(
        'import json,sys,os\n'
        "if sys.argv[-2:]==['auth','status']:\n"
        f" print(json.dumps({{'loggedIn':{logged_in!r},'authMethod':{'claude.ai' if logged_in else 'none'!r},'apiProvider':'firstParty','configDirectory':os.environ['CLAUDE_CONFIG_DIR']}}))\n"
        f" raise SystemExit({0 if logged_in else 1})\n"
    ))
    sessions = LoginSessions(store.home)
    try:
        session = sessions.start(account)
        await asyncio.wait_for(sessions.tasks[session['id']], 3)
        result = sessions.get(session['id'])
        assert result['status'] == 'completed'
        assert result['auth_verified'] is logged_in
        assert result['verification']['status'] == ('authenticated' if logged_in else 'unauthenticated')
        assert not store.inflight()
    finally:
        await sessions.close()
        store.close()


def wait(client, key):
    for _ in range(250):
        row = client.get('/api/jobs/' + key).json()['job']
        if row['status'] not in {'running', 'queued'}:
            return row
        time.sleep(.02)
    raise AssertionError("Fixture task did not finish")


def test_web_and_cli_contract_retired_data_and_no_implicit_probes(tmp_path, monkeypatch):
    home = tmp_path / "state"
    store = Store(home)
    add(store, tmp_path)
    store.add_account(Account("legacy", "deepseek", mode="current"))
    store.close()
    import seatmux.web as web
    calls = []

    async def detect():
        calls.append(True)
        return [{"agent": a, "installed": True, "version": "synthetic", "checked_at": time.time(), "error": None} for a in AGENTS]

    monkeypatch.setattr(web, "detect_installations", detect)
    with TestClient(create_app(home, port=8765), base_url='http://127.0.0.1:8765') as client:
        assert len(client.get('/api/agents').json()['agents']) == 3
        assert not calls
        rows = client.get('/api/accounts').json()['accounts']
        assert next(r for r in rows if r['name'] == 'legacy')['supported'] is False
        assert client.post('/api/accounts', json={'agent': 'deepseek'}).status_code == 400
        assert client.post('/api/accounts/legacy/verify', json={}).status_code == 400
        assert client.post('/api/accounts/legacy/login', json={}).status_code == 400
        assert client.patch('/api/accounts/legacy', json={'label': 'Preserve'}).status_code == 200
        row = wait(client, client.post('/api/accounts/claude/verify', json={}).json()['job']['id'])
        assert row['status'] == 'success'
        assert row['result']['verification']['status'] == 'authenticated'
        row = wait(client, client.post('/api/agents/check', json={}).json()['job']['id'])
        assert row['status'] == 'success' and len(calls) == 1
        assert all(a['installation']['installed'] for a in client.get('/api/agents').json()['agents'])
        assert len(calls) == 1
        assert client.post('/api/accounts/claude/verify', json={'token': 'never'}).status_code == 422
        assert client.post('/api/accounts/claude/verify', json={}, headers={'Origin': 'https://evil.invalid'}).status_code == 403
