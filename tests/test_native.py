import json
from dataclasses import replace

import pytest

from seatmux.adapters.native import execute_native, parse_native_output, parse_quota, query_quota
from seatmux.adapters.registry import get_agent, validate_account
from seatmux.models import Account, RunRequest, SeatMuxError


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["claude", "codex"])
async def test_native_real_subprocess(agent, oauth_account, tmp_path):
    account = oauth_account(agent)
    prompt = "literal; touch SHOULD_NOT_EXIST\nMultiline task"
    result = await execute_native(
        get_agent(agent), account, RunRequest(agent, prompt, cwd=str(tmp_path)),
        state_home=tmp_path / "state",
    )
    assert result.status == "success"
    assert result.response == prompt
    assert result.session_id == "test-session"
    assert result.native_exit_code == 0
    assert result.usage["input_tokens"] == 12
    assert not (tmp_path / "SHOULD_NOT_EXIST").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt,code",
    [
        ("FAIL_NATIVE", "native_error"),
        ("BAD_JSON", "invalid_output"),
        ("SOFT_ERROR", "native_error"),
    ],
)
async def test_native_errors_not_faked_success(prompt, code, oauth_account, tmp_path):
    account = oauth_account("claude")
    result = await execute_native(
        get_agent("claude"), account, RunRequest("claude", prompt, cwd=str(tmp_path)),
        state_home=tmp_path / "state",
    )
    assert result.status == "error"
    assert result.error["code"] == code
    if prompt == "FAIL_NATIVE":
        assert result.native_exit_code == 23


def test_exit_zero_without_final_is_not_success():
    assert parse_native_output("codex", '{"type":"thread.started"}', "one", None).status == "error"
    payload = json.dumps({"type": "result", "result": "partial", "permission_denials": ["write"]})
    assert parse_native_output("claude", payload, "one", None).status == "permission_required"


@pytest.mark.parametrize(
    "agent,payload",
    [
        ("codex", {"type": "item.completed", "item": None}),
        ("codex", {"type": "item.completed", "item": {"type": "agent_message", "text": []}}),
        ("antigravity", {"status": []}),
        ("codex", {"type": []}),
    ],
)
def test_valid_json_with_unknown_structure_is_not_a_traceback(agent, payload):
    result = parse_native_output(agent, json.dumps(payload), "one", None)
    assert result.status == "error"
    assert result.error is not None


def test_quota_model_group_and_expiration(quota_payload):
    snapshot = parse_quota(quota_payload(), "one", "gemini")
    assert snapshot.available()
    assert snapshot.headroom == 0.6
    assert parse_quota(quota_payload(), "one", "3p").headroom == 0.2
    assert not parse_quota('{"usage":{"input_tokens":100}}', "one", "gemini").available()
    assert not parse_quota(quota_payload(gemini=(True, 0.7)), "one", "gemini").available()
    assert not parse_quota(quota_payload(gemini=(float("nan"), 0.7)), "one", "gemini").available()


def test_actual_agy_1520_nested_bucket_shape():
    groups = [
        {
            "name": "Gemini Models",
            "description": "display only",
            "buckets": [
                {
                    "id": "gemini-weekly",
                    "remaining_fraction": 0.8,
                    "reset_time": "2099-01-01T00:00:00Z",
                },
                {
                    "id": "gemini-5h",
                    "remaining_fraction": 0.4,
                    "reset_time": "2099-01-01T00:00:00Z",
                },
            ],
        }
    ]
    payload = json.dumps(
        {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": groups}}}
    )
    snapshot = parse_quota(payload, "one", "gemini")
    assert snapshot.available() and snapshot.headroom == 0.4


def test_partial_official_window_is_preserved_but_not_eligible():
    payload = json.dumps({'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': [
        {'buckets': [{'id': 'gemini-weekly', 'remaining_fraction': 0, 'reset_time': '2099-01-01T00:00:00Z'}]},
    ]}}})
    snapshot = parse_quota(payload, 'one', 'gemini')
    assert snapshot.error == 'quota_incomplete'
    assert not snapshot.available()
    assert len(snapshot.windows) == 1
    assert snapshot.windows[0].name == 'weekly' and snapshot.windows[0].remaining == 0
    assert parse_quota(payload, 'one', '3p').error == 'quota_group_unavailable'


def test_official_explicit_weekly_only_plan_is_complete():
    bucket = {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 1,
              "reset_time": "2099-01-01T00:00:00Z"}
    def payload(value):
        return json.dumps({"status": "SUCCESS", "command": {"name": "usage", "data": {
            "groups": [{"name": "Gemini Models", "buckets": [value]}]}}})
    snapshot = parse_quota(payload(bucket), "one", "gemini")
    assert snapshot.available() and snapshot.headroom == 1
    assert len(snapshot.windows) == 1
    assert not parse_quota(payload({**bucket, "window": "5h"}), "one", "gemini").available()
    assert not parse_quota(payload({**bucket, "remaining_fraction": True}), "one", "gemini").available()


@pytest.mark.asyncio
async def test_quota_uses_cli_only(oauth_account, tmp_path, monkeypatch):
    import seatmux.adapters.agy_isolation as isolation
    monkeypatch.setattr(isolation, 'available', lambda: True)
    monkeypatch.setattr(isolation, 'prepare_agy_launch', lambda a, argv, **kw: (argv, {}, str(tmp_path)))
    import os

    from seatmux.adapters import native

    monkeypatch.setenv('AGY_CLI_DISABLE_AUTO_UPDATE', 'false')
    observed = []
    original = native.run_process

    async def record(argv, **kwargs):
        observed.append(dict(kwargs['env']))
        return await original(argv, **kwargs)

    monkeypatch.setattr(native, 'run_process', record)
    account = oauth_account("antigravity")
    from seatmux.settings import update_settings

    update_settings(tmp_path / 'state', {'quota_transport': 'cli'})
    monkeypatch.setattr('seatmux.adapters.agy_quota.read_access_token',
                        lambda *args: pytest.fail('CLI mode must not read credentials'))
    snapshot = await query_quota(get_agent("antigravity"), account, "gemini", str(tmp_path),
                                 state_home=tmp_path / 'state')
    assert snapshot.available() and snapshot.headroom == 0.7
    assert observed[0]['AGY_CLI_DISABLE_AUTO_UPDATE'] == 'true'
    assert os.environ['AGY_CLI_DISABLE_AUTO_UPDATE'] == 'false'


def test_agy_generation_uses_authenticated_acp_not_native_print():
    spec = get_agent('agy')
    assert spec.backend == 'acp'
    assert spec.run_args == ('acp',)


def test_no_false_credential_isolation(tmp_path):
    profile = tmp_path / "profile"
    profile.mkdir()
    account = Account("managed", "antigravity", str(profile))
    with pytest.raises(SeatMuxError) as error:
        validate_account(get_agent("antigravity"), account)
    assert error.value.code == "auth_isolation_unavailable"
    with pytest.raises(SeatMuxError) as error:
        validate_account(get_agent("antigravity"), replace(account, mode="current"))
    assert error.value.code == 'oauth_profile_required'
