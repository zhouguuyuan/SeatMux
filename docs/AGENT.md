# Call SeatMux from an agent

Ordinary tasks need one local gateway request. Quota refresh, account checks, selection, authentication verification, and leases are handled internally. Users should complete official OAuth for their accounts beforehand; **agents do not need to inspect accounts or quota before every task**. To integrate another open-source project, use the public Python SDK, or install the in-process Orchestra plugin, see the [public protocol and plugin guide](INTEGRATION.md).

## 1. Start once and choose an interface

```bash
seatmux gateway --port 8765       # No browser; use ./seatmux.sh gateway from source.
seatmux schema                    # Optional read-only contract; no network or state creation.
```

An existing `seatmux start` / `ui` serves the same interfaces. Do not start a second process on the same port. Use `seatmux --home STATE_DIR gateway` for isolated state. All entry points share that state without changing global client base_url or sign-in.

The source launcher `./seatmux.sh` uses this checkout's virtual environment rather than a hard-coded old interpreter path. It runs `uv sync` only on first use, explicit `install`, or an invalid environment; relocation resynchronizes the editable installation. Ordinary commands do not require uv, and `--help` works offline. Sync failures retain the actual exit code and suggest Python, network/proxy, or permission checks. If the environment remains unusable, rebuild `.venv` manually: the launcher neither deletes it automatically nor replays business tasks. Regression: `.venv/bin/python -m pytest -q tests/test_launcher.py`.

| Goal | One request | Tool execution owner |
| --- | --- | --- |
| Complete subtask | `POST /v1/tasks` | Selected official harness in the specified project |
| Model/tool turn | `POST /v1/chat/completions` | Caller executes declared tools and returns complete history |

## 2. Complete subtasks: submit and receive the terminal result

```bash
curl -4 -sS http://127.0.0.1:8765/v1/tasks \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Analyze the project structure without modifying files","cwd":"/path/to/project"}'
```

`prompt/cwd` are required; `agent/model/timeout` are optional. Defaults are agy, the existing default model, and a 300-second total deadline. For CC/Codex, pass `"agent":"cc"` / `"agent":"codex"`. **Do not pass account or authentication parameters or poll a job.** The total deadline includes queueing, quota, authentication, and execution.

agy refreshes stale data through actual official quota queries and selects accounts atomically. CC/Codex do not fabricate quota; selection uses available profiles/leases and checks official OAuth. Candidates are considered only before delivery of the business prompt. Failures after execution do not switch accounts and replay. `cwd` must be a safe project directory, not root, HOME, state/credential directories, or an overlapping path.

Success requires HTTP 200 and `status=success`, with actual `RunResult` fields such as `response/usage/account/native_exit_code/protocol/stop_reason/process_cleanup`, not a job envelope. Controlled ACP `terminated/-15` can be successful; arbitrary negative exits or non-empty text alone cannot establish success.

**Whole-task native tool authorization:** when the caller has authorized agy to complete an entire task, pass `"allowed_tools":["*"]` over HTTP, or use `seatmux run --agent agy --model MODEL --cwd PROJECT --allow-tool '*'`. This covers native tools reported by agy without maintaining individual `read_file/edit_file/run_command` names as vendor tools evolve. SeatMux selects only the `allow_once` option actually offered by that ACP request, never permanent permission or global settings changes. Official denials, OAuth/account isolation, task scope, and no-replay-after-start rules remain unchanged. Omitting authorization retains interactive/deny defaults; exact names remain available for deliberately narrowing one task. This policy applies only to complete agy tasks, not the model MCP relay below or CC/Codex permissions.

References: [official ACP permissions](https://antigravity.google/docs/ide/extensions/acp/) and [native permission precedence](https://antigravity.google/docs/permissions.md). This uses native one-time options, not `--dangerously-skip-permissions` to bypass vendor policy. Regressions: `.venv/bin/python -m pytest -q tests/test_native_tool_policy.py tests/test_bugfixes.py tests/test_messages_bridge.py`.

## 3. Model interface: text or function-tool turns

```bash
curl -4 -sS http://127.0.0.1:8765/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"agy/MODEL_ID","messages":[{"role":"user","content":"Explain atomic leases in one sentence"}]}'
```

Replace `MODEL_ID` with a verified official model ID. Responses use Chat Completions `choices[].message/finish_reason`; `stream:true` returns SSE, with `[DONE]` only after a normal terminal state. Compatible clients may use `http://127.0.0.1:8765/v1`, omitting API token-limit parameters.

With an existing OpenAI Python client, a minimal text call is:

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8765/v1", api_key="local-unused")
reply = client.chat.completions.create(
    model="agy/MODEL_ID", messages=[{"role": "user", "content": "Hello"}])
print(reply.choices[0].message.content)
```

The local service requires no real API key; the placeholder above is not used for authentication.

Each model request creates a private ACP session and reconstructs context from complete structured history with roles/tool IDs. Processes, MCP, and leases are reclaimed afterward. Failed or cancelled attempts with reserved accounts still enter the existing minimal run summary, preserving status, native exit code, and duration without prompts or response bodies. Specific errors return through the calling protocol; failed tasks are not omitted from history. **There are no sticky IDs, session tables, or persistent cross-task mappings.** The model channel neither mounts user projects nor executes caller file/Shell tools.

### MCP relay and discovery

The ACP relay supports legacy `mcp_seatmux_tN` and lazy `call_mcp_tool` introduced in agy 1.5.26 ([official MCP documentation](https://antigravity.google/docs/mcp/), [CLI changelog](https://github.com/google-antigravity/antigravity-cli/blob/main/CHANGELOG.md)). Lazy calls accept structured `rawInput` containing exactly `ServerName/ToolName/Arguments`: the server must be this session's registered `seatmux`, the tool must belong to this session's declared set, arguments must be an object, and only `allow_once` is selected. This authorizes relay transport only; actual business tools still await caller permission checks and `tool_result`. Other servers, unknown tools, native commands, or unclear fields remain denied. Do not infer permission from a title. For `permission_required`, verify the actual tool identity and declaration rather than changing global permissions. Model-bridge denial diagnostics retain only tool `name/kind`, not `title/raw_input` that may contain command arguments or credentials. JSON and SSE errors follow the same contract. Regressions: `.venv/bin/python -m pytest -q tests/test_messages_bridge.py tests/test_model_api.py`.

To avoid lazy discovery depending on forbidden native file reads, the relay preloads two small entry points: `tool_catalog` returns declared names/descriptions or a selected tool's full schema; `tool_dispatch` forwards by original name while still awaiting caller approval and results. Original `tN` MCP tools remain compatible. Business schemas are not all forced eager, avoiding truncation by agy's customization budget. Both entry points use `_meta["antigravity/alwaysLoad"]` from the official [1.5.26 release notes](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.26) without relaxing native file/Shell permissions. Unknown names or invalid arguments return MCP `isError` and can be corrected in the same session, not handled through disconnection or cross-model replay. Regressions: `.venv/bin/python -m pytest -q tests/test_tool_discovery.py tests/test_messages_bridge.py tests/test_model_api.py`.

### Direct NDJSON sessions

With `model-session`, every line must be a JSON object. The initial `start.prompt` must be a string and `model` a non-empty string; subsequent `tool_result.id` must be a non-empty ID for a pending call in this session. Tool catalogs must be lists with unique non-empty string names, string descriptions, and object `input_schema` when provided. Validation happens before account reservation and native startup; compatible defaults for omitted descriptions/schemas remain. Invalid messages return structured `error` and end the session. If work started, MCP, native processes, and leases are cleaned first, without automatic replay or a promise of retry within the ended NDJSON session. Return ordinary business tool failures as valid `tool_result` with `is_error`. Regressions: `.venv/bin/python -m pytest -q tests/test_messages_bridge.py tests/test_model_api.py`.

The native NDJSON bridge accepts standard `tool_reference` blocks from caller `ToolSearch`, using `tool_name`. Before returning to MCP, it expands references to text containing the name, full schema, and relay entry point, preserving ordinary text and `is_error`. References must point to tools declared in the initial `tools`. Unknown or malformed references fail explicitly; search results neither register new tools nor modify caller history. References: [custom tool search](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool#custom-tool-search-implementation), [MCP tool result content](https://modelcontextprotocol.io/specification/2025-06-18/server/tools#tool-result).

NDJSON `tool_result` also converts client inline base64 `image.source` to MCP `image.data/mimeType` for PNG, JPEG, GIF, and WebP, preserving text order, error flags, and image annotations. Existing MCP images are unchanged. URL sources or missing valid fields fail explicitly without fetching external URLs. This does not add inbound Chat Completions multimodal support. Regression: `.venv/bin/python -m pytest -q tests/test_tool_result_images.py`.

### Minimal tool loop

This side-effect-free echo runs in the caller. Real tools still require the caller's own permission checks:

```python
import json
from urllib.request import ProxyHandler, Request, build_opener

url = "http://127.0.0.1:8765/v1/chat/completions"
messages = [{"role": "user", "content": "Call echo with Hello, then explain the result"}]
tools = [{"type": "function", "function": {"name": "echo", "parameters": {
    "type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]}}}]
http = build_opener(ProxyHandler({}))
for _ in range(30):
    data = json.dumps({"model": "agy/MODEL_ID", "messages": messages, "tools": tools}).encode()
    with http.open(Request(url, data=data, headers={"Content-Type": "application/json"}), timeout=310) as r:
        choice = json.load(r)["choices"][0]
    message = choice["message"]
    if choice["finish_reason"] != "tool_calls":
        print(message["content"])
        break
    messages.append(message)
    for call in message["tool_calls"]:
        assert call["function"]["name"] == "echo"
        args = json.loads(call["function"]["arguments"])
        assert isinstance(args.get("value"), str)
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": args["value"]})
else:
    raise RuntimeError("Caller turn budget reached; stopping without automatic replay")
```

Preserve and return every assistant `tool_calls` entry and matching tool result with the same ID. Unknown, duplicate, or missing IDs are rejected before startup. `finish_reason=tool_calls` means the model yielded control, not that the whole task succeeded. Original ACP `stop_reason` is not rewritten as end_turn.

**Current model capabilities:** agy ACP, text, function tools, `tool_choice:auto/none`, `n=1`, JSON/SSE. CC/Codex currently support complete-task mode only; model requests return `unsupported_backend`. Multimodal input, forced tools, strict schemas, structured output, and sampling controls return `unsupported_parameter`. ACP has no generic enforceable token cap, so explicit `max_tokens/max_completion_tokens` are rejected rather than ignored. Total timeouts and output size limits remain. These are bounded compatibility interfaces, not complete OpenAI/Anthropic APIs.

## 4. Failures and diagnostics

- Inspect HTTP status and `error.code/message`, plus optional `hint`: invalid input 400, queue/account busy 429, unavailable resources/authentication 503, total timeout 504, execution failure 502. Errors after streaming starts are SSE errors without a false-success `[DONE]`.
- Native CC/Codex failures prioritize official JSON `error.message` / `errors` / error results and useful stderr, rather than only `exit code xxx`. Preserve native exit code, session ID, and received usage; signals use names such as `SIGTERM`. Diagnostics are bounded and sanitized, without full events or tool arguments. Common failures include hints. Permission denial, expired sign-in, cancellation, timeout, and output limits remain distinct. Existing text does not turn nonzero exit into success.
- Timeout, disconnection, and errors may follow side effects. Inspect the workspace before redispatching. Disconnecting or closing the service cancels owned requests and waits for cleanup without cancelling other tasks.
- Use `accounts list`, `doctor --json`, and `quota show` only for diagnosis. Unknown, stale, failed-refresh, and busy states do not prove exhausted quota. Users add accounts and complete official authentication through `accounts add` / `accounts login`, not by passing tokens/codes to business endpoints.
- Unknown usage/served models remain unknown, never inferred from requested models or account configuration. Prompts/responses are not stored in the database; callers retain needed results.
- Existing `run` CLI (one stdout JSON object) and advanced `model-session` NDJSON remain available. The latter supports older gateways and is not a prerequisite for the model HTTP interface.

Native diagnostics reference [cloud-init ProcessExecutionError](https://github.com/canonical/cloud-init/blob/main/cloudinit/subp.py), keeping exit code, stdout/stderr, and cause separate. The implementation reuses existing standard-library process supervision rather than introducing another execution framework. Regressions: `.venv/bin/python -m pytest -q tests/test_native_diagnostics.py tests/test_native.py tests/test_agent_cli.py`.

Loopback only. Same-machine processes can access the service; it is not a security boundary between local processes. Do not reverse-proxy it publicly, enable cross-origin access, or send credentials to this interface.
