"""Standard ACP model sessions and caller-owned tool relay; caller tools are not executed here.

stdin/stdout use NDJSON: start, tool_result, cancel -> ready, text, tool, done/error.
MCP listens only on loopback, with random per-session credentials. The owner completes pending tools/call requests through tool_result.
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import secrets
import signal
import sys
import tempfile
import time
from dataclasses import dataclass

import acp
from acp.schema import ClientCapabilities, Implementation, TextContentBlock

from seatmux.adapters.acp import _Client, _configure_model, _model_dump, _read_stderr
from seatmux.adapters.agy_isolation import prepare_agy_launch
from seatmux.adapters.registry import validate_account
from seatmux.models import RunRequest, RunResult, SeatMuxError
from seatmux.operations import protected_paths, reserve_request
from seatmux.protocol import API_VERSION, validate_version
from seatmux.runtime import official_command, terminate_process, validate_oauth_config

MAX_MESSAGE = 8 * 1024 * 1024

# Preload only two small relay entry points so large tool sets do not consume the agy customization budget.
# Schema discovery does not access files; business tool calls must still wait for the caller tool_result.
CATALOG_TOOL = "tool_catalog"
DISPATCH_TOOL = "tool_dispatch"


class ToolRelay:
    """The relay accepts only tools declared in this request; tool identity is never inferred from model output."""

    def __init__(self, tools, emit):
        if (not isinstance(tools, list) or any(not isinstance(tool, dict)
                or not isinstance(tool.get("name"), str) or not tool["name"]
                or not isinstance(tool.get("description", ""), str)
                or not isinstance(tool.get("input_schema", {}), dict) for tool in tools)):
            raise ValueError("Tool catalog must be a list; names must be nonempty strings, descriptions must be strings, and input_schema must be an object")
        self._positions = {tool["name"]: i for i, tool in enumerate(tools)}
        if len(self._positions) != len(tools):
            raise ValueError("Tool names must be unique")
        self.tools = {f"t{i}": tool.copy() for i, tool in enumerate(tools)}
        self.emit = emit
        self.pending = {}
        self.token = secrets.token_urlsafe(32)
        self.server = None
        self.port = None
        self.connections = set()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.http, "127.0.0.1", 0, limit=MAX_MESSAGE)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def close(self):
        if self.server:
            self.server.close()
        # On Python 3.12+, wait_closed also waits for existing connections; release tool waits and close connections first.
        for future in self.pending.values():
            future.cancel()
        self.pending.clear()
        for task in tuple(self.connections):
            task.cancel()
        if self.connections:
            await asyncio.gather(*self.connections, return_exceptions=True)
        if self.server:
            await self.server.wait_closed()

    @property
    def registered_names(self):
        return {*self.tools, CATALOG_TOOL, DISPATCH_TOOL} if self.tools else set()

    def definitions(self):
        tools = [{"name": key, "description": f"{value['name']}: {value.get('description', '')}".rstrip(': '),
                  "inputSchema": value.get("input_schema", {"type": "object"})}
                 for key, value in self.tools.items()]
        if not tools:
            return tools
        names = list(self._positions)
        catalog = ", ".join(f"{key}={tool['name']}" for key, tool in self.tools.items())
        tools.extend([
            {"name": CATALOG_TOOL, "description":
             "Caller tools: " + catalog +
             ". names=[] lists descriptions; pass original names for schemas. "
             "Use tool_dispatch if schema is known. Never use native files or shell.",
             "inputSchema": {"type": "object", "properties": {
                 "names": {"type": "array", "items": {"type": "string", "enum": names}}},
                 "additionalProperties": False}, "_meta": {"antigravity/alwaysLoad": True}},
            {"name": DISPATCH_TOOL, "description":
             "Dispatch by original name. Use tool_catalog only for missing schemas. "
             "Caller approves and executes; no local execution.",
             "inputSchema": {"type": "object", "properties": {
                 "name": {"type": "string", "enum": names}, "arguments": {"type": "object"}},
                 "required": ["name", "arguments"], "additionalProperties": False},
             "_meta": {"antigravity/alwaysLoad": True}},
        ])
        return tools

    async def call(self, name, arguments):
        if not isinstance(arguments, dict):
            raise ValueError("Unknown tool or invalid arguments")
        if name == CATALOG_TOOL:
            names = arguments.get("names", [])
            if (set(arguments) - {"names"} or not isinstance(names, list)
                    or any(not isinstance(value, str) or value not in self._positions for value in names)):
                raise ValueError("Unknown tool or invalid arguments")
            # Preserve declaration order while deduplicating; a single lookup avoids scanning the catalog.
            selected = (self.tools[f"t{i}"] for i in sorted({self._positions[n] for n in names})) if names else self.tools.values()
            tools = [{"name": tool["name"], "description": tool.get("description", ""),
                      **({"input_schema": tool.get("input_schema", {"type": "object"})} if names else {})}
                     for tool in selected]
            return {"content": [{"type": "text", "text": json.dumps({"tools": tools}, ensure_ascii=False, separators=(",", ":"))}]}
        if name == DISPATCH_TOOL:
            if set(arguments) != {"name", "arguments"} or not isinstance(arguments["name"], str):
                raise ValueError("Unknown tool or invalid arguments")
            if arguments["name"] not in self._positions:
                raise ValueError("Unknown tool or invalid arguments")
            name = f"t{self._positions[arguments['name']]}"
            arguments = arguments["arguments"]
        if name not in self.tools or not isinstance(arguments, dict):
            raise ValueError("Unknown tool or invalid arguments")
        call_id = "toolu_" + secrets.token_hex(16)
        future = asyncio.get_running_loop().create_future()
        self.pending[call_id] = future
        self.emit({"type": "tool", "id": call_id, "name": self.tools[name]["name"], "input": arguments})
        try:
            return await future
        finally:
            self.pending.pop(call_id, None)

    def resolve(self, result):
        if not isinstance(result, dict) or not isinstance(result.get("id"), str) or not result["id"]:
            raise ValueError("Tool results must include a nonempty string ID")
        future = self.pending.get(result["id"])
        if future is None or future.done():
            raise ValueError("Unknown or duplicate tool result")
        content = result.get("content", "")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if not isinstance(content, list):
            raise ValueError("Tool results must be text or a list of content blocks")
        normalized = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_reference":
                # Anthropic expands references automatically; MCP does not. Resolve schemas only from the catalog declared at startup.
                name = block.get("tool_name")
                if not isinstance(name, str) or name not in self._positions:
                    raise ValueError("Tool reference was not declared in this request or lacks a valid tool_name")
                key = f"t{self._positions[name]}"
                tool = self.tools[key]
                definition = {"name": tool["name"], "description": tool.get("description", ""),
                              "input_schema": tool.get("input_schema", {"type": "object"}),
                              "mcp_tool": key, "dispatch_tool": DISPATCH_TOOL}
                normalized.append({"type": "text", "text": json.dumps(definition, ensure_ascii=False, separators=(",", ":"))})
            elif isinstance(block, dict) and block.get("type") == "image" and "source" in block:
                source = block["source"]
                if (not isinstance(source, dict) or source.get("type") != "base64"
                        or source.get("media_type") not in ("image/png", "image/jpeg", "image/gif", "image/webp")
                        or not isinstance(source.get("data"), str) or not source["data"]):
                    raise ValueError("Image results require valid inline base64 image data; URLs are not fetched automatically")
                image = {"type": "image", "data": source["data"], "mimeType": source["media_type"]}
                if "annotations" in block:
                    image["annotations"] = block["annotations"]
                normalized.append(image)
            else:
                normalized.append(block)
        future.set_result({"content": normalized, "isError": bool(result.get("is_error"))})

    async def http(self, reader, writer):
        task = asyncio.current_task()
        self.connections.add(task)
        status, payload = 200, None
        try:
            async with asyncio.timeout(30):
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                headers = {key.lower(): value for key, value in
                           (line.split(":", 1) for line in lines[1:] if ":" in line)}
                if not hmac.compare_digest(headers.get("authorization", "").strip(), "Bearer " + self.token):
                    status = 401
                elif not lines[0].startswith("POST /mcp "):
                    status = 405
                else:
                    size = int(headers.get("content-length", "0"))
                    if not 0 < size <= MAX_MESSAGE:
                        raise ValueError("MCP request is too large or missing its length")
                    message = json.loads(await reader.readexactly(size))
            if status == 200:
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    raise ValueError("MCP request must be a JSON-RPC object")
                method = message.get("method")
                params = message.get("params", {})
                if not isinstance(method, str) or not isinstance(params, dict):
                    raise ValueError("Invalid MCP method or parameter format")
                if method.startswith("notifications/"):
                    status = 202
                else:
                    if method == "initialize":
                        result = {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                                  "capabilities": {"tools": {}}, "serverInfo": {"name": "seatmux-tools", "version": "1"}}
                    elif method == "tools/list":
                        result = {"tools": self.definitions()}
                    elif method == "tools/call":
                        try:
                            result = await self.call(params.get("name"), params.get("arguments", {}))
                        except (ValueError, TypeError):
                            # Return tool errors in valid MCP requests for model correction; do not disguise them as HTTP disconnects.
                            result = {"content": [{"type": "text", "text": "Unknown tool or invalid arguments; use tool_catalog to retrieve the tool schema first."}],
                                      "isError": True}
                    elif method == "ping":
                        result = {}
                    else:
                        raise ValueError("Unsupported MCP method")
                    payload = {"jsonrpc": "2.0", "id": message.get("id"), "result": result}
        except (ValueError, TypeError, KeyError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
            status = 400
        except asyncio.CancelledError:
            raise
        finally:
            if not writer.is_closing():
                data = json.dumps(payload).encode() if payload is not None else b""
                writer.write((f"HTTP/1.1 {status} Result\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n").encode() + data)
                with contextlib.suppress(ConnectionError):
                    await writer.drain()
                writer.close()
            self.connections.discard(task)


class ModelClient(_Client):
    def __init__(self, emit):
        super().__init__()
        self.emit = emit
        self.relay_tools = set()

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        # Allow only connections to the relay registered by this process, not execution of client business tools.
        # Actual operations wait on the tools/call Future; the caller must execute them through its native permission flow and return the result.
        name = getattr(tool_call, "name", None)
        registered = name in self.relay_tools
        if name == "call_mcp_tool":
            # Lazy MCP calls in agy 1.5.26 use wrapper names; accept only structured targets, never inferred titles.
            raw = getattr(tool_call, "raw_input", None)
            registered = (isinstance(raw, dict) and raw.keys() == {"ServerName", "ToolName", "Arguments"}
                          and raw["ServerName"] == "seatmux" and isinstance(raw["ToolName"], str)
                          and "mcp_seatmux_" + raw["ToolName"] in self.relay_tools
                          and isinstance(raw["Arguments"], dict))
        if registered:
            option = next((o for o in options if o.kind == "allow_once"), None)
            if option is not None:
                return acp.schema.RequestPermissionResponse(
                    outcome=acp.schema.AllowedOutcome(option_id=option.option_id))
        # Record only tool identity for diagnostics, never arguments or credentials; deny all other permissions.
        self.denied_tool = {"name": getattr(tool_call, "name", None),
                            "kind": getattr(tool_call, "kind", None)}
        return await super().request_permission(session_id, tool_call, options, **kwargs)

    async def session_update(self, session_id, update, **kwargs):
        await super().session_update(session_id, update, **kwargs)
        if (isinstance(update, acp.schema.AgentMessageChunk)
                and isinstance(update.content, TextContentBlock) and not self.output_exceeded):
            self.emit({"type": "text", "text": update.content.text})
        elif isinstance(update, acp.schema.UsageUpdate):
            self.emit({"type": "usage", "usage": self.usage})


@dataclass
class ModelTurn:
    result: RunResult
    tools: list


async def execute_model(store, initial, reader, emit, *, single_turn=False, quota_pool=None,
                        receive_command=None, diagnostic_sink=None):
    """Shared model executor: pass objects in-process, preserve NDJSON compatibility, and yield HTTP single turns at tool requests."""
    validate_version(initial)
    process = None
    connection = None
    stderr_task = None
    lease = None
    result = None
    started = time.monotonic()
    tools = []
    tool_ready = asyncio.Event()

    def event(message):
        if single_turn and message.get("type") == "tool":
            tools.append(message)
            tool_ready.set()
        emit(message)

    if not isinstance(initial.get("prompt"), str):
        raise ValueError("prompt must be a string")
    if not isinstance(initial.get("model"), str) or not initial["model"]:
        raise SeatMuxError("model_required", "model must be a nonempty string")
    client = ModelClient(event)
    timeout = initial.get("timeout", 300)
    if type(timeout) not in (float, int) or not 0 < timeout <= 3600:
        raise ValueError("timeout must be a finite positive number no greater than 3600 seconds")
    deadline = asyncio.get_running_loop().time() + timeout
    relay = ToolRelay(initial.get("tools", []), event)
    with tempfile.TemporaryDirectory(prefix="seatmux-model-") as workspace:
        request = RunRequest("antigravity", initial["prompt"], initial["model"], "auto", workspace, timeout)
        try:
            async with asyncio.timeout_at(deadline):
                spec, request, account, lease = await reserve_request(store, request, quota_pool=quota_pool)
            validate_account(spec, account, state_home=store.home, protected_paths=protected_paths(store))
            validate_oauth_config(spec, account)
            argv, env, cwd = prepare_agy_launch(account, official_command(spec, account, spec.run_args),
                state_home=store.home, workspace=workspace, protected_paths=protected_paths(store), private_runtime=True)
            async with asyncio.timeout_at(deadline):
                process = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env, cwd=cwd,
                    start_new_session=True, umask=0o077)
            stderr_task = asyncio.create_task(_read_stderr(process.stderr))
            connection = acp.connect_to_agent(client, process.stdin, process.stdout)
            async with asyncio.timeout_at(deadline), relay:
                initialized = await connection.initialize(acp.PROTOCOL_VERSION,
                    client_capabilities=ClientCapabilities(fs={"readTextFile": False, "writeTextFile": False}, terminal=False),
                    client_info=Implementation(name="seatmux-model", version="1"))
                if "oauth-personal" not in {m.id for m in initialized.auth_methods}:
                    raise SeatMuxError("auth_mode_unverified", "Official ACP did not declare personal OAuth")
                await connection.authenticate("oauth-personal")
                server = acp.schema.HttpMcpServer(name="seatmux", type="http",
                    url=f"http://127.0.0.1:{relay.port}/mcp",
                    headers=[{"name": "Authorization", "value": "Bearer " + relay.token}])
                client.relay_tools = {"mcp_seatmux_" + name for name in relay.registered_names}
                session = await connection.new_session(cwd=workspace, mcp_servers=[server] if relay.tools else [])
                model_config = await _configure_model(connection, session, request.model, account.agent)
                emit({"type": "ready", "account": account.name, "model_config": model_config,
                      "auth_method": "oauth-personal", "session_id": session.session_id,
                      "protocol_version": API_VERSION})

                end_of_input = object()

                async def next_command():
                    if receive_command is not None:
                        return await receive_command()
                    line = await reader.readline()
                    return json.loads(line) if line else end_of_input

                async def inputs():
                    while (command := await next_command()) is not end_of_input:
                        if not isinstance(command, dict):
                            raise ValueError("Messages must be JSON objects")
                        if command.get("type") == "cancel":
                            raise SeatMuxError("cancelled", "Caller cancelled the session")
                        if command.get("type") != "tool_result":
                            raise ValueError("Only tool_result or cancel is accepted")
                        relay.resolve(command)
                    raise SeatMuxError("cancelled", "Caller disconnected")

                prompt = asyncio.create_task(connection.prompt(session.session_id, [TextContentBlock(text=request.prompt)]))
                commands = asyncio.create_task(tool_ready.wait() if single_turn else inputs())
                try:
                    done, _ = await asyncio.wait([prompt, commands], return_when=asyncio.FIRST_COMPLETED)
                    if commands in done and not single_turn:
                        await commands
                    response = None if single_turn and tools else await prompt
                    if client.permission_required:
                        raise SeatMuxError("permission_required", "Tool request was not authorized: " + json.dumps(client.denied_tool, ensure_ascii=False))
                    if client.output_exceeded:
                        raise SeatMuxError("output_limit", "ACP text exceeds the output limit")
                    if response is not None and response.stop_reason != "end_turn":
                        raise SeatMuxError("incomplete_turn", f"ACP did not finish normally: {response.stop_reason}")
                    usage = (_model_dump(response.usage) if response is not None and response.usage is not None
                             else client.usage)
                    result = RunResult(agent=request.agent, account=account.name, model=request.model,
                        status="tool_use" if response is None else "success", response="".join(client.text),
                        protocol="acp", stop_reason=None if response is None else response.stop_reason,
                        auth_method="oauth-personal", usage=usage, model_config=model_config)
                finally:
                    # Release MCP Futures and connections before awaiting prompt cancellation to avoid deadlock during tool cleanup.
                    await relay.close()
                    for task in (prompt, commands):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(prompt, commands, return_exceptions=True)
        except BaseException as exc:
            if lease and result is None:
                # As with the run channel, reserved attempts retain minimal failure or cancellation metadata, never message bodies.
                was_cancelled = isinstance(exc, asyncio.CancelledError) or getattr(exc, "code", None) == "cancelled"
                result = RunResult(agent=request.agent, account=account.name, model=request.model,
                                   status="cancelled" if was_cancelled else "error")
            exc.native_started = process is not None
            raise
        finally:
            async def cleanup():
                try:
                    if process:
                        if process.stdin:
                            process.stdin.close()
                        state = await terminate_process(process)
                        if result:
                            result.native_exit_code = process.returncode
                            result.process_cleanup = state
                            valid = ((state == "exited" and process.returncode == 0)
                                     or (state == "terminated" and process.returncode == -15))
                            if not valid:
                                result.status = "error"
                                result.error = {"code": "process_cleanup_failed", "message": "Native process did not exit cleanly"}
                    if stderr_task:
                        try:
                            diagnostic = await asyncio.wait_for(stderr_task, timeout=0.5)
                            if diagnostic and not single_turn:
                                if diagnostic_sink is not None:
                                    diagnostic_sink(diagnostic)
                                else:
                                    print(diagnostic, file=sys.stderr, flush=True)
                        except TimeoutError:
                            stderr_task.cancel()
                            await asyncio.gather(stderr_task, return_exceptions=True)
                    if connection:
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(connection.close(), timeout=0.5)
                except BaseException:
                    if result:
                        result.status = "error"
                        result.error = {"code": "process_cleanup_failed", "message": "Native process cleanup failed; completion cannot be confirmed"}
                    raise
                finally:
                    if result:
                        result.duration_seconds = time.monotonic() - started
                    if lease:
                        store.release(lease, result)

            cleanup_task = asyncio.create_task(cleanup(), name="seatmux.model.cleanup")
            cancelled = False
            while True:
                try:
                    await asyncio.shield(cleanup_task)
                    break
                except asyncio.CancelledError:
                    cancelled = True
            if cancelled:
                raise asyncio.CancelledError
    return ModelTurn(result, tools) if single_turn else result


async def serve(store):
    reader = asyncio.StreamReader(limit=MAX_MESSAGE)
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, task.cancel)

    def emit(message):
        print(json.dumps(message, ensure_ascii=False, allow_nan=False), flush=True)

    try:
        initial = json.loads(await reader.readline())
        if not isinstance(initial, dict) or initial.get("type") != "start":
            raise ValueError("The first message must be start")
        result = await execute_model(store, initial, reader, emit)
        emit({"type": "done", **result.to_dict()})
        return 0 if result.status == "success" else 1
    except (SeatMuxError, ValueError, TimeoutError, OSError) as exc:
        emit({"type": "error", "status": "error", "native_started": getattr(exc, "native_started", None), "error": {
            "code": getattr(exc, "code", "timeout" if isinstance(exc, TimeoutError) else "model_bridge_failed"),
            "message": str(exc)}})
        return 1
    finally:
        transport.close()
        loop.remove_signal_handler(signal.SIGTERM)
