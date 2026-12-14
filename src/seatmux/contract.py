"""Generate the read-only invocation contract from existing CLI definitions without probing installation, credentials, or remote state."""

from __future__ import annotations

import argparse
from dataclasses import fields
from pathlib import Path

from seatmux import __version__
from seatmux.adapters.registry import AGENTS, ALIASES
from seatmux.models import RunResult
from seatmux.protocol import capabilities

_HINTS = {
    "invalid_arguments": "See seatmux schema or the subcommand's --help; --home must come before the subcommand.",
    "unknown_agent": "Run seatmux schema to see agent names and aliases.",
    "model_required": "agy auto routing requires --model; use a confirmed official model ID.",
    "unknown_quota_group": "Confirm the model's official quota group; agy supports gemini and 3p and never guesses unknown models.",
    "prompt_required": "Provide a non-empty task through --prompt, --prompt-file, or stdin; do not combine sources.",
    "prompt_file_error": "Check that the task file is readable UTF-8; you can also provide the task through --prompt or stdin.",
    "invalid_cwd": "--cwd must be an existing project directory, not the root, state, or credential directory.",
    "invalid_timeout": "--timeout is in seconds, must be a finite positive number, and covers selection, verification, and execution.",
    "account_not_found": "Run accounts list --agent AGENT --json to find account IDs under the same --home.",
    "account_agent_mismatch": "Run accounts list --agent AGENT --json and choose an account ID that belongs to that agent.",
    "account_disabled": "Check accounts list; the account is disabled and no other account is substituted automatically.",
    "account_busy": "The account is at its concurrency limit or under maintenance; do not raise limits to bypass maintenance or replay a started task.",
    "no_eligible_account": "The gateway already handles internal selection and agy stale refresh; to diagnose, check accounts list and quota show. Unknown or busy does not mean exhausted. The legacy run CLI needs an explicit account for CC/Codex.",
    "no_available_account": "Fix the official sign-in or profile configuration using the returned verification reasons; do not pass tokens or treat authentication failure as quota exhaustion.",
    "agent_not_installed": "Run doctor --agent AGENT --json to inspect installation; the user installs the official CLI, nothing is downloaded automatically.",
    "oauth_profile_required": "Use an independent managed OAuth account; authorize officially through accounts add and accounts login without copying credentials.",
    "auth_mode_forbidden": "Only official personal-subscription OAuth is allowed; do not switch to API keys, paid fallback, or pasted credentials.",
    "oauth_config_conflict": "Ask the user to fix the independent profile's authentication configuration and verify again; do not inject tokens or bypass checks.",
    "auth_isolation_unavailable": "Restore a supported account-isolation environment; do not fall back to the host sign-in or disable isolation.",
    "permission_required": "This task did not authorize the tool, or the native agent offered no one-time allow option; agy complete tasks can use --allow-tool '*' to authorize all native tools, and exact names also work. Model relay still requires caller-declared tools. Do not automatically replay a started task or bypass a denial through another target.",
    "timeout": "The task may already have had side effects; check the workspace and original error, and do not blindly redispatch.",
    "auth_required": "The selected account needs official sign-in; run seatmux accounts login ACCOUNT_ID, then verify with seatmux accounts verify ACCOUNT_ID. Keep the same --home; do not copy credentials or switch accounts automatically.",
    "native_error": "Start with the official error reason, exit code, or termination signal in message; check the CLI version and logs. The task may have had side effects; it is not replayed automatically.",
    "invalid_output": "The official CLI did not emit the expected JSON; check the version and install path with doctor --agent AGENT. Plain text or empty results are never passed off as success.",
    "incomplete_output": "No official success terminal state was received; check official logs and the actual workspace state. A partial reply does not mean completion and is not replayed automatically.",
    "spawn_failed": "Check the official CLI path, executable permission, and --cwd; run doctor --agent AGENT. A failed start does not mean quota exhaustion.",
    "output_limit": "Official output exceeded the safety limit; narrow the task or output scope and check existing side effects first. Nothing is replayed automatically.",
    "unsupported_protocol_version": "Read seatmux schema or GET /v1/capabilities to negotiate the protocol version; v1 is currently supported, and tasks are never silently downgraded or replayed.",
    "slow_consumer": "Consume session events promptly; when the queue fills, the session stops and cleans up. Check side effects before deciding the next step.",
    "command_queue_full": "This tool result was not delivered; wait for submitted results to be consumed and do not resubmit results already delivered.",
    "session_closed": "The session has ended; check the terminal state and workspace first. A closed session cannot be continued or replayed automatically.",
}


def error_hint(code):
    return _HINTS.get(code)


def _arguments(command):
    arguments = []
    for action in command._actions:
        if isinstance(action, (argparse._HelpAction, argparse._VersionAction, argparse._SubParsersAction)):
            continue
        item = {
            "name": action.dest,
            "flags": action.option_strings,
            "required": action.required,
            "type": "boolean" if isinstance(action, argparse._StoreTrueAction)
            else "array" if isinstance(action, argparse._AppendAction)
            else {Path: "path", int: "integer", float: "number"}.get(action.type, "string"),
        }
        if action.dest == "cwd":
            item["default"] = "<caller-cwd>"
        elif action.dest == "home":
            item["default"] = "SEATMUX_HOME or XDG_DATA_HOME/seatmux or ~/.local/share/seatmux"
        elif action.default != argparse.SUPPRESS:
            item["default"] = action.default
        if action.help and action.help != argparse.SUPPRESS:
            item["description"] = action.help
        arguments.append(item)
    return arguments


def _commands(root):
    wanted = {
        "schema", "gateway", "run", "agents list", "doctor", "accounts list",
        "quota show", "quota refresh", "model-session",
    }
    commands = {}

    def visit(command, path=""):
        if path in wanted:
            item = {"arguments": _arguments(command)}
            if command.description:
                item["description"] = command.description
            groups = [
                {"required": group.required, "arguments": [a.dest for a in group._group_actions]}
                for group in command._mutually_exclusive_groups
            ]
            if groups:
                item["mutually_exclusive"] = groups
            commands[path] = item
        for action in command._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    visit(child, f"{path} {name}".strip())

    visit(root)
    return commands


def build_schema(root):
    return {
        "schema_version": 1,
        "version": __version__,
        "scope": "Static invocation contract; does not probe installation, accounts, quota, or model availability.",
        "integration": capabilities(),
        "workflow": ["schema", "gateway", "POST /v1/tasks or /v1/chat/completions"],
        "gateway": {
            "base_url": "http://127.0.0.1:8765/v1",
            "tasks": {"path": "/v1/tasks", "required": ["prompt", "cwd"],
                      "optional": ["agent", "model", "timeout", "allowed_tools"],
                      "result": "One request waits for the RunResult terminal state; accounts, quota, and leases are handled internally with no polling",
                      "agents": list(AGENTS),
                      "permissions": "agy optional allowed_tools: exact names or ['*'] (all native tools for this task); only native allow_once is selected, permanent permissions are unchanged, and the default without authorization is still denial. Any native denial or isolation limit stays in effect.",
                      "example": {"prompt": "Analyze the project structure without modifying files", "cwd": "/path/to/project"}},
            "chat": {"path": "/v1/chat/completions", "required": ["model", "messages"],
                     "model": "agy/official model ID", "backend": "antigravity",
                     "optional": ["tools", "tool_choice(auto/none)", "stream", "stream_options", "n=1", "timeout"],
                     "result": "Chat Completions JSON/SSE; the caller executes tools and sends the complete history with each request",
                     "unsupported": ["max_tokens", "max_completion_tokens", "multimodal", "strict",
                                     "response_format", "sampling controls", "forced tools", "native CC/Codex"],
                     "affinity": "No stickiness: each request gets a new session that is then reaped; historical tools are never executed or replayed",
                     "example": {"model": "agy/MODEL_ID", "messages": [{"role": "user", "content": "Hello"}]}},
            "http": {"200": "Real success; tool_calls only means the model yielded control",
                     "400": "Input or capability unsupported", "429": "Account busy or queue full", "503": "Account/authentication/dependency unavailable",
                     "504": "Overall timeout", "502": "Execution failed", "sse": "No [DONE] is appended after an in-stream error"},
            "management": "Users must complete official OAuth for accounts beforehand; normal calls do not check, refresh, or select accounts first. The default overall limit is 300 seconds, including queueing.",
        },
        "global_arguments": _arguments(root),
        "agents": [
            {
                "name": spec.name,
                "aliases": [alias for alias, name in ALIASES.items() if name == spec.name],
                "backend": spec.backend,
                "quota_supported": spec.quota_supported,
                "account_selection": "auto refreshes stale official quota and selects an account atomically; requires an explicit model, or an account can be specified"
                if spec.quota_supported else "The gateway selects internally by authentication and free concurrency without inventing balances; the legacy run CLI needs an explicit account",
            }
            for spec in AGENTS.values()
        ],
        "commands": _commands(root),
        "run": {
            "input": "--prompt / --prompt-file (UTF-8) / stdin; choose one. Without an explicit option, non-terminal stdin is read",
            "model_routing": "agy: gemini* → gemini quota group, claude*/gpt* → 3p quota group; other prefixes are never guessed",
            "output": "stdout carries exactly one JSON document; --json is a compatibility switch and JSON is returned without it",
            "fields": [field.name for field in fields(RunResult)],
            "success": "Process exit 0 and status=success; do not judge success by a non-empty response alone",
            "native_success": "Native task native_exit_code=0; unknown fields stay null",
            "acp_success": "stop_reason=end_turn, auth_method=oauth-personal, no error or permission denial; process_cleanup=exited/native_exit_code=0 or controlled terminated/-15",
            "error": {"code": "stable error code", "message": "safe diagnostic", "hint": "optional remediation hint"},
            "exit_codes": {"0": "success", "1": "task or local runtime failure", "2": "input error",
                           "69": "official CLI/dependency missing", "130": "cancelled by user"},
        },
        "model-session": "Advanced agy gateway only: stdin/stdout NDJSON, start → ready/text/tool/usage/done/error; the caller sends tool_result/cancel and owns tool permissions. It is not a prerequisite for an ordinary run.",
        "safety": "Official OAuth and independent profiles only; unknown/stale/busy does not mean quota exhaustion; failures after start never switch accounts, switch models, or replay automatically; prompts/responses are not stored in the database.",
        "guide": "docs/AGENT.md",
    }
