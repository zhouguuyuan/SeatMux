"""Verify workspaces with synthetic HOME and real bwrap, without host authentication or models."""

import json
import subprocess

import pytest

from seatmux.adapters import agy_isolation
from seatmux.adapters.native import execute_native
from seatmux.adapters.registry import get_agent
from seatmux.models import Account, RunRequest, RunResult, SeatMuxError


@pytest.fixture
def workspace_tree(tmp_path, monkeypatch):
    home = tmp_path / "host-home"
    root = home / ".claude"
    project = root / "demo"
    private = project / "private"
    private.mkdir(parents=True)
    (private / "providers.live.yaml").write_text("synthetic-only")
    (private / "providers.live.yaml.bak").write_text("synthetic-backup")
    (project / "token.txt").write_text("synthetic-token")
    (project / "normal.txt").write_text("before")
    for name in (".credentials.json", "settings.json", "settings.local.json", "history.jsonl",
                 "settings.json.bak", "unselected.txt"):
        (root / name).write_text("synthetic-host-only")
    for name in ("projects", "sessions", "backups", "other-project"):
        (root / name).mkdir()
        (root / name / "canary").write_text("synthetic-session-only")
    monkeypatch.setattr(agy_isolation, "_passwd_home", lambda: home)
    state = tmp_path / "state"
    profile = state / "profiles" / "one"
    account = Account("one", "antigravity", str(profile))
    agy_isolation.validate_profile(account, state, create=True)
    (profile / "profile-marker").write_text("selected-profile")
    return home, root, project, state, profile, account


def safe_workspace(path, tree):
    _, _, _, state, profile, _ = tree
    return agy_isolation._safe_workspace(
        path, state_home=state, profile=profile, protected_paths=(state, profile)
    )


def test_root_and_project_allowed_but_state_policy_unchanged(workspace_tree):
    home, root, project, _, _, account = workspace_tree
    assert safe_workspace(root, workspace_tree) == root
    assert safe_workspace(project, workspace_tree) == project
    with pytest.raises(SeatMuxError, match="state_home"):
        agy_isolation.validate_profile(account, root)
    for path in (home, home.parent, root / "projects", root / "sessions", root / "backups"):
        with pytest.raises(SeatMuxError):
            safe_workspace(path, workspace_tree)
    for name in (".ssh", ".gemini", ".config", ".codex", ".cache", ".aws"):
        path = home / name
        path.mkdir()
        with pytest.raises(SeatMuxError):
            safe_workspace(path, workspace_tree)


@pytest.mark.parametrize("name", [
    ".credentials.json", "settings.json", "settings.json.bak", "settings.local.json",
    "history.jsonl", "projects", "sessions", "backups", "unselected.txt",
])
def test_private_entries_cannot_be_reexposed(workspace_tree, name):
    _, root, _, _, _, _ = workspace_tree
    with pytest.raises(SeatMuxError) as error:
        agy_isolation._workspace_mounts(root, (name,), ())
    assert error.value.code == "unsafe_workspace"


@pytest.mark.parametrize("value", ["", ".", "..", "demo/../projects", "/etc"])
def test_relative_mount_paths_reject_traversal(workspace_tree, value):
    _, root, project, _, _, _ = workspace_tree
    for workspace, includes, excludes in ((root, (value,), ()), (project, (), (value,))):
        with pytest.raises(SeatMuxError):
            agy_isolation._workspace_mounts(workspace, includes, excludes)


def test_mount_relationships_and_symlinks_rejected(workspace_tree):
    _, root, project, state, profile, _ = workspace_tree
    for includes, excludes in (
        (("demo", "demo/private"), ()),
        (("demo",), ("other-project",)),
        (("demo",), ("demo/private", "demo/private/providers.live.yaml")),
    ):
        with pytest.raises(SeatMuxError):
            agy_isolation._workspace_mounts(root, includes, excludes)
    with pytest.raises(SeatMuxError):
        agy_isolation._workspace_mounts(project, ("private",), ())
    (root / "linked-project").symlink_to(project, target_is_directory=True)
    (project / "linked-secret").symlink_to(project / "token.txt")
    for includes, excludes in ((("linked-project",), ()), (("demo",), ("demo/linked-secret",))):
        with pytest.raises(SeatMuxError):
            agy_isolation._workspace_mounts(root, includes, excludes)
    with pytest.raises(SeatMuxError):
        safe_workspace(root / "linked-project", workspace_tree)
    with pytest.raises(SeatMuxError) as error:
        agy_isolation._safe_workspace(
            project, state_home=state, profile=profile, protected_paths=(project / "private",)
        )
    assert error.value.code == "workspace_overlap"


@pytest.mark.parametrize("mode", ["empty-root", "selected-root", "project", "cli-root"])
def test_real_bwrap_projects_are_writable_and_secrets_hidden(
    workspace_tree, tmp_path, mode, capsys
):
    if not agy_isolation.available():
        pytest.skip("Requires Linux/bwrap; a skip is not isolation acceptance")
    home, root, project, state, profile, account = workspace_tree
    fake = tmp_path / "fake-agy"
    fake.write_text(
        "#!/usr/bin/python3\n"
        "import json, os\nfrom pathlib import Path\n"
        f"root = Path({str(root)!r})\nproject = Path({str(project)!r})\n"
        "assert (Path.home() / 'profile-marker').read_text() == 'selected-profile'\n"
        "for name in ('.credentials.json', 'settings.json', 'settings.local.json', "
        "'settings.json.bak', 'history.jsonl', 'projects', 'sessions', 'backups', "
        "'other-project', 'unselected.txt'):\n"
        "    assert not (root / name).exists(), name\n"
        "if project.exists():\n"
        "    assert (project / 'normal.txt').read_text() == 'before'\n"
        "    (project / 'normal.txt').write_text('after')\n"
        "    assert list((project / 'private').iterdir()) == []\n"
        "    try:\n        masked = (project / 'token.txt').read_text()\n"
        "    except PermissionError:\n        pass\n"
        "    else:\n        assert masked == ''\n"
        "    for target in (project / 'private' / 'new', project / 'token.txt'):\n"
        "        try:\n            target.write_text('must-not-persist')\n"
        "        except OSError:\n            pass\n"
        "        else:\n            raise AssertionError('mask was writable')\n"
        "if Path.cwd() == root:\n"
        "    try:\n        (root / 'new-root-file').write_text('must-not-persist')\n"
        "    except OSError:\n        pass\n"
        "    else:\n        raise AssertionError('root was writable')\n"
        "print(json.dumps({'status': 'SUCCESS', 'response': os.getcwd()}))\n"
    )
    fake.chmod(0o700)
    workspace = project if mode == "project" else root
    includes = ("demo",) if mode in {"selected-root", "cli-root"} else ()
    prefix = "demo/" if includes else ""
    excludes = (prefix + "private", prefix + "token.txt") if mode != "empty-root" else ()
    command, env, cwd = agy_isolation.prepare_agy_launch(
        account, [str(fake)], state_home=state, workspace=workspace,
        workspace_include=includes, workspace_exclude=excludes,
    )
    assert ["--bind", str(root), str(root)] not in [command[i:i + 3] for i in range(len(command))]
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["response"] == str(workspace)
    if mode == "cli-root":
        from dataclasses import replace

        from seatmux import cli
        from seatmux.store import Store

        (project / "normal.txt").write_text("before")
        # The new path uses OAuth ACP; retain real bwrap file assertions with local protocol and credential doubles.
        import textwrap

        body = fake.read_text().split("\n", 1)[1].replace(
            "print(json.dumps({'status': 'SUCCESS', 'response': os.getcwd()}))",
            "return os.getcwd()",
        )
        fake.write_text(
            "#!/usr/bin/python3\nimport json, sys\n"
            "def inspect_workspace():\n" + textwrap.indent(body, "    ") +
            "\ndef reply(i, value):\n"
            "    print(json.dumps({'jsonrpc':'2.0','id':i,'result':value}), flush=True)\n"
            "for line in sys.stdin:\n"
            "    r=json.loads(line); method=r.get('method'); i=r.get('id')\n"
            "    if method=='initialize':\n"
            "        reply(i, {'protocolVersion':1,'agentCapabilities':{},"
            "'authMethods':[{'id':'oauth-personal','name':'Personal OAuth'}]})\n"
            "    elif method=='authenticate':\n"
            "        assert r['params']['methodId']=='oauth-personal'; reply(i,{})\n"
            "    elif method=='session/new':\n"
            "        reply(i, {'sessionId':'workspace-fixture'})\n"
            "    elif method=='session/prompt':\n"
            "        text=inspect_workspace()\n"
            "        print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':"
            "{'sessionId':'workspace-fixture','update':{'sessionUpdate':'agent_message_chunk',"
            "'content':{'type':'text','text':text}}}}), flush=True)\n"
            "        reply(i, {'stopReason':'end_turn'})\n"
        )
        auth = profile / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        auth.parent.mkdir(parents=True)
        auth.write_text("synthetic-only")
        auth.chmod(0o600)
        store = Store(state)
        try:
            store.add_account(replace(account, executable=str(fake)))
        finally:
            store.close()
        status = cli.main([
            "--home", str(state), "run", "--agent", "agy", "--account", "one",
            "--cwd", str(root), "--prompt", "REPORT", "--workspace-include", "demo",
            "--workspace-exclude", "demo/private", "--workspace-exclude", "demo/token.txt",
        ])
        output = capsys.readouterr().out
        assert status == 0, output
        report = json.loads(output)
        assert report["status"] == "success"
        assert report["response"] == str(root)
    assert (project / "normal.txt").read_text() == ("before" if mode == "empty-root" else "after")
    assert (project / "token.txt").read_text() == "synthetic-token"
    assert (project / "private/providers.live.yaml").read_text() == "synthetic-only"
    assert (project / "private/providers.live.yaml.bak").read_text() == "synthetic-backup"
    assert (root / "settings.json").read_text() == "synthetic-host-only"
    assert not (root / "new-root-file").exists()
    assert not (project / "private/new").exists()
    assert env["HOME"] == str(home)
    assert (profile / "profile-marker").read_text() == "selected-profile"


def test_cli_passes_repeated_workspace_options(tmp_path, monkeypatch, capsys):
    from seatmux import cli

    captured = []

    async def run(store, request):
        captured.append(request)
        return RunResult("antigravity", "one", status="success", response="ok")

    monkeypatch.setattr(cli, "run_request", run)
    status = cli.main([
        "--home", str(tmp_path / "state"), "run", "--agent", "agy", "--prompt", "REPORT",
        "--workspace-include", "demo", "--workspace-include", "skills",
        "--workspace-exclude", "demo/private", "--workspace-exclude", "demo/token.txt",
    ])
    assert status == 0, capsys.readouterr().out
    assert captured[0].workspace_include == ("demo", "skills")
    assert captured[0].workspace_exclude == ("demo/private", "demo/token.txt")


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["antigravity", "codex"])
async def test_nonisolated_backend_rejects_options_before_start(agent, tmp_path):
    request = RunRequest(agent, "REPORT", cwd=str(tmp_path), workspace_exclude=("private",))
    with pytest.raises(SeatMuxError) as error:
        await execute_native(get_agent(agent), Account("one", agent, mode="current"), request)
    assert error.value.code == "workspace_options_unsupported"


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["codex", "claude"])
async def test_common_request_rejects_unsupported_options_before_account_selection(agent):
    from seatmux.operations import run_request

    request = RunRequest(agent, "REPORT", workspace_include=("demo",))
    with pytest.raises(SeatMuxError) as error:
        await run_request(None, request)
    assert error.value.code == "workspace_options_unsupported"


@pytest.mark.asyncio
@pytest.mark.parametrize("probe", [False, True])
async def test_acp_preserves_workspace_mount_controls(tmp_path, monkeypatch, probe):
    from seatmux import runtime
    from seatmux.adapters import acp, agy_isolation, registry

    class StopBeforeSpawn(Exception):
        pass

    captured = {}

    def prepare(account, argv, **kwargs):
        captured.update(kwargs)
        raise StopBeforeSpawn

    monkeypatch.setattr(registry, "validate_account", lambda *a, **kw: None)
    monkeypatch.setattr(runtime, "validate_oauth_config", lambda *a, **kw: None)
    monkeypatch.setattr(agy_isolation, "prepare_agy_launch", prepare)
    request = RunRequest(
        "antigravity", "REPORT", cwd=str(tmp_path),
        workspace_include=("demo",), workspace_exclude=("demo/private",),
    )
    with pytest.raises(StopBeforeSpawn):
        await acp.execute_acp(
            ["synthetic-agy"], request, Account("one", "antigravity", mode="managed"),
            {}, state_home=tmp_path / "state", probe=probe,
        )
    assert captured["workspace"] == (None if probe else str(tmp_path))
    assert captured["workspace_include"] == (() if probe else ("demo",))
    assert captured["workspace_exclude"] == (() if probe else ("demo/private",))
    assert captured["private_runtime"] is True
