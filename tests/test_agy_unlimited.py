"""Real bwrap with synthetic OAuth ACP: three overlapping processes on one account, without provider access."""
import asyncio
import json
import subprocess
import sys
from dataclasses import replace

import pytest

from seatmux.adapters.agy_isolation import available
from seatmux.models import RunRequest, SeatMuxError
from seatmux.operations import register_account, run_request
from seatmux.store import Store


@pytest.fixture
def world(tmp_path):
    if not available():
        pytest.skip("Requires Linux/bwrap")
    store = Store(tmp_path / "state")
    binary = tmp_path / "fake-agy"
    binary.write_text('''#!/usr/bin/python3
import json, os, sys, time
from pathlib import Path
root=Path.home()/'.gemini/antigravity-cli'
assert root.stat().st_mode & 511 == 448
assert (root/'antigravity-oauth-token').read_text() == 'synthetic-only'
assert (root/'installation_id').read_text() == 'synthetic-installation'
assert (root/'settings.json').read_text() == '{}'
assert not (root/'conversations/canonical-old-task').exists()
try:
    (root/'installation_id').write_text('bad')
    raise AssertionError('identity must be readonly')
except OSError as e:
    assert e.errno == 30
if '/usage' in sys.argv:
    (root/'antigravity-oauth-token').write_text('synthetic-refreshed')
    groups={f'gemini-{w}':{'remaining_fraction':.8} for w in ('5h','weekly')}
    print(json.dumps({'status':'SUCCESS','command':{'name':'usage','data':{'groups':groups}}}))
    sys.exit(0)
authenticated=False
def reply(i,v): print(json.dumps({'jsonrpc':'2.0','id':i,'result':v}),flush=True)
for line in sys.stdin:
    r=json.loads(line); method=r.get('method'); i=r.get('id'); p=r.get('params',{})
    if method=='initialize':
        reply(i,{'protocolVersion':1,'agentCapabilities':{},'authMethods':[{'id':'oauth-personal','name':'Personal OAuth'}]})
    elif method=='authenticate':
        assert p['methodId']=='oauth-personal'; authenticated=True; reply(i,{})
    elif method=='session/new':
        assert authenticated
        reply(i,{'sessionId':'test-session'})
    elif method=='session/prompt':
        assert authenticated
        name=p['prompt'][0]['text']
        (root/'conversations').mkdir()
        (root/'conversations'/name).touch()
        start=time.monotonic(); Path('ready-'+name).touch()
        if name=='WAIT':
            import subprocess
            subprocess.Popen(['/usr/bin/python3','-c',"import time;from pathlib import Path;time.sleep(1);Path('escaped-child').touch()"])
            time.sleep(30)
        deadline=time.monotonic()+8
        while not Path('go').exists():
            assert time.monotonic()<deadline
            time.sleep(.01)
        text=json.dumps({'id':name,'start':start,'end':time.monotonic(),'conversations':sorted(x.name for x in (root/'conversations').iterdir())})
        print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'test-session','update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':text}}}}),flush=True)
        reply(i,{'stopReason':'end_turn'})
''')
    binary.chmod(0o700)
    account = register_account(store, "agy", name="one", executable=str(binary))
    data = store.home / "profiles/one/.gemini/antigravity-cli"
    data.mkdir(parents=True)
    (store.home / "profiles/one").chmod(0o700)
    token = data / "antigravity-oauth-token"
    token.write_text("synthetic-only")
    token.chmod(0o600)
    (data / "installation_id").write_text("synthetic-installation")
    (data / "settings.json").write_text("{}")
    (data / "conversations").mkdir()
    (data / "conversations/canonical-old-task").touch()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    yield store, account, workspace, token
    store.close()


async def test_isolation_denial_has_safe_error_and_real_exit(world):
    from pathlib import Path

    from seatmux.verification import verify_account

    store, account, _, _ = world
    Path(account.executable).write_text(
        '#!/usr/bin/python3\nimport sys\n'
        'print("bwrap: No permissions to create new namespace", file=sys.stderr)\n'
        'print("sensitive-authorization-url", file=sys.stderr)\nraise SystemExit(1)\n'
    )
    result = await verify_account(store, account.name)
    assert result["status"] == "error"
    assert result["error"]["code"] == "isolation_permission_denied"
    assert result["error"]["phase"] == "initialize"
    assert result["native_exit_code"] == 1
    assert "sensitive-authorization-url" not in json.dumps(result)
    assert not store.inflight()


async def test_private_auth_check_and_quota_overlap_running_generation(world):
    from pathlib import Path

    from seatmux.adapters.registry import get_agent
    from seatmux.operations import QuotaPool, protected_paths
    from seatmux.verification import verify_account

    store, account, workspace, token = world
    binary = Path(account.executable)
    binary.write_text(binary.read_text().replace(
        "(root/'antigravity-oauth-token').write_text('synthetic-refreshed')", "pass"))
    task = asyncio.create_task(run_request(store, RunRequest(
        "agy", "A", account=account.name, cwd=str(workspace), timeout=15)))
    pool = QuotaPool(store.home)
    try:
        await ready(workspace / "ready-A", [task])
        verification, quota = await asyncio.gather(
            verify_account(store, account.name),
            pool.query(get_agent("agy"), account, "gemini", protected_paths(store)),
        )
        assert not task.done()
        assert verification["oauth_verified"] and quota.error is None
        assert token.read_text() == "synthetic-only"
        assert sorted(p.name for p in (token.parent / "conversations").iterdir()) == ["canonical-old-task"]
        (workspace / "go").touch()
        assert (await task).status == "success"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await pool.close()
    assert not store.inflight()


def test_concrete_claude_project_mount_does_not_expose_host_credentials(world, tmp_path, monkeypatch):
    from seatmux.adapters import agy_isolation as isolation
    store, account, workspace, _ = world
    home = tmp_path / "synthetic-home"
    project = home / ".claude/AgentOS/project"
    project.mkdir(parents=True)
    private = home / ".claude/projects/private-session"
    private.mkdir(parents=True)
    monkeypatch.setattr(isolation, "_passwd_home", lambda: home)
    command, _, _ = isolation.prepare_agy_launch(
        account, [account.executable, "acp"], state_home=store.home,
        workspace=project, private_runtime=True,
    )
    assert ["--bind", str(project), str(project)] == command[command.index(str(project))-1:command.index(str(project))+2]
    assert str(home / ".claude") not in command
    for unsafe in (home, home / ".claude", private):
        with pytest.raises(SeatMuxError):
            isolation.prepare_agy_launch(account, [account.executable], state_home=store.home, workspace=unsafe)


async def ready(path, tasks):
    for _ in range(500):
        if path.exists():
            return
        if any(t.done() for t in tasks):
            raise AssertionError([t.result() for t in tasks if t.done()])
        await asyncio.sleep(.01)
    raise AssertionError(f"Barrier not reached: {path.name}")


@pytest.mark.asyncio
async def test_three_oauth_acp_processes_overlap_and_isolate_state(world):
    store, account, workspace, token = world
    assert account.max_parallel == 0
    peers = [Store(store.home) for _ in range(3)]
    tasks = [asyncio.create_task(run_request(peer, RunRequest(
        "agy", name, account=account.name, cwd=str(workspace), timeout=15)))
        for peer, name in zip(peers, "ABC")]
    try:
        for name in "ABC":
            await ready(workspace / ("ready-" + name), tasks)
        assert store.inflight() == {account.name: 3}
        for group in ("auth", "auth-check"):
            with pytest.raises(SeatMuxError, match="concurrency limit"):
                store.reserve("antigravity", group, account.name)
        (workspace / "go").touch()
        results = await asyncio.gather(*tasks)
        assert all(r.status == "success" for r in results)
        assert all((r.protocol, r.auth_method, r.stop_reason, r.process_cleanup, r.native_exit_code)
                   == ("acp", "oauth-personal", "end_turn", "exited", 0) for r in results)
        values = [json.loads(r.response) for r in results]
        assert max(v["start"] for v in values) < min(v["end"] for v in values)
        assert [v["conversations"] for v in values] == [["A"], ["B"], ["C"]]
        assert sorted(x.name for x in (token.parent / "conversations").iterdir()) == ["canonical-old-task"]
        assert token.read_text() == "synthetic-only"
        assert store.inflight() == {}
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for peer in peers:
            peer.close()


def test_finite_limits_maintenance_and_lowering_do_not_kill_leases(world):
    store, account, _, _ = world
    leases = [store.reserve("antigravity", "gemini", account.name)[1] for _ in range(5)]
    store.update_account(account.name, max_parallel=2)
    assert store.inflight() == {account.name: 5}
    with pytest.raises(SeatMuxError):
        store.reserve("antigravity", "gemini", account.name)
    for lease in leases:
        store.release(lease)
    for group in ("auth", "auth-check"):
        _, lease = store.reserve("antigravity", group, account.name)
        for other in ("gemini", "auth", "auth-check"):
            with pytest.raises(SeatMuxError):
                store.reserve("antigravity", other, account.name)
        store.release(lease)
    store.update_account(account.name, max_parallel=1234567)
    assert store.account(account.name).max_parallel == 1234567


@pytest.mark.parametrize("value", [-1, True, 1.5, "2"])
def test_invalid_update_is_atomic(world, value):
    store, account, _, _ = world
    with pytest.raises(SeatMuxError):
        store.update_account(account.name, label="must-not-change", max_parallel=value)
    assert store.account(account.name) == account


def test_cli_unlimited_only_changes_policy(world):
    store, account, _, _ = world
    before = store.account(account.name)
    for value, expected in (("37", 37), ("unlimited", 0)):
        proc = subprocess.run([sys.executable, "-m", "seatmux", "--home", str(store.home),
                               "accounts", "set-parallel", account.name, value],
                              capture_output=True, text=True, timeout=10)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["max_parallel"] == expected
        assert store.account(account.name) == replace(before, max_parallel=expected)


@pytest.mark.asyncio
async def test_quota_private_view_preserves_native_auth_writeback(world):
    from seatmux.adapters.native import query_quota
    from seatmux.adapters.registry import get_agent
    store, account, _, token = world
    result = await query_quota(get_agent("agy"), account, "gemini", "/", state_home=store.home)
    assert result.available()
    assert token.read_text() == "synthetic-refreshed"
    assert sorted(x.name for x in (token.parent / "conversations").iterdir()) == ["canonical-old-task"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_timeout_cancel_releases_lease_and_children(world, cancel):
    store, account, workspace, _ = world
    task = asyncio.create_task(run_request(store, RunRequest(
        "agy", "WAIT", account=account.name, cwd=str(workspace), timeout=10 if cancel else .6)))
    try:
        await ready(workspace / "ready-WAIT", [task])
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert (await task).status != "success"
        assert store.inflight() == {}
        await asyncio.sleep(1.2)
        assert not (workspace / "escaped-child").exists()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("unsafe", ["missing", "symlink"])
async def test_unsafe_auth_does_not_start_or_leak(world, unsafe, tmp_path):
    store, account, workspace, token = world
    token.unlink()
    if unsafe == "symlink":
        other = tmp_path / "outside"
        other.write_text("synthetic-only")
        token.symlink_to(other)
    with pytest.raises(SeatMuxError) as error:
        await run_request(store, RunRequest("agy", "A", account=account.name, cwd=str(workspace)))
    assert error.value.code == "auth_required"
    assert store.inflight() == {}
    assert not (workspace / "ready-A").exists()
