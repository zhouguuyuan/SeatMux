import sqlite3

import pytest

from seatmux.models import Account, QuotaSnapshot, QuotaWindow, SeatMuxError
from seatmux.operations import register_account
from seatmux.store import Store


def test_legacy_database_migrates_without_changing_existing_profiles(tmp_path):
    home = tmp_path / "state"
    home.mkdir()
    db = sqlite3.connect(home / "state.sqlite3")
    db.execute(
        "CREATE TABLE accounts (name TEXT PRIMARY KEY,agent TEXT NOT NULL,profile TEXT,"
        "executable TEXT,enabled INTEGER NOT NULL,max_parallel INTEGER NOT NULL,"
        "allowed_env TEXT NOT NULL,mode TEXT NOT NULL,last_selected REAL NOT NULL DEFAULT 0)"
    )
    db.execute("INSERT INTO accounts VALUES('old','codex',NULL,NULL,1,1,'[]','current',123)")
    db.commit()
    db.close()
    store = Store(home)
    try:
        assert store.account("old").label == ""
        assert store.account("old").mode == "current"
        assert store.db.execute("SELECT last_selected FROM accounts").fetchone()[0] == 123
        assert store.update_account("old", label="Original account").name == "old"
        assert store.account("old").profile is None
    finally:
        store.close()


def test_incremental_accounts_have_no_seed_or_five_account_cap(tmp_path):
    store = Store(tmp_path / "state")
    try:
        assert store.accounts() == []
        rows = [register_account(store, "codex", label=f"Account {n}") for n in range(8)]
        assert len(store.accounts()) == 8
        assert len({a.name for a in rows}) == 8
        original = rows[5]
        changed = store.update_account(original.name, label="Sixth · Work account")
        assert changed.profile == original.profile and changed.name == original.name
        assert changed.label == "Sixth · Work account"
        store.set_enabled(original.name, False)
        assert not store.account(original.name).enabled
        assert store.account(original.name).label == changed.label
    finally:
        store.close()


def test_remove_registration_preserves_official_files_and_rejects_busy(tmp_path):
    store = Store(tmp_path / "state")
    profile = tmp_path / "native-profile"
    profile.mkdir()
    marker = profile / "synthetic-not-real-credentials"
    marker.write_text("test fixture")
    store.add_account(Account("one", "codex", str(profile)))
    store.save_quota(QuotaSnapshot("one", "model", (QuotaWindow("weekly", 0.5),)))
    _, lease = store.reserve("codex", "model", "one")
    try:
        with pytest.raises(SeatMuxError) as error:
            store.remove_account("one")
        assert error.value.code == "account_busy"
        assert marker.read_text() == "test fixture"
    finally:
        store.release(lease)
    store.remove_account("one")
    assert marker.read_text() == "test fixture"
    assert store.quota("one", "model") is None
    assert store.accounts() == []
    store.close()
