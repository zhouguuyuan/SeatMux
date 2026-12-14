# Public protocols and the Orchestra plugin

SeatMux maintains one implementation of accounts, official OAuth, quota observations, leases, and native process isolation. Its public protocols work independently of Orchestra. Orchestra can explicitly select an in-process plugin to reuse its routing, sessions, tool loop, IR, and success checks without starting a SeatMux wrapper for every session.

## Choose an integration

| Host | Interface | Scope |
| --- | --- | --- |
| Any language or project | `GET /v1/capabilities`, `POST /v1/tasks`, `POST /v1/chat/completions` | HTTP discovery, complete tasks, text/function-tool turns |
| Existing NDJSON subprocess integration | `seatmux model-session` | Retain existing calls without migration or host dependencies |
| Python asyncio application | `seatmux.sdk.ModelSession` / `run_task` | Object events, caller-owned tools, cancellation, complete tasks |
| Orchestra | `orchestra.backends:seatmux` entry point | Optional in-process transport in the same NativeMessages flow |

HTTP/NDJSON do not become private Orchestra message formats or claim universal provider-API compatibility. See the [Agent guide](AGENT.md) for HTTP model limits. The Python structural interface is `seatmux.protocol.ModelSessionProtocol`.

## Versions and discovery

```bash
seatmux schema
curl -4 --noproxy '*' --fail --silent --show-error http://127.0.0.1:8765/v1/capabilities
```

Discovery is static and read-only: no account probes, credential reads, or generation. Current values are `protocol_version=1` and plugin `api_version=1`. A `start` can declare its version; legacy NDJSON without one remains v1. Unknown versions fail before execution with `unsupported_protocol_version`, without silent downgrade or replay. The `ready` event confirms the actual version.

## Python sessions: tools remain caller-owned

Install SeatMux in the host's environment; Orchestra is not required. The state path below must be an independent SeatMux directory with official OAuth already completed. Do not copy host credentials.

```python
import asyncio
from seatmux.sdk import ModelSession

async def main():
    async with ModelSession(home="/absolute/path/to/seatmux-state") as session:
        await session.send({
            "type": "start", "protocol_version": 1,
            "model": "OFFICIAL_MODEL_ID", "prompt": "Use echo to return hello", "timeout": 60,
            "tools": [{"name": "echo", "description": "Return the supplied text unchanged", "input_schema": {
                "type": "object", "properties": {"value": {"type": "string"}},
                "required": ["value"]}}],
        })
        terminal = None
        while event := await session.receive():
            if event["type"] == "text":
                print(event["text"], end="", flush=True)
            elif event["type"] == "tool":
                # Only a side-effect-free echo; real tools need host permission checks.
                if event["name"] != "echo":
                    await session.send({"type": "tool_result", "id": event["id"],
                                        "content": "Tool not authorized", "is_error": True})
                else:
                    await session.send({"type": "tool_result", "id": event["id"],
                                        "content": event["input"]["value"]})
            elif event["type"] in ("done", "error"):
                terminal = event
        await session.wait()
        if not session.completion_success:
            raise RuntimeError(terminal)

asyncio.run(main())
```

After `send(start)`, only `tool_result/cancel` commands are accepted. Each session has one event consumer. Separate sessions can run concurrently with their own Store, queues, MCP, leases, and native process groups. `receive()` returns `None` after terminal events drain. `wait()` waits for the runner; `close()` is idempotent and awaits cleanup, including after repeated cancellation. The library neither installs host signal handlers, reads host stdin, nor writes protocol output to stdout.

Event/command queues are bounded, defaulting to 128/32 entries. Slow consumption returns `slow_consumer`, cancels, and cleans up the session. Terminal events have a reserved slot; event loss cannot masquerade as success. A full command queue returns `command_queue_full` before that command is delivered. Errors include redacted diagnostics and applicable repair guidance. Unreported actual model and usage stay unknown.

Complete tasks reuse the existing account-selection and validation pipeline:

```python
from seatmux.models import RunRequest
from seatmux.sdk import run_task

result = await run_task(
    RunRequest(agent="codex", prompt="Analyze only the project structure", cwd="/absolute/project", timeout=60),
    home="/absolute/path/to/seatmux-state",
)
```

Unauthorized business tools are not approved automatically. Started tasks are not switched to another account and replayed.

## Install into Orchestra

The plugin uses a standard Python entry point. It neither copies SeatMux source into Orchestra nor makes Orchestra mandatory for SeatMux.

```bash
# Use the actual interpreter of the existing Orchestra instance.
uv pip install --python "$ORCHESTRA_PY" /path/to/seatmux-0.1.0-py3-none-any.whl
"$ORCHESTRA_PY" -c 'from importlib.metadata import entry_points; print(list(entry_points(group="orchestra.backends", name="seatmux")))'
```

In the existing instance's candidate configuration, add only `transport: plugin` under its existing `external_sub`. Preserve `executable/home/model/timeout/allowed_tools`, pool order, and permissions. Complete-task CLI calls retain the existing executable. Validate through that instance's configuration loader, then use `orchestra publish`. `orchestra backends` or `/admin/backends` reports metadata discovery, transport, and whether loading has actually been verified. **Discovery is not generation acceptance.**

The plugin loads lazily only when explicitly enabled and requires `api_version=1`, `model_session`, and a session factory. Missing installation, import failures, and incompatible versions fail explicitly without hidden subprocess or paid-channel fallback. Without a SeatMux wrapper process, its exit code stays `null`, not fabricated zero. Actual ACP `stop_reason/auth_method/native_exit_code/process_cleanup` and SDK cleanup are still checked.

In-process transport shares the host Python failure domain; AGY and business tools do not become host-process execution, and OAuth/profile/bwrap isolation does not weaken. Enable only matching plugin versions. Keep the default subprocess transport when process-failure isolation is needed.

To revert, change candidate `transport` back to `subprocess` or remove it, then use the same publication path. The SDK package may remain installed. Reversion does not delete accounts, credentials, ledgers, or in-flight tasks. Do not forcibly restart an instance with active native sessions.

## Measurement and verification

```bash
.venv/bin/python -m pytest -q tests/test_sdk.py tests/test_messages_bridge.py tests/test_model_api.py
.venv/bin/python -P scripts/benchmark_protocol.py --samples 7 --rounds 16
```

The benchmark uses an explicitly synthetic executor with equivalent events, SQLite lifecycle, and tool round trips. The old path starts Python/SeatMux and uses NDJSON each time; the new path passes objects in an already-running host without wrapper startup or intermediate JSON encoding. Neither accesses providers or real accounts. Results measure **protocol overhead, not proportional model-generation or network speedup**. Output retains raw samples and medians for remeasurement on the deployment machine.

Recorded local measurement, 2026-12-12: seven alternating samples, 16 tool round trips and 4 KiB of text per round. Median total duration was approximately **782 ms for NDJSON subprocess versus 90 ms in-process**; first-ready medians were approximately **613 ms versus 82 ms**. This compares warm-host reuse with cold wrapper startup, not model generation. The script reproduces parameters, samples, and JSON output; these figures are not cross-machine guarantees.

For cross-package acceptance, install Orchestra in the same interpreter or explicitly provide its source and test dependencies, then run `PYTHONPATH=/path/to/Orchestra .venv/bin/python -m pytest -q tests/test_orchestra_sdk.py`. This follows real Orchestra NativeSession → registered entry point → SDK → synthetic native ACP/MCP through success, tool round trips, crashes, and permission denials. Missing optional host support skips the test; a skip is not successful integration.

## Design references

- [Python entry points](https://docs.python.org/3/library/importlib.metadata.html#entry-points): standard distribution metadata instead of a custom installation registry or dynamic path injection; explicitly load only the selected backend.
- [MCP standard transports](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports): retain ACP/MCP permission semantics rather than inventing a private business-tool execution protocol.
- [MCP Python SDK connection lifecycle](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/client/transports.md): long-lived hosts and explicit ownership. This implementation removes the local wrapper and JSON round trip rather than adding another HTTP connection pool.
