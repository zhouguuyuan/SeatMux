import json

import pytest


@pytest.fixture
def fake_agent(tmp_path):
    script = tmp_path / "official-cli-fixture"
    script.write_text(
        "#!/usr/bin/env python3\n"
        + r"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if '--version' in args:
    print('fixture-cli 1.0')
    raise SystemExit(0)
if args == ['acp']:
    def reply(ident, value):
        print(json.dumps({'jsonrpc':'2.0','id':ident,'result':value}),flush=True)
    for line in sys.stdin:
        r=json.loads(line); method=r.get('method'); ident=r.get('id'); value={}
        if ident is None: continue
        if method=='initialize':
            value={'protocolVersion':1,'agentCapabilities':{},'authMethods':[{'id':'oauth-personal','name':'Google'}]}
        elif method=='session/new':
            value={'sessionId':'test-session','configOptions':[{'id':'model','name':'Model','category':'model','type':'select','currentValue':'gemini-test','options':[{'value':'gemini-test','name':'Gemini'}]}]}
        elif method=='session/set_config_option':
            value={'configOptions':[]}
        elif method=='session/prompt':
            text=r['params']['prompt'][0]['text']
            print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'test-session','update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':text}}}}),flush=True)
            value={'stopReason':'end_turn'}
        reply(ident,value)
    raise SystemExit(0)
if args[-2:] == ['auth', 'status']:
    print(json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty',
                      'configDirectory': os.environ['CLAUDE_CONFIG_DIR']}))
    raise SystemExit(0)
if args[-2:] == ['login', 'status']:
    print('Logged in using ChatGPT', file=sys.stderr)
    raise SystemExit(0)
if '/usage' in args:
    groups = {f'{group}-{window}': {'remaining_fraction': .7}
              for group in ('gemini', '3p') for window in ('5h', 'weekly')}
    print(json.dumps({'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': groups}}}))
    raise SystemExit(0)
prompt = next((arg.split('=',1)[1] for arg in args if arg.startswith('--print=')), None)
if prompt is None:
    prompt = sys.stdin.read()
if prompt == 'REPORT_PROFILE':
    prompt = os.environ.get('CODEX_HOME', '')
if 'FAIL_NATIVE' in prompt:
    print('request rejected', file=sys.stderr)
    raise SystemExit(23)
if 'BAD_JSON' in prompt:
    print('not a JSON result')
    raise SystemExit(0)
if 'SOFT_ERROR' in prompt:
    print(json.dumps({'status': 'ERROR', 'error': 'denied'}))
    raise SystemExit(0)
if 'exec' in args:
    print(json.dumps({'type':'thread.started','thread_id':'test-session'}))
    print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':prompt}}))
    print(json.dumps({'type':'turn.completed','usage':{'input_tokens':12,'output_tokens':4}}))
else:
    print(json.dumps({'status':'SUCCESS','response':prompt,'conversation_id':'test-session',
                      'usage':{'input_tokens':12,'output_tokens':4}}))
"""
    )
    script.chmod(0o700)
    return str(script)


@pytest.fixture
def oauth_account(tmp_path, fake_agent):
    from seatmux.adapters.agy_isolation import validate_profile
    from seatmux.operations import register_account
    from seatmux.store import Store

    def create(agent, name="one"):
        store = Store(tmp_path / "state")
        try:
            account = register_account(store, agent, name=name, executable=fake_agent)
            validate_profile(account, store.home, create=True)
            return account
        finally:
            store.close()
    return create


@pytest.fixture
def quota_payload():
    def payload(gemini=(0.8, 0.6), other=(0.3, 0.2)):
        groups = {}
        for group, values in (("gemini", gemini), ("3p", other)):
            for window, value in zip(("5h", "weekly"), values, strict=True):
                groups[f"{group}-{window}"] = {"remaining_fraction": value}
        return json.dumps(
            {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": groups}}}
        )

    return payload
