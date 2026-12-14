"""OAuth-only negative controls exercise operations with synthetic CLIs, never providers."""
import json
import sys
import time
from dataclasses import replace

import pytest

from seatmux.adapters.agy_isolation import validate_profile
from seatmux.adapters.registry import get_agent, validate_account
from seatmux.models import Account, RunRequest, SeatMuxError
from seatmux.operations import register_account, run_request
from seatmux.runtime import build_environment, validate_oauth_config
from seatmux.store import Store
from seatmux.verification import oauth_accepted, public_verification, snapshot, verify_account


def fixture_account(store, tmp_path, agent, method):
    consumed = tmp_path / 'consumed'
    binary = tmp_path / 'synthetic-cli'
    binary.write_text(f'#!{sys.executable}\n' +
        'import json,os,sys\nfrom pathlib import Path\n'
        'args=sys.argv[1:]\n'
        "if args[-2:]==['auth','status']:\n"
        f" print(json.dumps({{'loggedIn':True,'authMethod':{method!r},'apiProvider':'firstParty',"
        "'configDirectory':os.environ['CLAUDE_CONFIG_DIR']}))\n raise SystemExit(0)\n"
        "if args[-2:]==['login','status']:\n"
        f" print({('Logged in using ' + method)!r},file=sys.stderr)\n raise SystemExit(0)\n"
        f"Path({str(consumed)!r}).write_text(sys.stdin.read())\n"
        "if 'exec' in args:\n"
        " print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'ok'}}))\n"
        " print(json.dumps({'type':'turn.completed'}))\n"
        "else: print(json.dumps({'type':'result','result':'ok'}))\n")
    binary.chmod(0o700)
    account = register_account(store, agent, name='one', executable=str(binary))
    validate_profile(account, store.home, create=True)
    return account, consumed


@pytest.mark.parametrize('agent,method,allowed', [
    ('claude', 'claude.ai', True), ('claude', 'api_key', False),
    ('claude', 'api_key_helper', False), ('claude', 'third_party', False),
    ('claude', 'oauth_token', False), ('claude', 'console', False),
    ('codex', 'ChatGPT', True), ('codex', 'an API key - synthetic', False),
    ('codex', 'workload identity', False), ('codex', 'access token', False),
    ('codex', 'personal access token', False),
])
async def test_run_checks_real_method_before_delivering_prompt(tmp_path, agent, method, allowed):
    store = Store(tmp_path / 'state')
    try:
        account, consumed = fixture_account(store, tmp_path, agent, method)
        result = await run_request(store, RunRequest(agent, 'business-prompt', account=account.name,
                                                     cwd=str(tmp_path), timeout=5))
        assert (result.status == 'success') is allowed
        assert consumed.exists() is allowed
        if allowed:
            assert consumed.read_text() == 'business-prompt'
        else:
            assert result.error['code'] == 'auth_mode_forbidden'
        assert not store.inflight()
        assert store.run_history()['total'] == 1
    finally:
        store.close()


def test_old_successes_cannot_authorize_new_policy():
    for method in ('api_key', 'chatgpt', 'official-session', 'claude.ai'):
        old = {'status':'authenticated', 'auth_method':method, 'checked_at':time.time(), 'ttl':300}
        assert not oauth_accepted(old)
        assert not public_verification(old)['fresh']
    assert oauth_accepted(snapshot('authenticated', checked_at=time.time(), auth_method='chatgpt'))


@pytest.mark.parametrize('name', [
    'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_PROFILE', 'ANTHROPIC_BASE_URL',
    'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY',
    'CLAUDE_CODE_BARE', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CONFIG_DIR',
    'OPENAI_API_KEY', 'OPENAI_BASE_URL', 'CODEX_HOME', 'CODEX_ACCESS_TOKEN',
    'AGY_ADC_AUTH', 'GOOGLE_APPLICATION_CREDENTIALS', 'GEMINI_API_KEY', 'AWS_PROFILE',
])
def test_provider_selectors_cannot_leak_from_parent(name):
    account = Account('one','claude',profile='/isolated/profile')
    env = build_environment(get_agent('claude'), account, {name:'synthetic', 'HTTPS_PROXY':'http://proxy'})
    assert env.get(name) != 'synthetic'
    assert env['CLAUDE_CONFIG_DIR'] == '/isolated/profile'
    assert env['HTTPS_PROXY'] == 'http://proxy'
    with pytest.raises(SeatMuxError, match='does not accept authentication environment overrides'):
        build_environment(get_agent('claude'), replace(account, allowed_env=(name,)), {name:'synthetic'})


@pytest.mark.parametrize('setting', ['model_provider="custom"', 'chatgpt_base_url="https://synthetic.invalid"'])
async def test_project_routing_cannot_override_official_oauth(tmp_path, setting):
    store = Store(tmp_path / 'state')
    try:
        account, consumed = fixture_account(store, tmp_path, 'codex', 'ChatGPT')
        config = tmp_path / '.codex/config.toml'
        config.parent.mkdir()
        config.write_text(setting)
        with pytest.raises(SeatMuxError) as exc:
            await run_request(store, RunRequest('codex', 'never-send', account=account.name,
                                                cwd=str(tmp_path), timeout=5))
        assert exc.value.code == 'oauth_config_conflict'
        assert not consumed.exists() and not store.inflight()
    finally:
        store.close()


async def test_old_current_is_readable_but_never_started(tmp_path):
    store = Store(tmp_path / 'state')
    try:
        store.add_account(Account('old', 'claude', mode='current', executable='/not-executed'))
        assert store.account('old').mode == 'current'
        result = await verify_account(store, 'old')
        assert result['error']['code'] == 'oauth_profile_required'
        with pytest.raises(SeatMuxError) as exc:
            await run_request(store, RunRequest('claude', 'never-send', account='old', cwd=str(tmp_path)))
        assert exc.value.code == 'oauth_profile_required'
        assert not store.inflight()
        with pytest.raises(SeatMuxError):
            register_account(store, 'claude', name='new', mode='current')
    finally:
        store.close()


@pytest.mark.parametrize('agent,relative,payload', [
    ('codex','config.toml','model_provider="custom"'),
    ('codex','config.toml','chatgpt_base_url="https://synthetic.invalid"'),
    ('codex','config.toml','forced_login_method="api"'),
    ('antigravity','.gemini/antigravity-cli/settings.json','{"modelProvider":"gemini"}'),
    ('antigravity','.gemini/antigravity-cli/settings.json','{"auth":{"type":"agent-platform"}}'),
    ('antigravity','.gemini/antigravity-cli/settings.json','{"useG1Credits":true}'),
    ('antigravity','.gemini/config/config.json','{"userSettings":{"enableAdc":true}}'),
])
def test_persisted_non_oauth_routes_rejected(tmp_path, agent, relative, payload):
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload)
    with pytest.raises(SeatMuxError) as exc:
        validate_oauth_config(get_agent(agent), Account('one',agent,profile=str(tmp_path)))
    assert exc.value.code == 'oauth_config_conflict'


async def test_symlink_profile_cannot_alias_host(tmp_path):
    store = Store(tmp_path / 'state')
    try:
        account = register_account(store, 'claude', name='one')
        target = tmp_path / 'host-credentials'
        target.mkdir(mode=0o700)
        (store.home / 'profiles').mkdir()
        from pathlib import Path
        Path(account.profile).symlink_to(target, target_is_directory=True)
        with pytest.raises(SeatMuxError):
            validate_account(get_agent('claude'), account, state_home=store.home)
    finally:
        store.close()


@pytest.mark.parametrize('accepted', [True, False])
async def test_agy_authenticate_precedes_prompt_in_same_process(tmp_path, monkeypatch, accepted):
    import seatmux.adapters.agy_isolation as isolation

    events, binary = tmp_path / 'events', tmp_path / 'synthetic-acp'
    binary.write_text(f'#!{sys.executable}\n' +
        'import json,sys\nfrom pathlib import Path\n'
        'for line in sys.stdin:\n'
        ' r=json.loads(line); m=r.get("method"); ident=r.get("id")\n'
        f' with Path({str(events)!r}).open("a") as f: f.write(json.dumps(r)+"\\n")\n'
        ' if ident is None: continue\n'
        ' value={}\n'
        ' if m=="initialize": value={"protocolVersion":r["params"]["protocolVersion"],'
        '"agentCapabilities":{},"authMethods":[{"id":"oauth-personal","name":"Google"}]}\n'
        f' if m=="authenticate" and not {accepted!r}:\n'
        '  print(json.dumps({"jsonrpc":"2.0","id":ident,"error":{"code":-32000,"message":"not logged in"}}),flush=True); continue\n'
        ' if m=="session/new": value={"sessionId":"synthetic"}\n'
        ' if m=="session/prompt": value={"stopReason":"end_turn"}\n'
        ' print(json.dumps({"jsonrpc":"2.0","id":ident,"result":value}),flush=True)\n')
    binary.chmod(0o700)
    monkeypatch.setattr(isolation, 'available', lambda: True)
    monkeypatch.setattr(isolation, 'prepare_agy_launch', lambda a, argv, **kw: (argv, {}, str(tmp_path)))
    store = Store(tmp_path / 'state')
    try:
        account = register_account(store,'agy',name='one',executable=str(binary))
        validate_profile(account,store.home,create=True)
        result = await run_request(store,RunRequest('agy','business-prompt',account='one',cwd=str(tmp_path),timeout=5))
        rows = [json.loads(line) for line in events.read_text().splitlines()]
        methods = [r.get('method') for r in rows]
        auth = next(r for r in rows if r.get('method') == 'authenticate')
        assert auth['params']['methodId'] == 'oauth-personal'
        assert ('session/prompt' in methods) is accepted
        assert (result.status == 'success') is accepted
        if accepted:
            assert methods.index('authenticate') < methods.index('session/new') < methods.index('session/prompt')
        else:
            assert 'business-prompt' not in events.read_text()
        assert not store.inflight()
    finally:
        store.close()
