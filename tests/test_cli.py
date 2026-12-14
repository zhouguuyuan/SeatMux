import json
import subprocess
import sys

from seatmux.models import Account, QuotaSnapshot, QuotaWindow
from seatmux.store import Store


def cli(home, *args, input_text=None):
    completed = subprocess.run(
        [sys.executable, "-m", "seatmux", "--home", str(home), *args],
        input=input_text,
        text=True,
        capture_output=True,
        timeout=15,
    )
    return completed, json.loads(completed.stdout)


def test_one_command_routes_four_profiles_and_returns_machine_result(tmp_path, fake_agent):
    home = tmp_path / "state"
    store = Store(home)
    for index, fraction in enumerate((0.1, 0.4, 0.9, 0.2)):
        name = f"seat{index}"
        profile = home / 'profiles' / name
        profile.mkdir(parents=True, mode=0o700)
        store.add_account(Account(name, "codex", str(profile), fake_agent))
        store.save_quota(
            QuotaSnapshot(
                name,
                "test-model",
                (QuotaWindow("5h", fraction), QuotaWindow("weekly", fraction)),
                source="test-fixture",
            )
        )
    store.close()
    process, result = cli(
        home,
        "run",
        "--agent",
        "codex",
        "--model",
        "test-model",
        "--prompt",
        "REPORT_PROFILE",
        "--cwd",
        str(tmp_path),
        "--json",
    )
    assert process.returncode == 0, result
    assert result["account"] == "seat2"
    assert result["response"] == str(home / 'profiles' / 'seat2')
    assert result["usage"]["input_tokens"] == 12
    store = Store(home)
    assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
    columns = [r[1] for r in store.db.execute("pragma table_info(runs)")]
    assert "prompt" not in columns and "response" not in columns
    store.close()


def test_cli_registration_stdin_and_failure_release(tmp_path, fake_agent):
    home = tmp_path / "state"
    process, account = cli(
        home,
        "accounts",
        "add",
        "--agent",
        "claude",
        "--name",
        "default",
        "--binary",
        fake_agent,
    )
    assert process.returncode == 0
    assert account["isolation"] == "native-selector"
    from pathlib import Path
    Path(account['profile']).mkdir(parents=True, mode=0o700)
    process, result = cli(
        home,
        "run",
        "--agent",
        "cc",
        "--account",
        "default",
        "--cwd",
        str(tmp_path),
        input_text="stdin task",
    )
    assert process.returncode == 0 and result["response"] == "stdin task"
    process, result = cli(
        home, "run", "--agent", "cc", "--account", "default", "--prompt", "FAIL_NATIVE"
    )
    assert process.returncode == 1 and result["native_exit_code"] == 23
    # A new call immediately after failure can acquire the same account, without a leaked lease or replay.
    process, result = cli(home, "run", "--agent", "cc", "--account", "default", "--prompt", "ok")
    assert process.returncode == 0
    store = Store(home)
    assert store.db.execute("select count(*) from runs").fetchone()[0] == 3
    store.close()


def test_quota_refresh_then_auto_run_uses_official_fixture(tmp_path, fake_agent):
    home = tmp_path / "state"
    cli(
        home,
        "accounts",
        "add",
        "--agent",
        "agy",
        "--name",
        "default",
        "--binary",
        fake_agent,
    )
    from pathlib import Path
    profile = Path(home) / 'profiles' / 'default'
    profile.mkdir(parents=True, mode=0o700)
    data = profile / '.gemini/antigravity-cli'
    data.mkdir(parents=True)
    (data / 'antigravity-oauth-token').write_text('synthetic-only')
    process, settings = cli(home, "settings", "--quota-transport", "cli")
    assert process.returncode == 0 and settings["settings"]["quota_transport"] == "cli"
    process, snapshots = cli(home, "quota", "refresh", "--agent", "agy", "--group", "gemini")
    assert process.returncode == 0 and snapshots[0]["available"]
    process, result = cli(home, "run", "--agent", "agy", "--model", "gemini-test", "--prompt", "ok")
    assert process.returncode == 0 and result["account"] == "default"


def test_unknown_quota_not_silently_round_robin(tmp_path, fake_agent):
    home = tmp_path / "state"
    cli(
        home,
        "accounts",
        "add",
        "--agent",
        "claude",
        "--name",
        "default",
        "--binary",
        fake_agent,
    )
    process, result = cli(home, "run", "--agent", "claude", "--prompt", "ok")
    assert process.returncode == 1
    assert result["error"]["code"] == "no_eligible_account"


def test_unsafe_agy_login_does_not_start_any_cli(tmp_path, fake_agent):
    home = tmp_path / "state"
    # Even if legacy metadata registers an external profile, sign-in must refuse it without creating that directory.
    outside = tmp_path / "outside"
    store = Store(home)
    store.add_account(Account("another", "antigravity", str(outside), fake_agent))
    store.close()
    process, result = cli(home, "accounts", "login", "another")
    assert process.returncode != 0
    assert result["error"]["code"] in {"invalid_profile", "auth_isolation_unavailable"}
    assert not outside.exists()


def test_invalid_cli_is_json_and_does_not_create_state(tmp_path):
    home = tmp_path / "absent"
    process, result = cli(home, "run", "--agent", "codex", "--bad-argument")
    assert process.returncode == 2
    assert result["error"]["code"] == "invalid_arguments"
    assert not home.exists()


def test_catalog_does_not_claim_live_acceptance(tmp_path):
    process, result = cli(tmp_path, "agents", "list", "--json")
    assert process.returncode == 0 and len(result) == 3
    assert all(not row["live_verified"] for row in result)


def test_state_release_failure_never_emits_two_json_results(
    tmp_path, oauth_account, monkeypatch, capsys
):
    import sqlite3

    from seatmux.cli import main

    home = tmp_path / "state"
    oauth_account('claude')

    def fail_release(*args):
        raise sqlite3.OperationalError("state write failed after task")

    monkeypatch.setattr(Store, "release", fail_release)
    status = main(
        ["--home", str(home), "run", "--agent", "claude", "--account", "one", "--prompt", "task"]
    )
    lines = capsys.readouterr().out.splitlines()
    assert status == 1 and len(lines) == 1
    assert json.loads(lines[0])["error"]["code"] == "local_error"


def test_corrupt_state_is_a_structured_error(tmp_path):
    home = tmp_path / "state"
    home.mkdir()
    (home / "state.sqlite3").write_bytes(b"not a database")
    process, result = cli(home, "accounts", "list", "--json")
    assert process.returncode == 1
    assert result["error"]["code"] == "local_error"
    assert "Traceback" not in process.stderr


def test_prompt_sources_conflict(tmp_path):
    process, result = cli(
        tmp_path,
        "run",
        "--agent",
        "codex",
        "--prompt",
        "one",
        "--prompt-file",
        str(tmp_path / "file"),
    )
    assert process.returncode == 2 and result["error"]["code"] == "invalid_arguments"
