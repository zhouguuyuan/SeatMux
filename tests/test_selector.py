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
    # 构造过期初始缓存；正常写入已拒绝旧观测覆盖更新结果。
    store.db.execute("DELETE FROM quotas WHERE account='account3'")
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


def test_quota_snapshot_freshness_and_availability():
    # 新鲜错误快照在 120s ttl 内新鲜但不可用，过期后不新鲜。
    err_snap = QuotaSnapshot("acc", "gpt-test", observed_at=100.0, error="rate_limited")
    assert err_snap.is_fresh(100.0)
    assert err_snap.is_fresh(219.9)
    assert not err_snap.available(100.0)
    assert not err_snap.is_fresh(220.0)
    assert not err_snap.available(220.0)

    # 正常窗口快照在 ttl 内新鲜且可用，过期后不新鲜且不可用。
    ok_snap = QuotaSnapshot("acc", "gpt-test", (QuotaWindow("5h", 0.5),), observed_at=100.0, ttl=60.0)
    assert ok_snap.is_fresh(159.9)
    assert ok_snap.available(159.9)
    assert not ok_snap.is_fresh(160.0)
    assert not ok_snap.available(160.0)

    # 无错误且无窗口视为未知，不新鲜也不可用。
    unknown_snap = QuotaSnapshot("acc", "gpt-test", observed_at=100.0)
    assert not unknown_snap.is_fresh(100.0)
    assert not unknown_snap.available(100.0)

    # NaN、非正 ttl 与未来 observed_at 均不新鲜也不可用。
    nan_obs = QuotaSnapshot("acc", "gpt-test", (QuotaWindow("5h", 0.5),), observed_at=float("nan"))
    assert not nan_obs.is_fresh(100.0)
    assert not nan_obs.available(100.0)

    nan_ttl = QuotaSnapshot("acc", "gpt-test", (QuotaWindow("5h", 0.5),), observed_at=100.0, ttl=float("nan"))
    assert not nan_ttl.is_fresh(100.0)
    assert not nan_ttl.available(100.0)

    non_positive_ttl = QuotaSnapshot("acc", "gpt-test", (QuotaWindow("5h", 0.5),), observed_at=100.0, ttl=0.0)
    assert not non_positive_ttl.is_fresh(100.0)
    assert not non_positive_ttl.available(100.0)

    future_obs = QuotaSnapshot("acc", "gpt-test", (QuotaWindow("5h", 0.5),), observed_at=120.0)
    assert not future_obs.is_fresh(100.0)
    assert not future_obs.available(100.0)

    assert not ok_snap.is_fresh(float("nan"))
    assert not ok_snap.available(float("nan"))

    # 任一已记录 window 到达 resets_at 后即失去时效性。
    reset_snap = QuotaSnapshot(
        "acc",
        "gpt-test",
        (QuotaWindow("5h", 0.5, resets_at=150.0), QuotaWindow("weekly", 0.8, resets_at=300.0)),
        observed_at=100.0,
        ttl=120.0,
    )
    assert reset_snap.is_fresh(149.0)
    assert reset_snap.available(149.0)
    assert not reset_snap.is_fresh(150.0)
    assert not reset_snap.available(150.0)


def test_zero_headroom_snapshot_available_but_not_selected(tmp_path):
    home = tmp_path / "state"
    store = Store(home)
    try:
        profile = home / "profiles" / "account0"
        profile.mkdir(parents=True, mode=0o700, exist_ok=True)
        store.add_account(Account("account0", "codex", str(profile)))
        snap = QuotaSnapshot("account0", "gpt-test", (QuotaWindow("5h", 0.0),))
        assert snap.is_fresh()
        assert snap.available()
        assert snap.headroom == 0.0
        store.save_quota(snap)

        with pytest.raises(SeatMuxError) as exc:
            select_account(store, RunRequest("codex", "task", "gpt-test"))
        assert exc.value.code == "no_eligible_account"
    finally:
        store.close()
