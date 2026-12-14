from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from seatmux.adapters import agy_isolation
from seatmux.models import Account, SeatMuxError


def account(name: str, profile: Path | None = None, **kwargs) -> Account:
    return Account(name, "antigravity", str(profile) if profile else None, mode="managed", **kwargs)


def test_four_profiles_are_canonical_independent_and_private(tmp_path):
    state = tmp_path / "state"
    profiles = []
    for name in ("one", "two", "three", "four"):
        expected = state / "profiles" / name
        profile = agy_isolation.validate_profile(
            account(name, expected),
            state,
            create=True,
            protected_paths=(state, *profiles),
        )
        profiles.append(profile)
        assert profile == expected.resolve()
        assert profile.stat().st_mode & 0o777 == 0o700
    assert len({str(path) for path in profiles}) == 4
    assert (
        agy_isolation.validate_profile(
            account("one", profiles[0]), state, protected_paths=(state, *profiles)
        )
        == profiles[0]
    )


def test_dangerous_paths_symlinks_and_profile_overlap_are_rejected(tmp_path):
    with pytest.raises(SeatMuxError) as error:
        agy_isolation.validate_profile(
            account("home", Path.home() / "profiles" / "home"), Path.home()
        )
    assert error.value.code == "unsafe_path"

    target = tmp_path / "outside"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(SeatMuxError) as error:
        agy_isolation.validate_profile(account("linked", link / "profiles" / "linked"), link)
    assert error.value.code == "unsafe_path"

    state = tmp_path / "state"
    with pytest.raises(SeatMuxError) as error:
        agy_isolation.validate_profile(
            account("two", state / "profiles" / "two"),
            state,
            protected_paths=(state / "profiles",),
        )
    assert error.value.code == "profile_overlap"

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    profile = agy_isolation.validate_profile(
        account("one", state / "profiles" / "one"), state, create=True
    )
    with pytest.raises(SeatMuxError) as error:
        agy_isolation._safe_workspace(
            state,
            state_home=state.resolve(),
            profile=profile,
            protected_paths=(state,),
        )
    assert error.value.code == "workspace_overlap"


def test_environment_is_allowlisted_and_allowed_env_is_rejected(tmp_path, monkeypatch):
    state = tmp_path / "state"
    profile = state / "profiles" / "one"
    agy_isolation.validate_profile(account("one", profile), state, create=True)
    executable = tmp_path / "agy"
    executable.write_text("#!/usr/bin/python3\n")
    executable.chmod(0o700)
    monkeypatch.setenv("AGY_AUTH_TOKEN", "do-not-copy")
    monkeypatch.setenv("AGY_CLI_DISABLE_AUTO_UPDATE", "true")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/secret")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    monkeypatch.setenv("HTTP_PROXY", "http://upper-proxy.invalid:8123")
    monkeypatch.setenv("http_proxy", "http://proxy.example")
    monkeypatch.setattr(agy_isolation.shutil, "which", lambda name: "/usr/bin/bwrap")

    command, env, cwd = agy_isolation.prepare_agy_launch(
        account("one", profile), [str(executable), "--version"], state_home=state
    )
    assert command[-4:] == ["--chdir", str(Path.home()), "--", "/opt/seatmux/agy"] or command[
        -3:
    ] == ["--", "/opt/seatmux/agy", "--version"]
    assert cwd == "/"
    assert env["HOME"] == str(Path.home())
    assert env["LC_ALL"] == "C.UTF-8"
    assert env["http_proxy"] == "http://proxy.example"
    assert env["HTTP_PROXY"] == "http://upper-proxy.invalid:8123"
    assert "AGY_AUTH_TOKEN" not in env
    # The quota call site owns the updater flag; ordinary task and sign-in environments must remain unchanged.
    assert "AGY_CLI_DISABLE_AUTO_UPDATE" not in env
    assert "DBUS_SESSION_BUS_ADDRESS" not in env
    assert "DISPLAY" not in env and "WAYLAND_DISPLAY" not in env
    with pytest.raises(SeatMuxError) as error:
        agy_isolation.prepare_agy_launch(
            account("one", profile, allowed_env=("AGY_AUTH_TOKEN",)),
            [str(executable)],
            state_home=state,
        )
    assert error.value.code == "allowed_env_unsupported"


def test_no_machine_specific_proxy_is_injected(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    env = agy_isolation._filtered_environment()
    assert not any(name.upper() in {"HTTP_PROXY", "HTTPS_PROXY"} for name in env)


def test_missing_bwrap_never_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(agy_isolation.shutil, "which", lambda name: None)
    assert not agy_isolation.available()
    with pytest.raises(SeatMuxError) as error:
        agy_isolation.prepare_agy_launch(
            account("one", tmp_path / "state" / "profiles" / "one"),
            [],
            state_home=tmp_path / "state",
        )
    assert error.value.code == "sandbox_unavailable"


def test_real_bwrap_fake_binary_checks_home_and_workspace(tmp_path):
    if not agy_isolation.available():
        pytest.skip("bwrap is not installed")
    state = tmp_path / "state"
    profile = state / "profiles" / "one"
    agy_isolation.validate_profile(account("one", profile), state, create=True)
    (profile / "marker").write_text("profile-one")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fake = tmp_path / "fake-agy"
    fake.write_text(
        "#!/usr/bin/python3\n"
        "import json, os\n"
        "from pathlib import Path\n"
        f"print(json.dumps({{'home': str(Path.home()), 'marker': (Path.home() / 'marker').read_text(), "
        f"'workspace': Path({str(workspace)!r}).is_dir(), 'mode': oct((Path.home()).stat().st_mode & 511)}}))\n"
    )
    fake.chmod(0o700)
    command, env, cwd = agy_isolation.prepare_agy_launch(
        account("one", profile), [str(fake)], state_home=state, workspace=workspace
    )
    result = subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["home"] == str(Path.home())
    assert report["marker"] == "profile-one"
    assert report["workspace"] is True
    assert report["mode"] == "0o700"


def test_default_state_under_local_share_is_allowed_and_permissions_enforced(tmp_path, monkeypatch):
    home = tmp_path / "user-home"
    home.mkdir()
    monkeypatch.setattr(agy_isolation, "_passwd_home", lambda: home)
    state = home / ".local/share/seatmux"
    profile = state / "profiles" / "one"
    agy_isolation.validate_profile(account("one", profile), state, create=True)
    assert profile.stat().st_mode & 0o777 == 0o700
    profile.chmod(0o755)
    with pytest.raises(SeatMuxError) as failure:
        agy_isolation.validate_profile(account("one", profile), state)
    assert failure.value.code == "unsafe_profile_permissions"
    agy_isolation.validate_profile(account("one", profile), state, create=True)
    assert profile.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("path", ["/run", "/proc", "/dev", "/etc", "/tmp"])
def test_workspace_cannot_reexpose_host_runtime_mounts(tmp_path, path):
    with pytest.raises(SeatMuxError) as failure:
        agy_isolation._safe_workspace(
            path,
            state_home=tmp_path / "state",
            profile=tmp_path / "state/profiles/one",
            protected_paths=(),
        )
    assert failure.value.code == "unsafe_workspace"


def test_prepare_agy_launch_with_browser_bridge_dir_and_validation(tmp_path, monkeypatch):
    state = tmp_path / "state"
    profile = state / "profiles" / "one"
    agy_isolation.validate_profile(account("one", profile), state, create=True)
    executable = tmp_path / "agy"
    executable.write_text("#!/usr/bin/python3\n")
    executable.chmod(0o700)
    bridge_dir = tmp_path / "bridge"
    bridge_dir.mkdir(mode=0o700)
    monkeypatch.setattr(agy_isolation.shutil, "which", lambda name: "/usr/bin/bwrap")

    command, env, _cwd = agy_isolation.prepare_agy_launch(
        account("one", profile),
        [str(executable), "acp"],
        state_home=state,
        browser_bridge_dir=bridge_dir,
    )
    assert env["BROWSER"] == "/opt/seatmux/bridge/browser-helper"
    assert env["PATH"].startswith("/opt/seatmux/bridge:")
    assert env["DISPLAY"] == ":seatmux-browser-bridge"
    assert "WAYLAND_DISPLAY" not in env
    assert "--bind" in command
    idx = command.index(str(bridge_dir))
    assert command[idx - 1] == "--bind"
    assert command[idx + 1] == "/opt/seatmux/bridge"

    bridge_dir.chmod(0o755)
    with pytest.raises(SeatMuxError) as failure:
        agy_isolation.prepare_agy_launch(
            account("one", profile),
            [str(executable), "acp"],
            state_home=state,
            browser_bridge_dir=bridge_dir,
        )
    assert failure.value.code == "unsafe_path"


def test_real_bwrap_browser_bridge_helper_captures_only_allowed_urls(tmp_path):
    if not agy_isolation.available():
        pytest.skip("bwrap is not installed")
    from seatmux.adapters.registry import get_agent
    from seatmux.browser_bridge import BrowserBridge

    state = tmp_path / "state"
    profile = state / "profiles" / "one"
    agy_isolation.validate_profile(account("one", profile), state, create=True)
    fake = tmp_path / "fake-agy"
    fake.write_text(
        "#!/usr/bin/python3\n"
        "import os, subprocess\n"
        "subprocess.run([os.environ['BROWSER'], 'https://evil.example/login', "
        "'https://accounts.google.com/o/oauth2/v2/auth?code=secret', "
        "'https://accounts.google.com/o/oauth2/v2/auth?client_id=test&state=ok'], check=True)\n"
        "subprocess.run(['xdg-open', 'https://accounts.google.com/signin/oauth/error?state=second'], check=True)\n"
    )
    fake.chmod(0o700)
    spec = get_agent("antigravity")
    with BrowserBridge(spec, home=state) as bridge:
        command, env, cwd = agy_isolation.prepare_agy_launch(
            account("one", profile),
            [str(fake)],
            state_home=state,
            private_runtime=False,
            browser_bridge_dir=bridge.root,
        )
        result = subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr
        assert bridge.poll() == "https://accounts.google.com/o/oauth2/v2/auth?client_id=test&state=ok"
