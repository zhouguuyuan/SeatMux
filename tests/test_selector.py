from concurrent.futures import ThreadPoolExecutor

import pytest

from seatmux.models import Account, QuotaSnapshot, QuotaWindow, RunRequest, SeatMuxError
from seatmux.selector import select_account
from seatmux.store import Store


def setup_pool(home, profile_root):
    store = Store(home)
    for index, fractions in enumerate(((0.9, 0.1), (0.7, 0.5), (0.8, 0.7), (0.2, 0.9))):
        name = f"account{index}"
        profile = home / 'profiles' / name
        profile.mkdir(parents=True, mode=0o700, exist_ok=True)
        store.add_account(Account(name, "codex", str(profile)))
        store.save_quota(
            QuotaSnapshot(
                name,
                "gpt-test",
                tuple(
                    QuotaWindow(window, fraction)
                    for window, fraction in zip(("5h", "weekly"), fractions, strict=True)
                ),
            )
        )
    return store


def test_four_accounts_both_windows_and_no_oversell(tmp_path):
    store = setup_pool(tmp_path / "state", tmp_path)
    request = RunRequest("codex", "task", "gpt-test")
    leases = []
    names = []
    for _ in range(4):
        account, lease = select_account(store, request)
        names.append(account.name)
        leases.append(lease)
    assert names == ["account2", "account1", "account3", "account0"]
    with pytest.raises(SeatMuxError) as exc:
        select_account(store, request)
    assert exc.value.code == "no_eligible_account"
    for lease in leases:
        store.release(lease)
    assert select_account(store, request)[0].name == "account2"
    store.close()


def test_unknown_stale_disabled_not_used(tmp_path):
    store = setup_pool(tmp_path / "state", tmp_path)
    store.set_enabled("account2", False)
    store.save_quota(QuotaSnapshot("account1", "gpt-test", error="unknown"))
    store.save_quota(QuotaSnapshot("account3", "gpt-test", (QuotaWindow("5h", 1),), observed_at=0))
    account, lease = select_account(store, RunRequest("codex", "task", "gpt-test"))
    assert account.name == "account0"
    store.release(lease)
    # 其它模型的额度不能当本模型的额度。
    with pytest.raises(SeatMuxError):
        select_account(store, RunRequest("codex", "task", "another-model"))
    # 明确指定账号时不要求配额，但保留原生账号边界和并发限制。
    account, lease = select_account(store, RunRequest("codex", "task", account="account1"))
    assert account.name == "account1"
    store.release(lease)
    store.close()


def test_parallel_callers_coordinate_across_connections(tmp_path):
    home = tmp_path / "state"
    store = setup_pool(home, tmp_path)
    store.close()

    def reserve(_):
        client = Store(home)
        try:
            account, lease = select_account(client, RunRequest("codex", "task", "gpt-test"))
            return account.name, lease
        finally:
            client.close()

    with ThreadPoolExecutor(max_workers=4) as workers:
        reservations = list(workers.map(reserve, range(4)))
    assert len({name for name, _ in reservations}) == 4
    store = Store(home)
    for _, lease in reservations:
        store.release(lease)
    assert store.db.execute("SELECT COUNT(*) FROM leases").fetchone()[0] == 0
    store.close()
