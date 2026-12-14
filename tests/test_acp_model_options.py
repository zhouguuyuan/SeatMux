"""Official ACP model/thought-level split requires both declared options and acknowledgements, without silent downgrade."""
from types import SimpleNamespace as NS

import pytest

from seatmux.adapters.acp import _configure_model, _ModelUnsupported


def option(ident, category, values, current):
    return NS(id=ident, category=category, options=[NS(value=v) for v in values], current_value=current)


def session():
    return NS(session_id="test", config_options=[
        option("model", "model", ["gemini-4-hydrogen"], "gemini-4-hydrogen"),
        option("thought_level", "thought_level", ["low", "medium", "high"], "high"),
    ])


class Connection:
    def __init__(self, value, *, mismatch=False):
        self.value = value
        self.calls = []
        self.mismatch = mismatch

    async def set_config_option(self, ident, session_id, value):
        self.calls.append((ident, session_id, value))
        for opt in self.value.config_options:
            if opt.id == ident:
                opt.current_value = "high" if self.mismatch and ident == "thought_level" else value
        return NS(config_options=self.value.config_options)


@pytest.mark.asyncio
async def test_composite_model_uses_two_declared_options_and_acknowledgement():
    value = session()
    conn = Connection(value)
    actual = await _configure_model(conn, value, "gemini-4-hydrogen-medium", "antigravity")
    assert conn.calls == [("model", "test", "gemini-4-hydrogen"), ("thought_level", "test", "medium")]
    assert actual == {"model": "gemini-4-hydrogen", "thought_level": "medium"}


@pytest.mark.asyncio
@pytest.mark.parametrize("defect", ["base", "thought", "ack", "agent", "other-id"])
async def test_composite_model_cannot_guess_or_accept_unconfirmed_settings(defect):
    value = session()
    if defect == "base":
        value.config_options[0].options = [NS(value="different-model")]
    if defect == "thought":
        value.config_options[1].options = [NS(value="high")]
    conn = Connection(value, mismatch=defect == "ack")
    with pytest.raises(_ModelUnsupported):
        await _configure_model(conn, value,
                               "gemini-4-hydrogen-high" if defect == "other-id" else "gemini-4-hydrogen-medium",
                               "copilot" if defect == "agent" else "antigravity")
    if defect != "ack":
        assert conn.calls == []


@pytest.mark.asyncio
async def test_exact_official_model_still_takes_existing_single_option_path():
    value = session()
    value.config_options[0].options = [NS(value="gemini-4-hydrogen-medium")]
    conn = Connection(value)
    assert await _configure_model(conn, value, "gemini-4-hydrogen-medium", "antigravity") is None
    assert conn.calls == [("model", "test", "gemini-4-hydrogen-medium")]
