import asyncio

import pytest

from seatmux.models import Account, QuotaSnapshot, QuotaWindow, RunRequest, SeatMuxError
from seatmux.operations import run_request
from seatmux.store import Store


def add(store, root, binary, name, agent="claude"):
    profile = store.home / "profiles" / name
    profile.mkdir(parents=True, mode=0o700)
    account = Account(name, agent, str(profile), binary)
    store.add_account(account)
    return account


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["claude", "codex"])
async def test_gateway_native_auto_without_fabricated_quota(tmp_path, fake_agent, agent):
    store = Store(tmp_path / "state")
    try:
        add(store, tmp_path, fake_agent, "one", agent)
        result = await run_request(store, RunRequest(agent, "hello", cwd=str(tmp_path)), gateway=True)
        assert result.status == "success" and result.account == "one"
        assert result.response == "hello" and result.native_exit_code == 0
        assert store.db.execute("select count(*) from quotas").fetchone()[0] == 0
        assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
    finally:
        store.close()


@pytest.mark.asyncio
async def test_only_failed_preflight_can_select_next_account(tmp_path, fake_agent):
    bad = tmp_path / "unauthenticated"
    bad.write_text("#!/bin/sh\nprintf '%s\\n' '{\"loggedIn\":false}'\n")
    bad.chmod(0o700)
    store = Store(tmp_path / "state")
    try:
        add(store, tmp_path, str(bad), "a-bad")
        add(store, tmp_path, fake_agent, "b-good")
        result = await run_request(store, RunRequest("claude", "task", cwd=str(tmp_path)), gateway=True)
        assert result.status == "success" and result.account == "b-good"
        assert store.verification("a-bad")["status"] != "authenticated"
        assert store.db.execute("select count(*) from runs").fetchone()[0] == 1
        # Update recency so the actual business failure hits a first; b must not execute afterward.
        store.db.execute("update accounts set last_selected=0 where name='b-good'")
        result = await run_request(store, RunRequest("claude", "FAIL_NATIVE", cwd=str(tmp_path)), gateway=True)
        assert result.status != "success" and result.native_exit_code == 23
        assert store.db.execute("select count(*) from runs").fetchone()[0] == 2
        assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["profile", "executable"])
async def test_invalid_preflight_configuration_does_not_hide_healthy_account(tmp_path, fake_agent, broken):
    store = Store(tmp_path / "state")
    try:
        account = add(store, tmp_path, fake_agent, "a-bad")
        add(store, tmp_path, fake_agent, "b-good")
        if broken == "profile":
            from pathlib import Path
            Path(account.profile).rmdir()
        else:
            store.db.execute("update accounts set executable=? where name='a-bad'",
                             (str(tmp_path / "missing-cli"),))
        result = await run_request(store, RunRequest("cc", "hello", cwd=str(tmp_path)), gateway=True)
        assert result.status == "success" and result.account == "b-good"
        assert store.db.execute("select count(*) from runs").fetchone()[0] == 1
        assert not store.inflight()
    finally:
        store.close()


def test_nonquota_atomic_selection_respects_busy_maintenance_and_disabled(tmp_path, fake_agent):
    store = Store(tmp_path / "state")
    try:
        for name in ("a", "b", "disabled"):
            add(store, tmp_path, fake_agent, name)
        store.set_enabled("disabled", False)
        _, first = store.reserve("claude", "default", require_quota=False)
        _, second = store.reserve("claude", "default", require_quota=False)
        with pytest.raises(SeatMuxError, match="free concurrency"):
            store.reserve("claude", "default", require_quota=False)
        store.release(first)
        _, maintenance = store.reserve("claude", "auth-check", "a")
        with pytest.raises(SeatMuxError):
            store.reserve("claude", "default", require_quota=False)
        store.release(maintenance)
        store.release(second)
        assert store.db.execute("select count(*) from quotas").fetchone()[0] == 0
    finally:
        store.close()


@pytest.mark.asyncio
async def test_gateway_cannot_bypass_agy_quota_with_internal_flag(tmp_path, fake_agent, monkeypatch):
    from seatmux.operations import reserve_request

    store = Store(tmp_path / "state")
    try:
        add(store, tmp_path, fake_agent, "one", "antigravity")
        store.save_quota(QuotaSnapshot("one", "gemini", (QuotaWindow("weekly", 0),)))
        with pytest.raises(SeatMuxError) as caught:
            await reserve_request(store, RunRequest("agy", "task", "gemini-test", cwd=str(tmp_path)),
                                  require_quota=False)
        assert caught.value.code == "no_eligible_account"
        assert store.quota("one", "gemini").available()
        assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
    finally:
        store.close()


@pytest.mark.asyncio
async def test_preflight_timeout_releases_lease(tmp_path, fake_agent, monkeypatch):
    from seatmux import verification

    async def slow(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(verification, "probe_account", slow)
    store = Store(tmp_path / "state")
    try:
        add(store, tmp_path, fake_agent, "one")
        with pytest.raises(SeatMuxError) as caught:
            await run_request(store, RunRequest("cc", "task", cwd=str(tmp_path), timeout=.02), gateway=True)
        assert caught.value.code == "timeout"
        assert store.db.execute("select count(*) from leases").fetchone()[0] == 0
        assert store.db.execute("select count(*) from runs").fetchone()[0] == 0
    finally:
        store.close()
