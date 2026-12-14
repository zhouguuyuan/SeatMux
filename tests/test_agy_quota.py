"""Read-only quota protocol, credential boundaries, and query-pool integration use synthetic data only."""
import asyncio
import json

import httpx
import pytest

from seatmux.adapters import agy_quota, native
from seatmux.adapters.registry import get_agent
from seatmux.models import SeatMuxError
from seatmux.operations import QuotaPool, protected_paths
from seatmux.settings import read_settings, update_settings
from seatmux.store import Store

SECRET = "synthetic-access-not-a-credential"
HTTP_CLIENT = httpx.AsyncClient


def payload(*, weekly_only=False, remaining=0.4):
    return {"groups": [{"buckets": [
        {"bucketId": f"gemini-{window}", "window": window,
         "remainingFraction": remaining, "resetTime": "2099-01-01T00:00:00Z"}
        for window in (("weekly",) if weekly_only else ("5h", "weekly"))
    ]}]}


@pytest.fixture
def credentials(oauth_account, monkeypatch):
    monkeypatch.setattr("seatmux.adapters.agy_isolation.available", lambda: True)
    account = oauth_account("antigravity")
    from pathlib import Path

    path = Path(account.profile) / ".gemini/antigravity-cli/antigravity-oauth-token"
    path.parent.mkdir(parents=True, mode=0o700)
    data = {"auth_method": "consumer", "token": {
        "access_token": SECRET, "token_type": "Bearer", "expiry": "2099-01-01T00:00:00Z",
        "refresh_token": "synthetic-refresh-do-not-use",
    }}
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return account, path, data


def install_http(monkeypatch, handler):
    original = HTTP_CLIENT
    clients = []

    def factory(**kwargs):
        kwargs.pop("proxy", None)
        client = original(transport=httpx.MockTransport(handler), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(agy_quota.httpx, "AsyncClient", factory)
    return clients


@pytest.mark.parametrize("weekly_only,remaining", [(False, .4), (True, .8), (False, 0)])
async def test_new_http_observation_matches_windows_and_preserves_zero(
        credentials, tmp_path, monkeypatch, weekly_only, remaining):
    account, path, _ = credentials
    before = path.read_bytes()
    requests = []

    async def handler(request):
        requests.append(request)
        assert str(request.url) == agy_quota.QUOTA_URL
        assert request.method == "POST" and json.loads(request.content) == {}
        assert request.headers["authorization"] == "Bearer " + SECRET
        return httpx.Response(200, json=payload(weekly_only=weekly_only, remaining=remaining))

    clients = install_http(monkeypatch, handler)
    monkeypatch.setattr(native, "run_process", lambda *a, **kw: pytest.fail("Must not start the CLI"))
    observed = []
    snapshot = await native.query_quota(get_agent("agy"), account, "gemini", str(tmp_path),
                                        state_home=tmp_path / "state", on_snapshot=observed.append)
    assert snapshot.available() and snapshot.headroom == remaining
    assert snapshot.source == agy_quota.SOURCE
    assert [w.name for w in snapshot.windows] == (["weekly"] if weekly_only else ["5h", "weekly"])
    assert observed[1].group == "3p" and observed[1].error == "quota_group_unavailable"
    assert len(requests) == 1 and all(c.is_closed for c in clients)
    assert path.read_bytes() == before


@pytest.mark.parametrize("status,code", [
    (401, "auth_required"), (403, "quota_access_denied"), (429, "quota_rate_limited"),
    (302, "quota_probe_failed"), (500, "quota_probe_failed"),
])
async def test_rejections_are_not_retried_or_redirected(credentials, monkeypatch, status, code):
    account, _, _ = credentials
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, text=SECRET, headers={"Location": "https://example.invalid"})

    clients = install_http(monkeypatch, handler)
    results = await agy_quota.query(account, env={}, timeout=1)
    assert {q.error for q in results.values()} == {code}
    assert len(requests) == 1 and all(c.is_closed for c in clients)
    assert SECRET not in repr(results)


@pytest.mark.parametrize("mutation", ["bool", "nan", "range", "reset", "missing", "duplicate", "window", "disabled"])
def test_invalid_or_incomplete_payload_is_not_eligible(mutation):
    data = payload()
    bucket = data["groups"][0]["buckets"][0]
    if mutation == "bool":
        bucket["remainingFraction"] = True
    elif mutation == "nan":
        bucket["remainingFraction"] = float("nan")
    elif mutation == "range":
        bucket["remainingFraction"] = 2
    elif mutation == "reset":
        bucket["resetTime"] = "invalid"
    elif mutation == "missing":
        del bucket["remainingFraction"]
    elif mutation == "duplicate":
        data["groups"][0]["buckets"].append(dict(bucket))
    elif mutation == "disabled":
        bucket["disabled"] = "false"
    else:
        data["groups"][0]["buckets"] = [bucket]
        del bucket["window"]
    snapshot = agy_quota.parse_summary(data, "one")["gemini"]
    assert snapshot.error and not snapshot.available()
    assert agy_quota.parse_summary({"quotaSummary": data}, "one")["gemini"].error


@pytest.mark.parametrize("case", ["expired", "unknown", "malformed", "bearer"])
def test_unsupported_credentials_are_left_to_official_cli(credentials, case):
    _, path, data = credentials
    if case == "expired":
        data["token"]["expiry"] = "2000-01-01T00:00:00Z"
    elif case == "unknown":
        data["auth_method"] = "future-official-format"
    elif case == "bearer":
        data["token"]["token_type"] = "other"
    path.write_text("not-json" if case == "malformed" else json.dumps(data))
    assert agy_quota.read_access_token(path.parents[2]) is None


@pytest.mark.parametrize("case", ["missing", "symlink", "parent_symlink", "permissions", "oversize", "directory"])
def test_unsafe_credentials_never_fall_back(credentials, case):
    account, path, _ = credentials
    if case == "missing":
        path.unlink()
    elif case == "symlink":
        destination = path.with_name("elsewhere")
        path.rename(destination)
        path.symlink_to(destination)
    elif case == "parent_symlink":
        directory = path.parent
        destination = directory.with_name("elsewhere")
        directory.rename(destination)
        directory.symlink_to(destination, target_is_directory=True)
    elif case == "permissions":
        path.chmod(0o644)
    elif case == "oversize":
        path.write_text("x" * 131073)
    else:
        path.unlink()
        path.mkdir()
    with pytest.raises(SeatMuxError) as error:
        agy_quota.read_access_token(account.profile)
    assert error.value.code == ("auth_required" if case == "missing" else "unsafe_credentials")
    assert SECRET not in str(error.value)


async def test_expired_token_uses_official_cli_without_http(credentials, tmp_path, monkeypatch):
    account, path, data = credentials
    data["token"]["expiry"] = "2000-01-01T00:00:00Z"
    path.write_text(json.dumps(data))
    monkeypatch.setattr("seatmux.adapters.agy_isolation.prepare_agy_launch",
                        lambda a, argv, **kw: (argv, {}, str(tmp_path)))
    install_http(monkeypatch, lambda req: pytest.fail("Expired credentials must not issue HTTP requests"))
    snapshot = await native.query_quota(get_agent("agy"), account, "gemini", str(tmp_path),
                                        state_home=tmp_path / "state")
    assert snapshot.available() and snapshot.source == "official-cli"
    assert json.loads(path.read_text()) == data


async def test_timeout_cancel_and_limit_close_transport(credentials, monkeypatch):
    account, _, _ = credentials
    entered = asyncio.Event()

    async def handler(request):
        entered.set()
        await asyncio.Event().wait()

    clients = install_http(monkeypatch, handler)
    result = await agy_quota.query(account, env={}, timeout=.02)
    assert result["gemini"].error == "timeout" and clients[-1].is_closed
    entered.clear()
    task = asyncio.create_task(agy_quota.query(account, env={}, timeout=2))
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert clients[-1].is_closed
    install_http(monkeypatch, lambda req: httpx.Response(200, content=b"x" * (agy_quota.MAX_RESPONSE + 1)))
    assert (await agy_quota.query(account, env={}, timeout=1))["gemini"].error == "output_limit"


async def test_pool_singleflight_consumer_cancel_and_epoch_guard(credentials, tmp_path, monkeypatch):
    account, _, _ = credentials
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def handler(request):
        calls.append(request)
        entered.set()
        await release.wait()
        return httpx.Response(200, json=payload())

    clients = install_http(monkeypatch, handler)
    store = Store(tmp_path / "state")
    pool = QuotaPool(store.home)
    protected = protected_paths(store)
    try:
        first = asyncio.create_task(pool.query(get_agent("agy"), account, "gemini", protected))
        second = asyncio.create_task(pool.query(get_agent("agy"), account, "3p", protected))
        await asyncio.wait_for(entered.wait(), 1)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        assert (await second).error == "quota_group_unavailable"
        assert len(calls) == 1 and store.quota(account.name, "gemini").source == agy_quota.SOURCE
        entered.clear()
        release.clear()
        stale = asyncio.create_task(pool.query(get_agent("agy"), account, "gemini", protected))
        await asyncio.wait_for(entered.wait(), 1)
        store.set_enabled(account.name, False)
        release.set()
        assert (await stale).error == "account_changed"
        assert not store.inflight()
    finally:
        release.set()
        await pool.close()
        store.close()
    assert all(c.is_closed for c in clients)


async def test_pool_close_cancels_active_http_and_releases_lease(credentials, tmp_path, monkeypatch):
    account, _, _ = credentials
    entered = asyncio.Event()

    async def handler(request):
        entered.set()
        await asyncio.Event().wait()

    clients = install_http(monkeypatch, handler)
    store = Store(tmp_path / "state")
    pool = QuotaPool(store.home)
    task = asyncio.create_task(pool.query(get_agent("agy"), account, "gemini", protected_paths(store)))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert store.inflight()
        await pool.close()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not store.inflight() and all(c.is_closed for c in clients)
    finally:
        await pool.close()
        await asyncio.gather(task, return_exceptions=True)
        store.close()


async def test_accounts_overlap_without_credential_mix_or_consuming_generation_slot(
        credentials, oauth_account, tmp_path, monkeypatch):
    one, _, data = credentials
    two = oauth_account("antigravity", name="two")
    from pathlib import Path

    path = Path(two.profile) / ".gemini/antigravity-cli/antigravity-oauth-token"
    path.parent.mkdir(parents=True, mode=0o700)
    data["token"]["access_token"] = "synthetic-second-access"
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    release, entered = asyncio.Event(), asyncio.Event()
    headers = []

    async def handler(request):
        headers.append(request.headers["authorization"])
        if len(headers) == 2:
            entered.set()
        await release.wait()
        return httpx.Response(200, json=payload())

    install_http(monkeypatch, handler)
    store = Store(tmp_path / "state")
    pool = QuotaPool(store.home)
    _, generation = store.reserve("antigravity", "gemini", one.name, require_quota=False)
    tasks = [asyncio.create_task(pool.query(get_agent("agy"), a, "gemini", protected_paths(store)))
             for a in (one, two)]
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert set(headers) == {"Bearer " + SECRET, "Bearer synthetic-second-access"}
        assert store.inflight()[one.name] == 2
        release.set()
        assert all(q.available() for q in await asyncio.gather(*tasks))
        assert store.inflight() == {one.name: 1}
    finally:
        release.set()
        await pool.close()
        await asyncio.gather(*tasks, return_exceptions=True)
        store.release(generation)
        store.close()


def test_transport_settings_are_persisted_and_strict(tmp_path):
    home = tmp_path / "state"
    assert read_settings(home)["quota_transport"] == "auto"
    assert update_settings(home, {"quota_transport": "cli"})["quota_transport"] == "cli"
    for bad in (True, 1, None, "http", []):
        with pytest.raises(SeatMuxError):
            update_settings(home, {"quota_transport": bad})
