import json
import sys

import pytest


@pytest.fixture
def fake_agent(tmp_path):
    script = tmp_path / "official-cli-fixture"
    script.write_text(
        f"#!{sys.executable}\n"
        + r"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if '--version' in args:
    print('fixture-cli 1.0')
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
