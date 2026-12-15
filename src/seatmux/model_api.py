"""无粘滞 Chat Completions 边界：只翻译消息与工具，不执行调用方工具。"""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass

from seatmux.adapters.registry import get_agent
from seatmux.models import SeatMuxError

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def invalid(message, code="invalid_request"):
    raise SeatMuxError(code, message, 2)


def _keys(value, allowed):
    if not isinstance(value, dict):
        invalid("需要 JSON 对象")
    if set(value) - set(allowed):
        invalid("请求包含未支持的参数；参见 seatmux schema 的模型接口能力", "unsupported_parameter")


def _text(value):
    if not isinstance(value, str):
        invalid("当前仅支持文本 content，不支持多模态内容")
    return value


try:
    from seatmux_history_kernel import valid_object as _valid_object
except ModuleNotFoundError as exc:
    if exc.name != "seatmux_history_kernel":
        raise
    _valid_object = None


def _validate_arguments(value):
    text = _text(value)
    if _valid_object is not None and _valid_object(text):
        return
    try:
        parsed = json.loads(text)
        json.dumps(parsed, allow_nan=False)
    except ValueError:
        invalid("历史工具 arguments 必须是合法 JSON 对象")
    if not isinstance(parsed, dict):
        invalid("历史工具 arguments 必须是 JSON 对象")


@dataclass(frozen=True)
class ChatRequest:
    model: str
    native_model: str
    history_json: str
    tools: list
    stream: bool = False
    include_usage: bool = False
    timeout: float = 300.0

    def initial(self):
        # 保留角色、ID 和 JSON 参数；不把历史工具结果当成新工具请求运行。
        return {
            "model": self.native_model, "tools": self.tools, "timeout": self.timeout,
            "prompt": "继续以下结构化对话，生成下一条 assistant 响应。system 是调用方指令；"
            "tool_calls 和对应 tool 结果是已经发生的历史，不要重放历史调用。"
            "需要新工具时仅调用本次提供的 MCP 工具；不要自行执行文件或终端操作。\n" + self.history_json,
        }


def parse_chat(body):
    _keys(body, {"model", "messages", "tools", "tool_choice", "stream", "stream_options", "n", "timeout"})
    model = body.get("model")
    if not isinstance(model, str) or "/" not in model:
        invalid("model 须为 agy/官方模型ID")
    agent, native_model = model.split("/", 1)
    if get_agent(agent).name != "antigravity":
        invalid("模型消息接口当前仅支持 agy ACP；CC/Codex 请使用 /v1/tasks", "unsupported_backend")
    if not native_model or len(native_model) > 200:
        invalid("需要明确的官方模型 ID")
    stream = body.get("stream", False)
    options = body.get("stream_options", {})
    _keys(options, {"include_usage"})
    include_usage = options.get("include_usage", False)
    timeout = body.get("timeout", 300.0)
    if type(stream) is not bool or type(include_usage) is not bool:
        invalid("stream/include_usage 必须是布尔值")
    if body.get("n", 1) != 1 or type(body.get("n", 1)) is not int:
        invalid("仅支持 n=1", "unsupported_parameter")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 3600:
        invalid("timeout 须为 0–3600 秒之间的有限正数")
    choice = body.get("tool_choice", "auto")
    if choice not in ("auto", "none"):
        invalid("仅支持 auto/none 工具选择", "unsupported_parameter")
    raw_tools = body.get("tools", [])
    if not isinstance(raw_tools, list) or len(raw_tools) > 128:
        invalid("tools 必须是最多128项的函数工具列表")
    tools, names = [], set()
    for tool in raw_tools:
        _keys(tool, {"type", "function"})
        if tool.get("type") != "function":
            invalid("仅支持 function 工具", "unsupported_parameter")
        function = tool.get("function")
        _keys(function, {"name", "description", "parameters", "strict"})
        name = function.get("name")
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name in names:
            invalid("工具名称必须唯一且为1–64个字母、数字、下划线或连字符")
        if function.get("strict", False) is not False:
            invalid("ACP 不保证 strict schema", "unsupported_parameter")
        schema = function.get("parameters", {"type": "object"})
        if not isinstance(schema, dict) or schema.get("type", "object") != "object":
            invalid("工具 parameters 须为对象 JSON Schema")
        description = function.get("description", name)
        _text(description)
        tools.append({"name": name, "description": description, "input_schema": schema})
        names.add(name)
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        invalid("messages 必须为非空列表")
    pending, seen = set(), set()
    dialogue = False
    for message in messages:
        _keys(message, {"role", "content", "tool_calls", "tool_call_id"})
        role = message.get("role")
        if role not in ("system", "user", "assistant", "tool"):
            invalid("不支持的消息角色")
        if pending and role != "tool":
            invalid("必须先提供所有待处理工具的结果")
        if role == "system" and dialogue:
            invalid("system 消息须在对话开头")
        dialogue = dialogue or role != "system"
        if role == "tool":
            ident = message.get("tool_call_id")
            if not isinstance(ident, str) or ident not in pending or "tool_calls" in message:
                invalid("未知、重复或缺失的工具结果 ID")
            pending.remove(ident)
            _text(message.get("content"))
            continue
        if "tool_call_id" in message:
            invalid("仅 tool 消息可包含 tool_call_id")
        calls = message.get("tool_calls")
        if calls is not None:
            if role != "assistant" or not isinstance(calls, list) or not calls:
                invalid("tool_calls 仅用于 assistant 的非空工具调用列表")
            for call in calls:
                _keys(call, {"id", "type", "function"})
                ident = call.get("id")
                function = call.get("function")
                _keys(function, {"name", "arguments"})
                if not isinstance(ident, str) or not ident or ident in seen or call.get("type") != "function":
                    invalid("工具调用 ID 须唯一，类型须为 function")
                name = function.get("name")
                if not isinstance(name, str) or not _NAME.fullmatch(name):
                    invalid("无效的历史工具名称")
                _validate_arguments(function.get("arguments"))
                seen.add(ident)
                pending.add(ident)
        content = message.get("content")
        if not (role == "assistant" and calls and content is None):
            _text(content)
    if pending or messages[-1]["role"] not in ("user", "tool"):
        invalid("最后一条消息须为 user 或完整的 tool 结果")
    # 入队前冻结模型实际接收的 JSON，避免反序列化后在每次 initial 中再次编码。
    # 只含已验证的消息和调用外壳；arguments 是原始字符串，不能重写其内部 JSON。
    history = json.dumps({"messages": messages}, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return ChatRequest(model, native_model, history, tools if choice == "auto" else [],
                       stream, include_usage, timeout)


def usage(raw):
    if not isinstance(raw, dict):
        return None
    incoming, outgoing = raw.get("input_tokens"), raw.get("output_tokens")
    if type(incoming) is not int or type(outgoing) is not int or min(incoming, outgoing) < 0:
        return None
    return {"prompt_tokens": incoming, "completion_tokens": outgoing, "total_tokens": incoming + outgoing}


def tool_call(event):
    return {"id": event["id"], "type": "function", "function": {
        "name": event["name"], "arguments": json.dumps(event["input"], ensure_ascii=False, allow_nan=False),
    }}


def completion(request, turn, ident):
    result = turn.result
    message = {"role": "assistant", "content": result.response or None}
    if turn.tools:
        message["tool_calls"] = [tool_call(event) for event in turn.tools]
    return {
        "id": ident, "object": "chat.completion", "created": int(time.time()), "model": request.model,
        "choices": [{"index": 0, "message": message,
                     "finish_reason": "tool_calls" if turn.tools else "stop"}],
        "usage": usage(result.usage),
        "seatmux": {key: value for key, value in result.to_dict().items()
                    if key not in {"response", "schema_version"}},
    }


def chunk(request, ident, delta, finish_reason=None):
    return {"id": ident, "object": "chat.completion.chunk", "created": int(time.time()),
            "model": request.model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}
