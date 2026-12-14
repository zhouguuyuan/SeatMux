"""CLI discovery still respects explicit configuration and executable bits when service PATH lacks user install directories."""
from pathlib import Path

import pytest

from seatmux.adapters.registry import get_agent, resolve_executable
from seatmux.models import Account, SeatMuxError


def executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o700)
    return path


def service_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    system_bin = tmp_path / "system-bin"
    system_bin.mkdir()
    monkeypatch.setenv("PATH", str(system_bin))
    return system_bin


def test_default_cli_resolves_user_install_with_service_path(tmp_path, monkeypatch):
    service_environment(tmp_path, monkeypatch)
    official = executable(tmp_path / ".local/bin/agy")
    assert resolve_executable(get_agent("agy")) == str(official)


def test_path_selected_cli_keeps_priority(tmp_path, monkeypatch):
    system_bin = service_environment(tmp_path, monkeypatch)
    selected = executable(system_bin / "agy")
    executable(tmp_path / ".local/bin/agy")
    assert resolve_executable(get_agent("agy")) == str(selected)


@pytest.mark.parametrize("configured", ["missing-agy", "missing/agy"])
def test_explicit_missing_cli_does_not_fall_back(tmp_path, monkeypatch, configured):
    service_environment(tmp_path, monkeypatch)
    executable(tmp_path / ".local/bin/agy")
    account = Account("selected", "antigravity", executable=configured)
    with pytest.raises(SeatMuxError) as caught:
        resolve_executable(get_agent("agy"), account)
    assert caught.value.code == "agent_not_installed"


@pytest.mark.parametrize("present", [False, True])
def test_missing_or_nonexecutable_user_cli_is_rejected(tmp_path, monkeypatch, present):
    service_environment(tmp_path, monkeypatch)
    if present:
        candidate = executable(tmp_path / ".local/bin/agy")
        candidate.chmod(0o600)
    with pytest.raises(SeatMuxError) as caught:
        resolve_executable(get_agent("agy"))
    assert caught.value.code == "agent_not_installed"
