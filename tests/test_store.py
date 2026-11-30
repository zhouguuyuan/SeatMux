from dataclasses import replace

import pytest

from seatmux.models import Account, QuotaSnapshot, QuotaWindow, SeatMuxError
from seatmux.store import Store


def test_account_roundtrip_and_private_metadata(tmp_path):
    store = Store(tmp_path / "state")
    account = Account("one", "codex", str(tmp_path / "profile"))
    store.add_account(account)
    assert store.account("one") == account
    assert (store.path.stat().st_mode & 0o777) == 0o600
    assert (store.home.stat().st_mode & 0o777) == 0o700
    assert "token" not in ",".join(r[1] for r in store.db.execute("pragma table_info(accounts)"))
    store.close()


def test_cannot_register_same_default_session_as_four_accounts(tmp_path):
    store = Store(tmp_path)
    store.add_account(Account("one", "antigravity", mode="current"))
    with pytest.raises(SeatMuxError, match="同一默认会话"):
        store.add_account(Account("two", "antigravity", mode="current"))
    with pytest.raises(SeatMuxError):
        store.add_account(Account("../escape", "codex", str(tmp_path)))
    store.close()


def test_duplicate_profile_and_reserved_auto_name(tmp_path):
    store = Store(tmp_path / "state")
    profile = str(tmp_path / "profile")
    store.add_account(Account("one", "codex", profile))
    with pytest.raises(SeatMuxError) as exc:
        store.add_account(Account("two", "codex", str(tmp_path / "x/../profile")))
    assert exc.value.code == "account_conflict"
    with pytest.raises(SeatMuxError) as exc:
        store.add_account(Account("auto", "codex", str(tmp_path / "another")))
    assert exc.value.code == "invalid_account_name"
    store.close()


def test_environment_reference_never_stores_name_equals_secret(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(SeatMuxError) as exc:
        store.add_account(
            Account("one", "codex", str(tmp_path), allowed_env=("OPENAI_API_KEY=private-value",))
        )
    assert exc.value.code == "invalid_env_reference"
    assert store.accounts() == []
    store.close()


def test_quota_validation_and_unknown(tmp_path):
    store = Store(tmp_path)
    store.add_account(Account("one", "codex", str(tmp_path)))
    for value in (float("nan"), float("inf"), -0.1, 1.1, True):
        with pytest.raises(ValueError):
            QuotaWindow("weekly", value)
    snapshot = QuotaSnapshot("one", "gpt", (QuotaWindow("weekly", 0.8),), observed_at=100)
    store.save_quota(snapshot)
    assert store.quota("one", "gpt") == snapshot
    assert snapshot.available(101)
    assert not snapshot.available(300)
    assert not replace(snapshot, observed_at=200).available(100)
    assert not QuotaSnapshot("one", "gpt").available()
    store.close()


def test_disabled_and_dead_owner_are_not_permanent_locks(tmp_path):
    store = Store(tmp_path)
    store.add_account(Account("one", "codex", str(tmp_path)))
    account, lease = store.reserve("codex", "default", "one")
    with pytest.raises(SeatMuxError) as exc:
        store.reserve("codex", "default", "one")
    assert exc.value.code == "account_busy"
    store.db.execute("UPDATE leases SET pid=?,identity=?", (999999999, "dead"))
    _, new_lease = store.reserve("codex", "default", "one")
    assert lease != new_lease
    store.release(new_lease)
    store.set_enabled("one", False)
    with pytest.raises(SeatMuxError) as exc:
        store.reserve("codex", "default", "one")
    assert exc.value.code == "account_disabled"
    store.close()
