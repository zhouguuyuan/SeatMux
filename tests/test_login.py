import json
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from seatmux.adapters.registry import get_agent
from seatmux.operations import account_rows, register_account
from seatmux.store import Store

LOGIN_ARGS = {"claude": ("auth", "login", "--claudeai"), "codex": ("login",)}
POLICY_ARGS = {
    'claude': ['--setting-sources', '', '--settings', '{"forceLoginMethod":"claudeai"}'],
    'codex': ['-c', 'forced_login_method="chatgpt"', '-c', 'model_provider="openai"',
              '-c', 'cli_auth_credentials_store="file"',
              '-c', 'chatgpt_base_url="https://chatgpt.com/backend-api/"'],
}


@pytest.fixture(autouse=True)
def isolate_login_home(tmp_path, monkeypatch):
    home = tmp_path / "user-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local/share"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)


@pytest.fixture
def fake_login(tmp_path):
    events = tmp_path / "login-events.jsonl"
    script = tmp_path / "official-login-fixture"
    script.write_text(f"#!{sys.executable}\nEVENTS = {str(events)!r}\n" + r'''
import json,os,sys
from pathlib import Path
raw_args=sys.argv[1:]
args=raw_args[4:] if raw_args[:1]==['--setting-sources'] else raw_args[8:]
profile_name=next((n for n in ('CLAUDE_CONFIG_DIR','CODEX_HOME') if os.environ.get(n)),None)
profile=Path(os.environ[profile_name]) if profile_name else None
marker=profile/'synthetic-marker' if profile else None
seen_marker=bool(marker and marker.exists())
is_run='--output-format' in args or args[:1]==['exec']
is_check=args in (['auth','status'],['login','status'])
if marker and not is_run and not is_check:
    marker.parent.mkdir(parents=True,exist_ok=True)
    marker.write_text('synthetic-auth-marker')
event={'argv':raw_args,'profile':str(profile) if profile else None,'seen_marker':seen_marker,
       'env':{n:os.environ.get(n) for n in ('DEEPSEEK_API_KEY','OPENAI_API_KEY','CLAUDE_CONFIG_DIR','CODEX_HOME','KILO_API_KEY','GOOSE_API_KEY','DSH_BASE_URL')}}
with Path(EVENTS).open('a') as stream: stream.write(json.dumps(event)+'\n')
if is_check:
    if args==['auth','status']: print(json.dumps({'loggedIn':True,'authMethod':'claude.ai','apiProvider':'firstParty','configDirectory':str(profile)}))
    else: print('Logged in using ChatGPT',file=sys.stderr)
elif is_run:
    response=str(profile)+':'+marker.read_text()
    if args[:1]==['exec']:
        print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':response}}))
        print(json.dumps({'type':'turn.completed','usage':{}}))
    else: print(json.dumps({'type':'result','result':response}))
raise SystemExit(int(os.environ.get('SEATMUX_LOGIN_EXIT','0')))
''')
    script.chmod(0o700)
    return script, events


def run_cli(home, *args, env=None):
    return subprocess.run([sys.executable, '-m', 'seatmux', '--home', str(home), *args],
                          text=True, capture_output=True, env=env, timeout=15)


def result(process):
    return json.loads(process.stdout)


def add_account(home, agent, executable, *, name='current', mode='managed', profile=None):
    store = Store(home)
    try:
        return register_account(store, agent, name=name, executable=str(executable),
                                mode=mode, profile=profile)
    finally:
        store.close()


@pytest.mark.parametrize('agent', tuple(LOGIN_ARGS))
def test_login_uses_exact_official_argv_then_verifies(tmp_path, fake_login, agent):
    script, events = fake_login
    home = tmp_path / 'state'
    add_account(home, agent, script)
    process = run_cli(home, 'accounts', 'login', 'current')
    assert process.returncode == 0, process.stdout + process.stderr
    assert process.stdout == ''
    assert get_agent(agent).login_hint in process.stderr
    recorded = [json.loads(line) for line in events.read_text().splitlines()]
    assert recorded[0]['argv'] == POLICY_ARGS[agent] + list(LOGIN_ARGS[agent])
    assert recorded[1]['argv'] == POLICY_ARGS[agent] + (['auth', 'status'] if agent == 'claude' else ['login', 'status'])
    store = Store(home)
    try:
        assert store.verification('current')['status'] == 'authenticated'
        assert not store.inflight()
    finally:
        store.close()


@pytest.mark.parametrize('agent', ['claude', 'codex'])
def test_login_inherits_stdio_and_preserves_tui_terminal(tmp_path, fake_login, monkeypatch, agent):
    import seatmux.cli as cli
    script, _ = fake_login
    home = tmp_path / 'state'
    add_account(home, agent, script)
    real_popen, captured = cli.subprocess.Popen, {}

    def recording_popen(*args, **kwargs):
        if not captured:
            captured.update(kwargs)
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(cli.subprocess, 'Popen', recording_popen)
    store = Store(home)
    try:
        assert cli._login(store, store.account('current')) == 0
    finally:
        store.close()
    assert captured['start_new_session'] is False
    assert all(captured.get(name) is None for name in ('stdin', 'stdout', 'stderr'))


def test_login_exit_code_is_preserved_and_lease_released(tmp_path, fake_login, monkeypatch):
    script, _ = fake_login
    home = tmp_path / 'state'
    add_account(home, 'codex', script)
    monkeypatch.setenv('SEATMUX_LOGIN_EXIT', '23')
    assert run_cli(home, 'accounts', 'login', 'current').returncode == 23
    store = Store(home)
    try:
        assert not store.inflight()
        assert store.verification('current')['status'] == 'unverified'
    finally:
        store.close()


def test_profile_marker_survives_a_b_a_without_claiming_identity(tmp_path, fake_login):
    script, events = fake_login
    home = tmp_path / 'state'
    store = Store(home)
    for agent in LOGIN_ARGS:
        for name in ('A', 'B'):
            register_account(store, agent, name=f'{agent}-{name}', executable=str(script),
                             mode='managed', profile=home / 'profiles' / f'{agent}-{name}')
    store.close()
    for agent in LOGIN_ARGS:
        for name in ('A', 'B', 'A'):
            process = run_cli(home, 'accounts', 'login', f'{agent}-{name}')
            assert process.returncode == 0, process.stderr
            consumed = run_cli(home, 'run', '--agent', agent, '--account', f'{agent}-{name}',
                               '--model', 'synthetic-model', '--cwd', str(tmp_path),
                               '--prompt', 'only synthetic marker', '--json')
            assert consumed.returncode == 0, consumed.stdout + consumed.stderr
            assert result(consumed)['response'] == f'{home / "profiles" / (agent + "-" + name)}:synthetic-auth-marker'
    store = Store(home)
    try:
        assert all(row['identity'] == 'unverified' for row in account_rows(store))
        assert all(row['verification']['status'] == 'authenticated' for row in account_rows(store))
    finally:
        store.close()
    recorded = [json.loads(line) for line in events.read_text().splitlines()]
    for agent in LOGIN_ARGS:
        logins = [r for r in recorded if f'/profiles/{agent}-' in (r['profile'] or '') and r['argv'] == POLICY_ARGS[agent] + list(LOGIN_ARGS[agent])]
        assert [r['seen_marker'] for r in logins] == [False, False, True]


def test_login_environment_drops_provider_secrets(tmp_path, fake_login, monkeypatch):
    script, events = fake_login
    home = tmp_path / 'state'
    add_account(home, 'codex', script)
    for name in ('DEEPSEEK_API_KEY', 'OPENAI_API_KEY', 'KILO_API_KEY', 'GOOSE_API_KEY', 'DSH_BASE_URL'):
        monkeypatch.setenv(name, 'synthetic-secret')
    assert run_cli(home, 'accounts', 'login', 'current').returncode == 0
    for line in events.read_text().splitlines():
        env = json.loads(line)['env']
        assert all(env[n] is None for n in ('DEEPSEEK_API_KEY', 'OPENAI_API_KEY', 'KILO_API_KEY', 'GOOSE_API_KEY', 'DSH_BASE_URL'))


def test_login_rejects_busy_disabled_missing_and_retired(tmp_path, fake_login):
    script, _ = fake_login
    home = tmp_path / 'state'
    add_account(home, 'claude', script)
    store = Store(home)
    try:
        _, lease = store.reserve('claude', 'auth', 'current')
        process = run_cli(home, 'accounts', 'login', 'current')
        assert result(process)['error']['code'] == 'account_busy'
        store.release(lease)
        store.set_enabled('current', False)
        assert result(run_cli(home, 'accounts', 'login', 'current'))['error']['code'] == 'account_disabled'
        assert result(run_cli(home, 'accounts', 'login', 'missing'))['error']['code'] == 'account_not_found'
        assert result(run_cli(home, 'accounts', 'add', '--agent', 'droid', '--current'))['error']['code'] == 'unknown_agent'
    finally:
        store.close()


def test_missing_executable_has_actionable_error_without_lease(tmp_path):
    home = tmp_path / 'state'
    add_account(home, 'codex', tmp_path / 'not-installed')
    process = run_cli(home, 'accounts', 'login', 'current')
    assert process.returncode == 69
    assert result(process)['error']['code'] == 'agent_not_installed'
    store = Store(home)
    try:
        assert not store.inflight()
    finally:
        store.close()


def test_codex_terminal_interrupt_cleans_owned_login(tmp_path):
    home, ready = tmp_path / 'state', tmp_path / 'pid'
    binary = tmp_path / 'synthetic-codex'
    binary.write_text(f'#!{sys.executable}\nimport os,time\n'
                      f'open({str(ready)!r},"w").write(str(os.getpid()))\ntime.sleep(30)\n')
    binary.chmod(0o700)
    add_account(home, 'codex', binary)
    process = subprocess.Popen([sys.executable, '-m', 'seatmux', '--home', str(home),
                                'accounts', 'login', 'current'],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert ready.exists()
        process.send_signal(signal.SIGINT)
        out, err = process.communicate(timeout=5)
        assert process.returncode == 130, out + err
        stat = Path(f'/proc/{int(ready.read_text())}/stat')
        assert not stat.exists() or stat.read_text().split()[2] == 'Z'
        store = Store(home)
        try:
            assert not store.inflight()
        finally:
            store.close()
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
