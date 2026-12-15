import pytest

from seatmux import model_api
from seatmux.models import SeatMuxError


def test_arguments_match_python_through_chat(monkeypatch):
    kernel = pytest.importorskip("seatmux_history_kernel")
    assert model_api._valid_object is kernel.valid_object
    assert kernel.valid_object('{"path":"目录","rows":[1,2.5,null,true]}')

    def outcome(text, validator):
        monkeypatch.setattr(model_api, "_valid_object", validator)
        call = {"id": "c", "type": "function", "function": {"name": "Read", "arguments": text}}
        history = [{"role": "user", "content": "hi"}, {"role": "assistant", "tool_calls": [call]},
                   {"role": "tool", "tool_call_id": "c", "content": "done"}]
        try:
            return model_api.parse_chat({"model": "agy/test", "messages": history}).initial()
        except SeatMuxError as exc:
            return exc.code, str(exc)

    for text in (None, "", "{}", "null", "[]", '{"x":"\\ud800"}', '{"x":"\ud800"}', '{"x":"\x00"}',
                 '{"名":true,"名":3}', '{"x":1e309}', '{"x":NaN,"x":1}', '{"x":-Infinity}',
                 '{"x":1.7976931348623159e308}', '{"x":' + "9" * 5000 + '}', '{"x":' + "9" * 350 + '}',
                 '{"x":' + "[" * 150 + "0" + "]" * 150 + "}", '{"x":1} junk'):
        assert outcome(text, kernel.valid_object) == outcome(text, None)
