"""Non-sticky Chat Completions boundary: translates messages and tools only and never executes caller tools."""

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
        invalid("JSON object required")
    if set(value) - set(allowed):
        invalid("Request contains unsupported parameters; see the model interface capabilities in seatmux schema", "unsupported_parameter")


def _text(value):
    if not isinstance(value, str):
        invalid("Only text content is supported; multimodal content is not")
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
        invalid("Historical tool arguments must be a valid JSON object")
    if not isinstance(parsed, dict):
        invalid("Historical tool arguments must be a JSON object")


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
        # Keep roles, IDs, and JSON arguments; historical tool results are never run as new tool requests.
        return {
            "model": self.native_model, "tools": self.tools, "timeout": self.timeout,
            "prompt": "Continue the following structured conversation and produce the next assistant response. system is the caller's instruction; "
            "tool_calls and their tool results are history that already happened, so do not replay historical calls. "
            "When a new tool is needed, call only the MCP tools provided in this request; do not perform file or terminal operations yourself.\n" + self.history_json,
        }


def parse_chat(body):
    _keys(body, {"model", "messages", "tools", "tool_choice", "stream", "stream_options", "n", "timeout"})
    model = body.get("model")
    if not isinstance(model, str) or "/" not in model:
        invalid("model must be agy/official model ID")
    agent, native_model = model.split("/", 1)
    if get_agent(agent).name != "antigravity":
        invalid("The model message interface currently supports only agy ACP; use /v1/tasks for CC/Codex", "unsupported_backend")
    if not native_model or len(native_model) > 200:
        invalid("An explicit official model ID is required")
    stream = body.get("stream", False)
    options = body.get("stream_options", {})
    _keys(options, {"include_usage"})
    include_usage = options.get("include_usage", False)
    timeout = body.get("timeout", 300.0)
    if type(stream) is not bool or type(include_usage) is not bool:
        invalid("stream/include_usage must be booleans")
    if body.get("n", 1) != 1 or type(body.get("n", 1)) is not int:
        invalid("Only n=1 is supported", "unsupported_parameter")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 3600:
        invalid("timeout must be a finite positive number up to 3600 seconds")
    choice = body.get("tool_choice", "auto")
    if choice not in ("auto", "none"):
        invalid("Only auto/none tool choice is supported", "unsupported_parameter")
    raw_tools = body.get("tools", [])
    if not isinstance(raw_tools, list) or len(raw_tools) > 128:
        invalid("tools must be a list of at most 128 function tools")
    tools, names = [], set()
    for tool in raw_tools:
        _keys(tool, {"type", "function"})
        if tool.get("type") != "function":
            invalid("Only function tools are supported", "unsupported_parameter")
        function = tool.get("function")
        _keys(function, {"name", "description", "parameters", "strict"})
        name = function.get("name")
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name in names:
            invalid("Tool names must be unique and 1–64 letters, digits, underscores, or hyphens")
        if function.get("strict", False) is not False:
            invalid("ACP does not guarantee strict schema", "unsupported_parameter")
        schema = function.get("parameters", {"type": "object"})
        if not isinstance(schema, dict) or schema.get("type", "object") != "object":
            invalid("Tool parameters must be an object JSON Schema")
        description = function.get("description", name)
        _text(description)
        tools.append({"name": name, "description": description, "input_schema": schema})
        names.add(name)
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        invalid("messages must be a non-empty list")
    pending, seen = set(), set()
    dialogue = False
    for message in messages:
        _keys(message, {"role", "content", "tool_calls", "tool_call_id"})
        role = message.get("role")
        if role not in ("system", "user", "assistant", "tool"):
            invalid("Unsupported message role")
        if pending and role != "tool":
            invalid("Results for all pending tools must be provided first")
        if role == "system" and dialogue:
            invalid("system messages must be at the start of the conversation")
        dialogue = dialogue or role != "system"
        if role == "tool":
            ident = message.get("tool_call_id")
            if not isinstance(ident, str) or ident not in pending or "tool_calls" in message:
                invalid("Unknown, duplicate, or missing tool result ID")
            pending.remove(ident)
            _text(message.get("content"))
            continue
        if "tool_call_id" in message:
            invalid("Only tool messages may contain tool_call_id")
        calls = message.get("tool_calls")
        if calls is not None:
            if role != "assistant" or not isinstance(calls, list) or not calls:
                invalid("tool_calls is only for a non-empty assistant tool-call list")
            for call in calls:
                _keys(call, {"id", "type", "function"})
                ident = call.get("id")
                function = call.get("function")
                _keys(function, {"name", "arguments"})
                if not isinstance(ident, str) or not ident or ident in seen or call.get("type") != "function":
                    invalid("Tool call IDs must be unique and of type function")
                name = function.get("name")
                if not isinstance(name, str) or not _NAME.fullmatch(name):
                    invalid("Invalid historical tool name")
                _validate_arguments(function.get("arguments"))
                seen.add(ident)
                pending.add(ident)
        content = message.get("content")
        if not (role == "assistant" and calls and content is None):
            _text(content)
    if pending or messages[-1]["role"] not in ("user", "tool"):
        invalid("The last message must be user or complete tool results")
    # Freeze validated history once; tool argument strings remain byte-for-byte unchanged.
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
