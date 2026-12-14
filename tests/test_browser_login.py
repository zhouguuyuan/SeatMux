import asyncio
import sys
import time

import pytest

from seatmux.login import LoginSessions
from seatmux.models import Account, SeatMuxError
from seatmux.store import Store


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)


@pytest.fixture
def fake_browser_cli(tmp_path):
    binary = tmp_path / "official-browser-cli"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import sys, time\n"
        "print('continue at https://auth.openai.com/oauth/authorize?state=synthetic', flush=True)\n"
        "time.sleep(30)\n"
    )
    binary.chmod(0o700)
    return binary


def add_account(home, account):
    store = Store(home)
    try:
        store.add_account(account)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_browser_login_returns_official_url_and_releases_lease(tmp_path, fake_browser_cli):
    home = tmp_path / "state"
    add_account(home, Account("codex-current", "codex", executable=str(fake_browser_cli), profile=str(home / 'profiles' / 'codex-current')))
    sessions = LoginSessions(home, timeout=2)
    session = sessions.start(Account("codex-current", "codex", executable=str(fake_browser_cli), profile=str(home / 'profiles' / 'codex-current')))
    await asyncio.sleep(0.2)
    current = sessions.get(session["id"])
    assert current["auth_url"].startswith("https://auth.openai.com/oauth/")
    assert current["auth_verified"] is False
    await sessions.cancel(session["id"])
    store = Store(home)
    try:
        assert store.inflight() == {}
    finally:
        store.close()


def test_browser_bridge_rejects_untrusted_urls():
    from seatmux.adapters.registry import get_agent
    from seatmux.browser_bridge import extract_authorization_url

    spec = get_agent("codex")
    assert extract_authorization_url("https://evil.example/login", spec) is None
    assert extract_authorization_url("javascript:alert(1)", spec) is None
    assert extract_authorization_url(
        "https://auth.openai.com/oauth/authorize?code=secret", spec
    ) is None


@pytest.mark.asyncio
async def test_terminal_agent_is_not_started_by_browser_sessions(tmp_path):
    from seatmux.browser_bridge import validate_browser_login
    from seatmux.models import AgentSpec

    with pytest.raises(SeatMuxError, match="terminal"):
        validate_browser_login(AgentSpec("terminal-only", ("term",), "native", login_mode="terminal"))
    home = tmp_path / "state"
    account = Account("agy-current", "antigravity", mode="current")
    add_account(home, account)
    sessions = LoginSessions(home)
    with pytest.raises(SeatMuxError) as exc:
        sessions.start(account)
    assert exc.value.code == "oauth_profile_required"
    assert sessions.sessions == {}


def make_cli(tmp_path, body):
    binary = tmp_path / "synthetic-cli"
    binary.write_text(f"#!{sys.executable}\n" + body)
    binary.chmod(0o700)
    return binary


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["early_cancel", "cancel", "timeout", "close"])
async def test_login_lifecycle_cleans_process_bridge_and_lease(tmp_path, action):
    binary = make_cli(tmp_path, "import time\ntime.sleep(30)\n")
    home = tmp_path / "state"
    account = Account("fixture", "codex", executable=str(binary), profile=str(home / 'profiles' / 'fixture'))
    add_account(home, account)
    sessions = LoginSessions(home, timeout=0.15 if action == "timeout" else 5)
    session = sessions.start(account)
    try:
        with pytest.raises(SeatMuxError) as exc:
            sessions.start(account)
        assert exc.value.code == "account_busy"
        if action == "early_cancel":
            await sessions.cancel(session["id"])
        elif action == "timeout":
            await asyncio.wait_for(sessions.tasks[session["id"]], 3)
        else:
            await asyncio.sleep(0.1)
            process = sessions.processes[session["id"]]
            if action == "close":
                await sessions.close()
            else:
                await sessions.cancel(session["id"])
            assert process.returncode is not None
        current = sessions.get(session["id"])
        assert current["status"] == ("timed_out" if action == "timeout" else "cancelled")
        assert current["auth_url"] is None
        assert current["auth_verified"] is False
        assert not sessions.bridges and not sessions.processes and not sessions.leases
        assert not list(home.glob(".login-*"))
        store = Store(home)
        try:
            assert not store.inflight()
        finally:
            store.close()
    finally:
        await sessions.close()

@pytest.mark.asyncio
@pytest.mark.parametrize("stream", ["stdout", "stderr", "browser"])
async def test_complete_url_handoff_and_environment(tmp_path, monkeypatch, stream):
    import json

    url = "https://auth.openai.com/oauth/authorize?state=synthetic-complete&client_id=fixture"
    event = tmp_path / "environment.json"
    body = (
        "import json, os, subprocess, sys, time\n"
        f"open({str(event)!r}, 'w').write(json.dumps(dict(os.environ)))\n"
    )
    if stream == "browser":
        body += f"subprocess.run([os.environ['BROWSER'], {url!r}], check=True)\n"
    else:
        body += (
            f"stream = sys.{stream}\n"
            f"stream.write({url[:50]!r}); stream.flush()\n"
            "time.sleep(.15)\n"
            f"stream.write({url[50:]!r} + '\\n'); stream.flush()\n"
        )
    binary = make_cli(tmp_path, body + "time.sleep(30)\n")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-must-not-inherit")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://synthetic.invalid")
    home = tmp_path / "state"
    profile = home / "profiles" / "fixture"
    account = Account("fixture", "codex", profile=str(profile), executable=str(binary), mode="managed")
    add_account(home, account)
    sessions = LoginSessions(home, timeout=5)
    session = sessions.start(account)
    try:
        for _ in range(150):
            current = sessions.get(session["id"])
            if current["auth_url"]:
                break
            await asyncio.sleep(.02)
        assert current["auth_url"] == url
        env = json.loads(event.read_text())
        assert "OPENAI_API_KEY" not in env and "OPENAI_BASE_URL" not in env
        assert env["CODEX_HOME"] == str(profile)
        assert profile.stat().st_mode & 0o777 == 0o700
        bridge = sessions.bridges[session["id"]]
        assert bridge.root.stat().st_mode & 0o777 == 0o700
        assert bridge.channel.stat().st_mode & 0o777 == 0o600
    finally:
        await sessions.close()
    assert not list(home.glob(".login-*"))


@pytest.mark.asyncio
async def test_parent_exit_does_not_wait_for_descendant_pipe(tmp_path):
    from pathlib import Path

    pid_file = tmp_path / "child-pid"
    child = (
        "import os, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(30)\n"
    )
    binary = make_cli(tmp_path,
        "import subprocess, sys, time\nfrom pathlib import Path\n"
        "if sys.argv[-2:]==['login','status']:\n    print('Logged in using ChatGPT')\n    raise SystemExit(0)\n"
        f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
        f"while not Path({str(pid_file)!r}).exists(): time.sleep(.01)\n"
    )
    home = tmp_path / "state"
    account = Account("fixture", "codex", executable=str(binary), profile=str(home / 'profiles' / 'fixture'))
    add_account(home, account)
    sessions = LoginSessions(home, timeout=10)
    session = sessions.start(account)
    try:
        await asyncio.wait_for(sessions.tasks[session["id"]], 3)
        assert sessions.get(session["id"])["status"] == "completed"
        proc = Path(f"/proc/{int(pid_file.read_text())}/stat")
        assert not proc.exists() or proc.read_text().split()[2] == "Z"
    finally:
        await sessions.close()

@pytest.mark.asyncio
async def test_spawn_error_is_terminal_and_releases_lease(tmp_path):
    binary = tmp_path / "invalid-cli"
    binary.write_text("#!/nonexistent/seatmux-test-interpreter\n")
    binary.chmod(0o700)
    home = tmp_path / "state"
    account = Account("fixture", "codex", executable=str(binary), profile=str(home / 'profiles' / 'fixture'))
    add_account(home, account)
    sessions = LoginSessions(home)
    session = sessions.start(account)
    await asyncio.wait_for(sessions.tasks[session["id"]], 3)
    assert sessions.get(session["id"])["status"] == "failed"
    store = Store(home)
    try:
        assert not store.inflight()
    finally:
        store.close()
    assert not list(home.glob(".login-*"))


def test_bridge_malformed_and_partial_records(tmp_path):
    import json
    import os
    import subprocess

    from seatmux.adapters.registry import get_agent
    from seatmux.browser_bridge import BrowserBridge, extract_authorization_url

    spec = get_agent("codex")
    for url in ("https://[invalid", "https://auth.openai.com:bad/oauth/authorize", "https://auth.openai.com.evil.example/oauth/authorize"):
        assert extract_authorization_url(url, spec) is None
    url = "https://auth.openai.com/oauth/authorize?state=synthetic"
    with BrowserBridge(spec, home=tmp_path) as bridge:
        subprocess.run([str(bridge.helper), "https://evil.example/", "https://auth.openai.com/oauth/authorize?code=synthetic-secret"], env=bridge.environment(os.environ), check=True, timeout=5)
        assert bridge.channel.read_text() == ""
        record = json.dumps({"url": url}) + "\n"
        bridge.channel.write_text(record[:20])
        assert bridge.poll() is None
        with bridge.channel.open("a") as stream:
            stream.write(record[20:])
        assert bridge.poll() == url
    assert not bridge.root.exists()


def _make_fake_agy_acp(tmp_path, *, hang_on_auth: bool = False):
    binary = tmp_path / "fake-agy-acp"
    binary.write_text(
        "#!/usr/bin/python3\n"
        "import json, os, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "methods = []\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    req = json.loads(line)\n"
        "    method = req.get('method')\n"
        "    methods.append(method)\n"
        "    (Path.home() / 'methods.json').write_text(json.dumps(methods))\n"
        "    if method == 'initialize':\n"
        "        (Path.home() / 'init.json').write_text(json.dumps(req.get('params', {})))\n"
        "        resp = {'jsonrpc': '2.0', 'id': req['id'], 'result': {\n"
        "            'protocolVersion': req['params']['protocolVersion'],\n"
        "            'authMethods': [{'id': 'oauth-personal', 'name': 'Google OAuth'}],\n"
        "        }}\n"
        "        sys.stdout.write(json.dumps(resp) + '\\n')\n"
        "        sys.stdout.flush()\n"
        "    elif method == 'authenticate':\n"
        "        if not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY'):\n"
        "            print(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'error': {'code': -32603, 'message': 'No browser is available here (no graphical display is available to open a browser)'}}), flush=True)\n"
        "            continue\n"
        "        subprocess.run(['xdg-open', 'https://accounts.google.com/o/oauth2/v2/auth?client_id=fake&state=synthetic'], check=True)\n"
        f"        if {hang_on_auth!r}:\n"
        "            time.sleep(30)\n"
        "        time.sleep(0.25)\n"
        "        token_dir = Path.home() / '.gemini' / 'antigravity-cli'\n"
        "        token_dir.mkdir(parents=True, exist_ok=True)\n"
        "        (token_dir / 'antigravity-oauth-token').write_text('synthetic-oauth-marker')\n"
        "        resp = {'jsonrpc': '2.0', 'id': req['id'], 'result': {}}\n"
        "        sys.stdout.write(json.dumps(resp) + '\\n')\n"
        "        sys.stdout.flush()\n"
        "        while True:\n"
        "            time.sleep(1)\n"
    )
    binary.chmod(0o700)
    return binary


@pytest.mark.asyncio
@pytest.mark.parametrize("verified", [True, False])
async def test_agy_acp_browser_oauth_login_in_bwrap_and_verify(tmp_path, monkeypatch, verified):
    import json

    from seatmux.adapters import agy_isolation
    from seatmux.verification import snapshot

    if not agy_isolation.available():
        pytest.skip("bwrap is not installed")

    binary = _make_fake_agy_acp(tmp_path)
    home = tmp_path / "state"
    profile = home / "profiles" / "agy-one"
    account = Account("agy-one", "antigravity", profile=str(profile), executable=str(binary), mode="managed")
    add_account(home, account)

    async def fake_verify(store, name, *, quota_pool=None):
        assert name == "agy-one"
        assert not store.inflight()
        if verified:
            return snapshot("authenticated", checked_at=time.time(), auth_method="oauth-personal", code=0)
        return snapshot("unauthenticated", checked_at=time.time(), code=0, error="auth_required")

    import seatmux.login as login_mod
    monkeypatch.setattr(login_mod, "verify_account", fake_verify)

    sessions = LoginSessions(home, timeout=10)
    session = sessions.start(account)
    try:
        seen_url = None
        for _ in range(100):
            current = sessions.get(session["id"])
            if current["auth_url"]:
                seen_url = current["auth_url"]
                break
            await asyncio.sleep(0.02)
        assert seen_url == "https://accounts.google.com/o/oauth2/v2/auth?client_id=fake&state=synthetic"
        await asyncio.wait_for(sessions.tasks[session["id"]], 5)
        final = sessions.get(session["id"])
        assert final["status"] == "completed"
        assert final["auth_verified"] is verified
        assert final["auth_url"] is None
        assert final["native_exit_code"] == -15
        methods = json.loads((profile / "methods.json").read_text())
        assert methods == ["initialize", "authenticate"]
        init_params = json.loads((profile / "init.json").read_text())
        assert init_params["clientCapabilities"].get("auth", {}).get("terminal", False) is False
        assert (profile / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").is_file()
        store = Store(home)
        try:
            assert not store.inflight()
        finally:
            store.close()
        assert not sessions.bridges and not sessions.processes and not sessions.leases
        assert not list(home.glob(".login-*"))
    finally:
        await sessions.close()
@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["timeout", "cancel"])
async def test_agy_acp_browser_oauth_timeout_and_cancel_cleanup(tmp_path, action):
    from seatmux.adapters import agy_isolation

    if not agy_isolation.available():
        pytest.skip("bwrap is not installed")

    binary = _make_fake_agy_acp(tmp_path, hang_on_auth=True)
    home = tmp_path / "state"
    profile = home / "profiles" / "agy-two"
    account = Account("agy-two", "antigravity", profile=str(profile), executable=str(binary), mode="managed")
    add_account(home, account)

    sessions = LoginSessions(home, timeout=0.4 if action == "timeout" else 10)
    session = sessions.start(account)
    try:
        for _ in range(100):
            current = sessions.get(session["id"])
            if current["auth_url"]:
                break
            await asyncio.sleep(0.02)
        if action == "timeout":
            await asyncio.wait_for(sessions.tasks[session["id"]], 5)
        else:
            await sessions.cancel(session["id"])
        final = sessions.get(session["id"])
        assert final["status"] == ("timed_out" if action == "timeout" else "cancelled")
        assert final["auth_verified"] is False
        assert final["auth_url"] is None
        assert not sessions.bridges and not sessions.processes and not sessions.leases
        assert not list(home.glob(".login-*"))
        store = Store(home)
        try:
            assert not store.inflight()
        finally:
            store.close()
    finally:
        await sessions.close()
