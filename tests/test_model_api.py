import asyncio
import json
import os
import signal

import pytest
from fastapi.testclient import TestClient

from seatmux import model_api
from seatmux.models import Account, QuotaSnapshot, QuotaWindow, SeatMuxError
from seatmux.store import Store
from seatmux.web import create_app

ACP = r'''#!/usr/bin/env python3
import json, os, sys, time, urllib.request
from pathlib import Path

if any('/usage' in arg for arg in sys.argv):
    groups = {f'{g}-{w}':{'remaining_fraction':.7} for g in ('gemini','3p') for w in ('5h','weekly')}
    print(json.dumps({'status':'SUCCESS','command':{'name':'usage','data':{'groups':groups}}}))
    raise SystemExit(0)

def send(x):
    print(json.dumps(x), flush=True)
def reply(i, result):
    send({'jsonrpc':'2.0','id':i,'result':result})
def text(value):
    send({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'s','update':{
        'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':value}}}})
server = None
for line in sys.stdin:
    r = json.loads(line); method = r.get('method'); i = r.get('id'); p = r.get('params',{})
    if i is None: continue
    if method == 'initialize':
        reply(i, {'protocolVersion':1,'agentCapabilities':{},'authMethods':[{'id':'oauth-personal','name':'Personal'}]})
    elif method == 'authenticate':
        reply(i, {})
    elif method == 'session/new':
        server = (p.get('mcpServers') or [None])[0]
        reply(i, {'sessionId':'s','configOptions':[{'id':'model','name':'Model','category':'model','type':'select',
            'currentValue':'gemini-test','options':[{'value':'gemini-test','name':'Test'}]}]})
    elif method == 'session/set_config_option':
        reply(i, {'configOptions':[]})
    elif method == 'session/prompt':
        with open(os.environ['FAKE_LOG'],'a') as out:
            out.write(str(os.getpid())+'\n')
        raw = p['prompt'][0]['text']
        history = json.loads(raw.split('\n',1)[1])['messages'] if raw.startswith('Continue the following structured') else None
        last = history[-1] if history else {'role':'user','content':raw}
        content = last['content']
        if content == 'WAIT': time.sleep(60)
        if content in ('DENY', 'DENY_SECRET'):
            title = 'curl --password synthetic-secret-must-not-be-echoed' if content == 'DENY_SECRET' else 'native'
            send({'jsonrpc':'2.0','id':'permission','method':'session/request_permission','params':{
                'sessionId':'s','toolCall':{'toolCallId':'x','title':title,'name':'run_shell_command'},
                'options':[{'optionId':'allow','name':'Allow','kind':'allow_once'}]}})
            for answer in sys.stdin:
                if json.loads(answer).get('id') == 'permission': break
        if content == 'STREAM_ERROR':
            text('partial')
            send({'jsonrpc':'2.0','id':i,'error':{'code':-32000,'message':'synthetic failure'}})
            continue
        if content == 'CRASH':
            text('not-success')
            os._exit(9)
        if content == 'discover-tools':
            headers = {h['name']:h['value'] for h in server['headers']}
            def mcp(method, params):
                data = json.dumps({'jsonrpc':'2.0','id':1,'method':method,'params':params}).encode()
                req = urllib.request.Request(server['url'], data=data, headers=headers)
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as response:
                    return json.load(response)['result']
            definitions = mcp('tools/list', {})['tools']
            eager = {t['name'] for t in definitions if t.get('_meta',{}).get('antigravity/alwaysLoad')}
            assert eager == {'tool_catalog','tool_dispatch'}, eager
            # Simulate agy reading the tool schema before eager relay, without requesting native file permissions.
            for name in ('tool_catalog', 'tool_dispatch'):
                send({'jsonrpc':'2.0','id':'permission','method':'session/request_permission','params':{
                    'sessionId':'s','toolCall':{'toolCallId':name,'title':name,'name':'mcp_seatmux_'+name},
                    'options':[{'optionId':'allow','name':'Allow','kind':'allow_once'}]}})
                for answer in sys.stdin:
                    answer = json.loads(answer)
                    if answer.get('id') == 'permission':
                        assert answer['result']['outcome']['outcome'] == 'selected', answer
                        break
            schema = json.loads(mcp('tools/call', {'name':'tool_catalog','arguments':{'names':['Read']}})['content'][0]['text'])
            assert schema['tools'][0]['name'] == 'Read' and schema['tools'][0]['input_schema']['type'] == 'object'
        if content in ('tools', 'discover-tools') or (last['role']=='tool' and content.startswith('step:') and int(content[5:]) < 29):
            step = 0 if content in ('tools', 'discover-tools') else int(content[5:])+1
            params = ({'name':'tool_dispatch','arguments':{'name':'Read','arguments':{'step':step}}}
                      if content == 'discover-tools' else {'name':'t0','arguments':{'step':step}})
            data = json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call', 'params':params}).encode()
            headers = {h['name']:h['value'] for h in server['headers']}
            req = urllib.request.Request(server['url'], data=data, headers=headers)
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as response:
                    result = json.load(response)['result']
                if result and result.get('content'):
                    text('result:' + result['content'][0]['text'])
                    reply(i, {'stopReason':'end_turn'})
            except Exception:
                pass
            continue
        text('done:' + content)
        reply(i, {'stopReason':'end_turn','usage':{'inputTokens':5,'outputTokens':4,'totalTokens':9}})
'''


@pytest.fixture
def model_gateway(tmp_path, monkeypatch):
    from seatmux import messages, selector
    from seatmux.adapters import agy_isolation, native, registry

    executable, log = tmp_path / "fake-acp", tmp_path / "prompts"
    executable.write_text(ACP)
    executable.chmod(0o700)
    home = tmp_path / "state"
    profile = home / "profiles" / "one"
    profile.mkdir(parents=True, mode=0o700)
    store = Store(home)
    store.add_account(Account("one", "antigravity", str(profile), str(executable), max_parallel=0))
    store.save_quota(QuotaSnapshot("one", "gemini", (QuotaWindow("weekly", .8),), ttl=3600))
    store.close()
    from seatmux.settings import update_settings
    # Synthetic CLIs have no real credentials; quota tests must explicitly use CLI rather than production read-only HTTP.
    update_settings(home, {"quota_transport": "cli"})
    # Only the local fake omits production bwrap; actual ACP, MCP, OAuth handshakes, and leases remain exercised.
    monkeypatch.setattr(messages, "validate_account", lambda *a, **kw: None)
    monkeypatch.setattr(selector, "validate_account", lambda *a, **kw: None)
    monkeypatch.setattr(registry, "validate_account", lambda *a, **kw: None)
    monkeypatch.setattr(native, "validate_account", lambda *a, **kw: None)

    def launch(account, argv, **kw):
        return argv, {"PATH": os.environ["PATH"], "FAKE_LOG": str(log)}, kw.get("workspace") or str(home)

    monkeypatch.setattr(messages, "prepare_agy_launch", launch)
    monkeypatch.setattr(agy_isolation, "prepare_agy_launch", launch)
    app = create_app(home, port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client, home, log, app
    store = Store(home)
    assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
    store.close()
    if log.exists():
        for pid in set(log.read_text().splitlines()):
            with pytest.raises(ProcessLookupError):
                os.kill(int(pid), 0)


def request(text="hello", **extra):
    return {"model": "agy/gemini-test", "messages": [{"role": "user", "content": text}], **extra}


TOOLS = [{"type": "function", "function": {"name": "Read", "parameters": {"type": "object"}}}]


@pytest.mark.parametrize("change,code", [
    ({"max_completion_tokens": 100}, "unsupported_parameter"),
    ({"temperature": 0}, "unsupported_parameter"),
    ({"model": "codex/model"}, "unsupported_backend"),
    ({"messages": [{"role": "tool", "tool_call_id": "unknown", "content": "x"}]}, "invalid_request"),
    ({"messages": [{"role": "user", "content": [{"type": "image_url"}]}]}, "invalid_request"),
    ({"tool_choice": "required"}, "unsupported_parameter"),
])
def test_unsupported_or_invalid_model_inputs_fail_before_work(change, code):
    with pytest.raises(SeatMuxError) as caught:
        model_api.parse_chat(request(**change))
    assert caught.value.code == code


def test_json_model_request_uses_real_acp_and_reports_usage(model_gateway):
    client, home, log, app = model_gateway
    response = client.post("/v1/chat/completions", json=request())
    assert response.status_code == 200, response.text
    value = response.json()
    assert value["choices"][0]["message"]["content"] == "done:hello"
    assert value["choices"][0]["finish_reason"] == "stop"
    assert value["usage"] == {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9}
    assert value["seatmux"]["stop_reason"] == "end_turn"
    assert value["seatmux"]["native_exit_code"] in (0, -signal.SIGTERM)
    assert len(log.read_text().splitlines()) == 1
    assert not hasattr(app.state, "sessions")


def test_chat_freezes_compact_history_once_without_changing_tool_arguments():
    from seatmux.model_api import parse_chat

    messages = [{"role": "user", "content": "中文  🚀"},
                {"role": "assistant", "tool_calls": [{"type": "function", "id": "c1",
                 "function": {"name": "Read", "arguments": '{"path": "a, b: c"}'}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "line 1\nline 2"}]
    original = json.dumps({"messages": messages}, ensure_ascii=False)
    chat = parse_chat({"model": "agy/gemini-test", "messages": messages})
    messages[0]["content"] = "changed"
    history = chat.initial()["prompt"].split("\n", 1)[1]
    assert json.loads(history) == json.loads(original)
    assert len(history) < len(original)


def test_single_tool_yield_has_no_waiting_native_process(model_gateway):
    client, home, log, app = model_gateway
    response = client.post("/v1/chat/completions", json=request("tools", tools=TOOLS, timeout=2))
    assert response.status_code == 200, response.text
    value = response.json()
    assert value["choices"][0]["finish_reason"] == "tool_calls"
    assert value["seatmux"]["stop_reason"] is None
    assert value["seatmux"]["process_cleanup"] in ("exited", "terminated")


def test_discovery_to_dispatch_uses_same_acp_without_native_file_permissions(model_gateway):
    client, home, log, app = model_gateway
    response = client.post("/v1/chat/completions", json=request("discover-tools", tools=TOOLS, timeout=3))
    assert response.status_code == 200, response.text
    value = response.json()
    assert value["choices"][0]["finish_reason"] == "tool_calls"
    call = value["choices"][0]["message"]["tool_calls"][0]
    assert call["function"]["name"] == "Read"
    assert json.loads(call["function"]["arguments"]) == {"step": 0}
    assert len(log.read_text().splitlines()) == 1


def test_thirty_tool_rounds_rebuild_history_with_no_live_sessions(model_gateway):
    client, home, log, app = model_gateway
    body = request("tools", tools=TOOLS)
    for index in range(30):
        response = client.post("/v1/chat/completions", json=body)
        assert response.status_code == 200, response.text
        value = response.json()
        choice = value["choices"][0]
        assert choice["finish_reason"] == "tool_calls"
        call = choice["message"]["tool_calls"][0]
        assert call["function"]["name"] == "Read"
        assert json.loads(call["function"]["arguments"]) == {"step": index}
        assert value["seatmux"]["status"] == "tool_use"
        assert value["seatmux"]["stop_reason"] is None
        body["messages"] += [choice["message"], {"role": "tool", "tool_call_id": call["id"], "content": f"step:{index}"}]
        store = Store(home)
        assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
        store.close()
    response = client.post("/v1/chat/completions", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "done:step:29"
    assert len(set(log.read_text().splitlines())) == 31
    assert not hasattr(app.state, "sessions")


def test_streaming_text_and_tools_finish_only_after_cleanup(model_gateway):
    client, home, log, app = model_gateway
    text = client.post("/v1/chat/completions", json=request(stream=True, stream_options={"include_usage": True}))
    assert text.status_code == 200, text.text
    assert text.headers["x-seatmux-mode"] == "stateless"
    events = [json.loads(line[6:]) for line in text.text.splitlines() if line.startswith("data: {")]
    assert any(event.get("usage", {}).get("total_tokens") == 9 for event in events)
    assert any(event["choices"] and event["choices"][0]["delta"].get("content") == "done:hello" for event in events)
    assert text.text.endswith("data: [DONE]\n\n")
    tools = client.post("/v1/chat/completions", json=request("tools", tools=TOOLS, stream=True))
    assert tools.status_code == 200 and '"finish_reason": "tool_calls"' in tools.text
    assert '"stop_reason": null' in tools.text
    store = Store(home)
    assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
    store.close()


@pytest.mark.parametrize("content", ["DENY", "CRASH", "STREAM_ERROR"])
def test_runtime_errors_never_emit_success_end(model_gateway, content):
    client, home, log, app = model_gateway
    response = client.post("/v1/chat/completions", json=request(content, stream=True))
    if response.status_code == 200:
        assert '"error"' in response.text and "[DONE]" not in response.text
    else:
        assert response.status_code >= 400
    assert len(log.read_text().splitlines()) == 1
    store = Store(home)
    try:
        history = store.run_history()
        assert history["total"] == 1
        row = history["runs"][0]
        assert row["status"] == "error" and row["account"] == "one"
        assert row["duration"] > 0 and row["native_exit_code"] is not None
        assert "response" not in row and "prompt" not in row
    finally:
        store.close()


@pytest.mark.parametrize("stream", [False, True])
def test_denied_tool_title_is_not_echoed_to_model_api(model_gateway, stream):
    client, home, log, app = model_gateway
    response = client.post("/v1/chat/completions", json=request("DENY_SECRET", stream=stream))
    assert "permission_required" in response.text and "run_shell_command" in response.text
    assert "synthetic-secret-must-not-be-echoed" not in response.text
    assert "[DONE]" not in response.text
    if not stream:
        assert response.status_code >= 400


def test_model_deadline_reaps_fake_process_and_lease(model_gateway):
    client, home, log, app = model_gateway
    response = client.post("/v1/chat/completions", json=request("WAIT", timeout=.2))
    assert response.status_code == 504, response.text
    store = Store(home)
    assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
    store.close()


@pytest.mark.asyncio
async def test_shutdown_and_repeated_cancel_wait_for_model_cleanup(tmp_path, monkeypatch):
    from seatmux.gateway import stream_result
    from seatmux.web import Jobs

    jobs = Jobs(tmp_path / "state")
    entered, cleaned = asyncio.Event(), asyncio.Event()

    async def operation(store):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    key = jobs.start("model", operation)["id"]
    await entered.wait()
    stream = stream_result(model_api.parse_chat(request(stream=True)), "id", jobs, key,
                           asyncio.Queue(), asyncio.get_running_loop().time() + 1)
    await anext(stream)
    await stream.aclose()
    assert cleaned.is_set() and jobs.counts["running"] == 0
    await jobs.close()


@pytest.mark.asyncio
async def test_stream_disconnect_cleanup_survives_asgi_cancel_scope(tmp_path):
    import anyio

    from seatmux.gateway import stream_result
    from seatmux.web import Jobs

    jobs = Jobs(tmp_path / "state")
    entered, cleaned = asyncio.Event(), asyncio.Event()

    async def operation(store):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(.01)
            cleaned.set()

    key = jobs.start("model", operation)["id"]
    await entered.wait()
    stream = stream_result(model_api.parse_chat(request(stream=True)), "id", jobs, key,
                           asyncio.Queue(), asyncio.get_running_loop().time() + 1)
    await anext(stream)
    try:
        with anyio.CancelScope() as scope:
            scope.cancel()
            await stream.aclose()
        assert cleaned.is_set() and jobs.counts["running"] == 0
    finally:
        await jobs.close()


def test_one_task_request_refreshes_empty_quota_internally(model_gateway):
    client, home, log, app = model_gateway
    project = home.parent / "project"
    project.mkdir()
    store = Store(home)
    store.db.execute("delete from quotas")
    store.close()
    response = client.post("/v1/tasks", json={"prompt": "hello", "cwd": str(project), "model": "gemini-test"})
    assert response.status_code == 200, response.text
    assert response.json()["response"] == "done:hello"
    assert response.json()["account"] == "one"
    store = Store(home)
    quota = store.quota("one", "gemini")
    assert quota.available() and quota.headroom == .7
    assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
    store.close()


@pytest.mark.parametrize("arguments", ['{"x":NaN}', '{"x":Infinity}', '{"x":-Infinity}'])
def test_history_tool_arguments_reject_nonfinite_json(arguments):
    history = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call-1", "type": "function",
         "function": {"name": "Read", "arguments": arguments}}]},
        {"role": "tool", "tool_call_id": "call-1", "content": "done"},
    ]
    with pytest.raises(SeatMuxError, match="valid JSON"):
        model_api.parse_chat(request(messages=history))


def test_legacy_model_session_keeps_tool_future_until_result(model_gateway):
    from seatmux.messages import execute_model

    client, home, log, app = model_gateway

    async def run():
        reader, events = asyncio.StreamReader(), []

        def emit(event):
            events.append(event)
            if event["type"] == "tool":
                reader.feed_data((json.dumps({"type": "tool_result", "id": event["id"],
                                             "content": "caller-result"}) + "\n").encode())

        store = Store(home)
        try:
            result = await execute_model(store, {"model": "gemini-test", "prompt": "tools",
                "tools": [{"name": "Read", "input_schema": {"type": "object"}}], "timeout": 2}, reader, emit)
            assert result.status == "success" and result.stop_reason == "end_turn"
            assert result.response == "result:caller-result"
            assert [e["type"] for e in events] == ["ready", "tool", "text"]
            assert not store.inflight()
        finally:
            store.close()

    asyncio.run(run())


@pytest.mark.parametrize("command", [None, [], 1, "tool_result",
    {"type": "tool_result", "id": []}, {"type": "tool_result", "id": {}}])
def test_legacy_model_session_bad_command_cleans_process_and_lease(model_gateway, command):
    from seatmux.messages import execute_model

    client, home, log, app = model_gateway

    async def run():
        reader = asyncio.StreamReader()

        def emit(event):
            if event["type"] == "tool":
                reader.feed_data((json.dumps(command) + "\n").encode())

        store = Store(home)
        try:
            with pytest.raises(ValueError):
                await execute_model(store, {"model": "gemini-test", "prompt": "tools",
                    "tools": [{"name": "Read", "input_schema": {"type": "object"}}], "timeout": 2}, reader, emit)
            assert not store.inflight()
            history = store.run_history()
            assert history["total"] == 1 and history["runs"][0]["status"] == "error"
            for pid in log.read_text().splitlines():
                with pytest.raises(ProcessLookupError):
                    os.kill(int(pid), 0)
        finally:
            store.close()

    asyncio.run(run())


@pytest.mark.parametrize("cancel_mode", ["task", "command", "disconnect"])
def test_cancelled_model_attempt_keeps_summary_without_body(model_gateway, cancel_mode):
    from seatmux.messages import execute_model

    client, home, log, app = model_gateway

    async def run():
        ready = asyncio.Event()
        store = Store(home)
        reader = asyncio.StreamReader()
        task = asyncio.create_task(execute_model(store,
            {"model": "gemini-test", "prompt": "WAIT", "timeout": 5}, reader,
            lambda event: ready.set() if event["type"] == "ready" else None))
        try:
            await asyncio.wait_for(ready.wait(), 3)
            if cancel_mode == "task":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                if cancel_mode == "command":
                    reader.feed_data(b'{"type":"cancel"}\n')
                else:
                    reader.feed_eof()
                with pytest.raises(SeatMuxError) as error:
                    await task
                assert error.value.code == "cancelled"
            assert not store.inflight()
            history = store.run_history()
            assert history["total"] == 1
            row = history["runs"][0]
            assert row["status"] == "cancelled" and row["account"] == "one"
            assert row["native_exit_code"] in (0, -signal.SIGTERM)
            assert row["duration"] > 0
            assert "response" not in row and "prompt" not in row
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            store.close()

    asyncio.run(run())


def test_two_interleaved_tool_histories_have_no_affinity(model_gateway):
    client, home, log, app = model_gateway
    bodies = [request("tools", tools=TOOLS), request("tools", tools=TOOLS)]
    ids = []
    for body in bodies:
        response = client.post("/v1/chat/completions", json=body)
        assert response.status_code == 200, response.text
        message = response.json()["choices"][0]["message"]
        ident = message["tool_calls"][0]["id"]
        ids.append(ident)
        body["messages"] += [message, {"role": "tool", "tool_call_id": ident, "content": "result:" + ident}]
    assert ids[0] != ids[1]
    for body, ident in zip(reversed(bodies), reversed(ids), strict=True):
        response = client.post("/v1/chat/completions", json=body)
        assert response.json()["choices"][0]["message"]["content"] == "done:result:" + ident
    assert len(set(log.read_text().splitlines())) == 4


def test_equivalent_message_envelopes_render_the_same_model_prompt():
    left = model_api.parse_chat(request(messages=[{"role": "user", "content": "😀"}]))
    right = model_api.parse_chat(request(messages=[{"content": "😀", "role": "user"}]))
    assert left.initial()["prompt"] == right.initial()["prompt"]
