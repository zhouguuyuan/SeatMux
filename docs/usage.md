# SeatMux usage guide

[Project overview](../README.md) · [Contributing](../CONTRIBUTING.md)

This guide covers operations, compatibility, and recorded verification scope. Start with the project overview for first use. Run commands from the source root or an environment with the CLI installed.

## Official sign-in verification

Sign-in and verification delegate to the three supported local official CLIs, without reading or moving authentication files:

```bash
./seatmux.sh doctor --json                     # Check installations and versions only
./seatmux.sh accounts verify <account-id> --json # Check one explicit account without generation
./seatmux.sh accounts list --json               # Read shared verification summaries
```

Choose **Check official CLIs** on the System page or **Verify sign-in** on an account card. Results update the cards automatically. Browser authorization also triggers verification; Connected appears only after verification succeeds. Opening the authorization page alone is not successful sign-in.

- **CC:** accepts only official `claude.ai` subscription OAuth in an independent `CLAUDE_CONFIG_DIR`, a first-party provider, and a matching profile. API keys, helpers, Console or third-party providers, and injected environment tokens are refused.
- **Codex:** accepts only official ChatGPT sign-in in an independent `CODEX_HOME`. Execution ignores user provider configuration and pins the official provider. Raw status output that might contain masked keys is not forwarded.
- **agy:** explicitly selects `oauth-personal` through official ACP and authenticates in the same process before submitting a task. It does not select API, ADC, enterprise Cloud billing, or extra credits. `/usage` observes quota, not OAuth type. When newer responses explicitly declare a weekly-only plan through `window`, routing uses that declaration without inventing a five-hour window. Incomplete legacy window declarations remain incomplete and ineligible for automatic routing.
- Every execution rechecks actual OAuth before delivering the business prompt. Unknown or non-OAuth authentication and configuration conflicts block execution without silent account switching or API fallback. `--allow-env` cannot allow authentication variables.
- Verification summaries store only status, policy, check time, method, exit code, and safe errors. They expire after five minutes and are display evidence, not execution authorization. Success under an old policy requires rechecking; old API results cannot appear as usable OAuth.
- Local sign-in status does not prove remote credential validity, identity ownership, or real generation success. Latest task success comes from timestamped run summaries, not a permanent authentication guarantee. CC/Codex remaining quota is never fabricated.
- Registrations and history for retired adapters remain readable and credentials remain intact, but those entry points cannot be added, signed in, or executed. `cc` aliases `claude`; it does not create a second account type.

## Concurrency, quota, and task lifecycle

- **Separate execution budgets:** defaults are eight generation slots with 32 queued tasks, and three check slots with 64 queued checks. Full generation capacity does not block verification or quota queries. Each class is FIFO; a full queue returns `queue_full`. System settings persist budget changes without a hard-coded three/eight-slot ceiling. Size them for host memory and official rate limits, not unlimited process creation. Lowering a budget does not kill in-flight work.
- **Shared quota observations:** Gemini/3P queries for one account share an official observation through fast HTTP or CLI `/usage`, updating both caches. Concurrent verification also coalesces. Manual, periodic, and routing checks share the check budget; cancelling one consumer does not interrupt other waiting consumers. A missing group is `quota_group_unavailable`, not zero. Failed checks preserve previous windows with an error rather than fabricating fresh evidence. A successfully observed zero is genuine exhaustion.
- **Account concurrency and maintenance exclusion:** new agy accounts default to `max_parallel=0` (unlimited); positive integers impose an explicit limit. Change it in account details or with `seatmux --home <state> accounts set-parallel NAME unlimited`. Existing accounts are not silently changed. agy verification, CLI quota checks, and generation use concurrent private session views; direct HTTP quota reads only the selected profile. Checks do not consume generation slots, while actual `auth` sign-in remains exclusive. Claude/Codex profiles remain single-process. CLI credentials are mounted in place, direct queries do not copy credentials, and account generations prevent old checks from overwriting reauthentication results. Busy or unqueried does not mean exhausted.
- **Server-side periodic checks:** every 30 seconds by default, the server scans due summaries (verification TTL five minutes; quota TTL two minutes), even with the page closed. Failures back off. Missing sign-in or profiles do not trigger repeated quota probes or OAuth popups. Only explicit sign-in opens authorization. Batch actions verify or refresh selected accounts; the accounts page can verify all.
- **Fast read-only quota:** `quota_transport=auto` queries the fixed official `daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary` endpoint for valid consumer OAuth, using a protocol checked against the CLI. It skips full CLI startup, retains configured proxies, refuses redirects and retry after denial, and reports `official-quota-http` as its source. It reads only the selected account's canonical credential file, never host credentials, copies, refresh tokens, request headers in logs, or raw response logs. Expired or incompatible credentials return to official CLI compatibility checks and maintenance; missing credentials do not open sign-in automatically. HTTP 401/403/429, safety refusals, and unknown responses remain errors, without trying another identity or host. Another service's default 100% is not evidence of quota.
- **Latency and rollback:** cached list responses are not new-query measurements. Manual refresh waits for a new official observation; network variability can exceed one second, so fixed latency is not promised. Use the CLI settings command below to select official-CLI-only quota and disable all SeatMux token reads. Quota subprocesses retain `AGY_CLI_DISABLE_AUTO_UPDATE=true` to reduce overhead; this does not modify global configuration, normal generation, or explicit updates. The upstream endpoint is not a stable public API. Its consumer protocol was compared with `agy 1.5.20`; changes and unknown structures must remain failed or unknown, without a long-term compatibility guarantee. References: [CPA grouped-summary discussion](https://github.com/router-for-me/CLIProxyAPI/issues/3876) and [CPA automatic refresh](https://github.com/router-for-me/CLIProxyAPI/blob/main/sdk/cliproxy/auth/auto_refresh_loop.go). SeatMux does not adopt CPA credential import or generation proxying.

```bash
# Use the service's state directory. CLI changes load on its next scan;
# saving through the System page applies settings immediately.
seatmux --home <state> settings --task-parallelism 12 --check-parallelism 4 --health-interval 30
seatmux --home <state> settings --json
# Disable credential reads: query quota through the official CLI only.
seatmux --home <state> settings --quota-transport cli
# Restore fast read-only quota queries.
seatmux --home <state> settings --quota-transport auto
# Default budgets: task_parallelism=8, check_parallelism=3,
# task_queue_limit=32, check_queue_limit=64.
```

- **Queueing is not retry:** the queue waits only for this service's slots, not account availability across all processes. At dispatch, a busy account or absent eligible quota fails explicitly. Tasks with possible side effects are not silently switched or replayed.
- **Tool permissions:** when agy ACP requests a Web workbench tool permission, its task card shows the full request with **Allow once / Deny**. A decision continues the same session, not a replay. Permission waiting counts toward the timeout and can be stopped. Noninteractive CLI execution denies by default. `seatmux run --agent agy … --allow-tool web_search` explicitly permits the exact tool name for that task; use the error's `tool` field, repeat the option for more names, and do not use wildcards. HTTP `/v1/tasks` accepts corresponding `allowed_tools: ["web_search"]` for the current agy task. Unknown tools and permanent permissions are not granted automatically. Model-message interfaces allow only the caller-declared MCP relay and still deny native file/terminal permissions.
- **Cancellation and shutdown:** queued and running tasks can be cancelled. Closing the page does not stop work; stopping the service cancels its tasks and cleans up owned processes. Cancelled started attempts retain summaries. Queued cancellation before execution does not fabricate a run record.
- **Results and privacy:** full results retain the latest 20 completed items only in current service memory; running and queued items are not evicted. Persistent history excludes prompts/responses. Restarts neither restore nor replay tasks. Edit again uses current page memory to refill the form and still requires an explicit send.
- **Reconnection:** the page reloads missing accounts, adapters, and workspace information, and fetches an unread selected reply without overwriting edits. If Send status unconfirmed appears, inspect session records or refresh status first: the request may have been accepted and another send could duplicate execution. After restart or eviction, unread bodies cannot be recovered from history.

Web/check budgets apply **per service or CLI process**, not machine-wide or as a global concurrency cap for `gw.sh sub`. Shared SQLite leases enforce account limits and maintenance exclusion. Unlimited account concurrency does not authorize unbounded process creation; callers still size batches for current CPU/RAM/swap and official quota. Tasks from other local clients synchronize at a low frequency, faster during activity. Hidden pages pause polling without stopping background work.

## Local service commands

With no subcommand, `seatmux` (or source `./seatmux.sh`) runs `start`. Service mode uses a systemd user unit. Without a systemd user manager, use foreground `ui`.

```bash
seatmux start                         # Default port 8765; attempts to open a browser
seatmux start --port 8766 --no-open
seatmux stop
seatmux restart --no-open
seatmux status
seatmux status --json                 # One-line JSON for scripts
seatmux logs                          # Latest 100 journal entries
seatmux logs -f                       # Follow until Ctrl-C
seatmux open                          # Open the running service's ordinary URL

seatmux autostart enable
seatmux autostart disable
seatmux autostart status
seatmux autostart enable --linger     # Request loginctl enable-linger only with explicit approval
```

`start` and `restart` require ports `1–65535`; only foreground `seatmux ui --port 0 --no-open` requests a system-selected free port. Logs use the system journal; following streams output without accumulating it in memory.

Autostart status reports unit enablement, not verified boot behavior. `--linger` lets user services start without a login session and requires explicit user authorization. Other local programs can reach the management interface: loopback is not a security boundary between local processes. Never expose it publicly through a reverse proxy or firewall rule.

## Updates, recovery, and data directories

Updates follow the current installation method and never restart automatically:

```bash
# Source: refuse local modifications, then fast-forward and sync locked dependencies.
./seatmux.sh update

# uv tool: upgrade the installed package.
seatmux update
uv tool upgrade seatmux

# Restart explicitly after updating.
seatmux restart --no-open
```

Source updates run `git pull --ff-only` and `uv sync`, refusing dirty worktrees without overwriting local changes. `uv tool upgrade seatmux` applies only to uv tool installations, not source checkouts. For a transient startup failure, inspect `seatmux status --json` and `seatmux logs` before restarting. The unit's failure-restart policy does not replace log inspection.

If a target unit exists but was not generated by SeatMux, `start` refuses to overwrite it. Explicit `--adopt --home PATH --port PORT` is required; the original is saved alongside it as `.seatmux-backup*`. To restore it, stop the service, restore the matching original unit backup, then run `systemctl --user daemon-reload` and `systemctl --user start seatmux-local.service`. Keep the backup until recovery is confirmed.

Source and account state are separate; upgrading code does not replace existing sign-in state.

| Item | Default location and behavior |
| --- | --- |
| State root | `$XDG_DATA_HOME/seatmux`, default `~/.local/share/seatmux`; override with `SEATMUX_HOME` or `--home PATH` |
| Authentication | Managed-account authentication files under `profiles/`; protect them and never package, share, or commit them |
| Run records | SQLite metadata; the latest 20 completed full outputs exist only in current UI-service memory |
| Shutdown | Closing a tab leaves tasks running; stopping the UI service cancels its tasks and cleans up their processes |

## Supported clients

The public product surface has three clients. Installing other CLIs in `PATH` does not expand support automatically.

| Agent | Execution | Profile isolation | Official quota queries |
| --- | --- | --- | --- |
| **Antigravity (`agy`)** | Official ACP + personal OAuth | Linux `bwrap` (`managed`) | Read-only direct query / CLI `/usage`, separate `gemini` / `3p` groups |
| **Claude Code (`cc` / `claude`)** | Native print JSON | `CLAUDE_CONFIG_DIR` (`managed`) | Not available; gateway selection uses authentication and free slots, never invented quota |
| **Codex** | Native exec JSONL | `CODEX_HOME` (`managed`) | Not available; gateway selection uses authentication and free slots, never invented quota |

Support describes adapters and isolation boundaries, not verification of every real account, model, or CLI version. Authentication has two interaction paths:

- **Default browser flow:** SeatMux delegates to official Antigravity, Claude Code, or Codex and hands a validated official authorization URL to the browser. The official client owns callbacks and credential exchange. SeatMux does not fabricate OAuth or return passwords, verification codes, tokens, or OAuth codes through Web APIs.
- **Fallback official terminal:** available in advanced connection options when the browser path is unavailable. Required confirmation and authentication input stay in the official CLI; credentials are not moved into SeatMux.

Web sign-in sessions exist only in current UI-service memory. The management interface uses an ordinary loopback URL across tabs and can reopen the same fixed port after restart. If a login response is lost, `GET /api/accounts/{name}/login` recovers that account's active session. Clicking browser authentication after reload reuses it instead of launching a duplicate process. Completed sessions and sessions from a previous service process are not restored as active. Fallback terminals deduplicate by account while their launcher is running; account leases at the official CLI boundary still own authentication exclusion.

Antigravity 1.5.x checks `DISPLAY` before calling `xdg-open` ([upstream #1580](https://github.com/google-antigravity/antigravity-cli/issues/1580)). SeatMux sets a dedicated `DISPLAY` marker only in login processes mounting the private browser handoff helper. This hands the official URL to the local browser without display sockets, host-desktop or keyring access. Ordinary tasks do not receive the marker. Reusing the helper preserves the official loopback callback without adopting a [terminal authorization-code relay](https://github.com/pingdotgg/t3code/pull/38386). If `No browser is available here` recurs, restart a SeatMux service still running old code and reconnect. URL handoff and cancellation cleanup were checked with `agy 1.5.27`; successful account authorization still requires completion of the official page and a passing sign-in check.

Inspect local installations:

```bash
./seatmux.sh agents list --json
./seatmux.sh doctor --agent agy --json
```

### Official sign-in entry points

Choose **Connect account** to create and authenticate an account, or use browser authentication on an existing card. CLI users can run `./seatmux.sh accounts login <account-id>`.

| Agent | Delegated official command | Authentication |
| --- | --- | --- |
| Claude Code | `claude auth login --claudeai` | Subscription OAuth in an independent profile, not Console API billing |
| Codex | `codex login` | Official ChatGPT OAuth in an independent profile |
| Antigravity | `agy acp` → `initialize` → `authenticate(oauth-personal)` | Official browser OAuth persists into the isolated account directory without a business prompt; `acp --login` is a terminal fallback only |

Only independent `managed` OAuth profiles are supported. Legacy `current` registrations and history remain readable, but cannot sign in, query, or execute. Host credentials are not modified and tokens are not copied. Create a new OAuth account and authorize on the official page:

```bash
./seatmux.sh accounts add --agent cc --name cc-oauth
./seatmux.sh accounts login cc-oauth
./seatmux.sh accounts verify cc-oauth --json
# For Codex/agy, use --agent codex/agy and a separate account name.
```

`oauth_profile_required` means create an isolated account. `auth_mode_forbidden` means the authentication is not an allowed user OAuth mode. `oauth_config_conflict` means the profile contains API/provider/ADC or extra-credit settings: correct ordinary configuration and reverify. Missing sign-in must be resolved in the official interface, never by pasting tokens or codes into SeatMux.

> Recorded scope: Antigravity managed-profile sign-in persistence and cross-process `A → B → A` quota queries were checked with `agy 1.5.20`. This is not acceptance of other clients, versions, or every real-account task.

## Headless CLI execution

SeatMux can serve as a shared execution entry point for agents and automation:

```bash
./seatmux.sh accounts add --agent codex --name coding1 --label "Work account"
./seatmux.sh accounts login coding1

# One JSON result from an explicitly selected account.
./seatmux.sh run --agent codex --account coding1 --model MODEL_ID \
  --prompt "Analyze the project structure without modifying files" --cwd /path/to/project --timeout 120 --json
```

For Antigravity quota routing, `--account auto` refreshes stale observations and chooses an eligible account with sufficient remaining quota:

```bash
./seatmux.sh run --agent agy --account auto --model GEMINI_MODEL_ID \
  --prompt-file task.txt --cwd /path/to/project --json
# Optional diagnostics, not a prerequisite for every run:
./seatmux.sh quota show --agent agy --group gemini --json
```

- **Input:** `--prompt`, `--prompt-file`, and stdin are mutually exclusive.
- **Quota groups:** Antigravity `gemini*` models use `gemini`; `claude*` / `gpt*` use `3p`. Selection compares the smallest remaining ratio across officially declared windows. Legacy dual-window responses must be complete; a single weekly window qualifies only for an explicitly declared weekly-only plan.
- **Concurrency and failure protection:** new agy accounts default to unlimited; existing accounts retain persisted `max_parallel`. Private session views isolate conversations, recovery, and daemons. Selected authentication storage is mounted in place without reading or copying tokens; installation identity and static configuration remain intact. Sign-in maintenance is exclusive. Started tasks never switch accounts and replay.
- **Results:** stdout contains one JSON result with `response`, `usage`, structured `error`, and `native_exit_code`. Exit codes: `0` success, `1` task failure, `2` argument error, `69` missing official CLI, `130` user cancellation.

> agy generation uses official ACP in one process: `initialize → authenticate(oauth-personal) → new_session → prompt`, without print/API fallback. ACP represents `gemini-4-hydrogen-medium` as `model=gemini-4-hydrogen` and `thought_level=medium`. Both options must be declared and their setting acknowledged before the prompt is sent. Actual settings remain in `model_config`; another model or default high is not substituted. Results preserve `protocol/stop_reason/auth_method/process_cleanup/native_exit_code`. Success requires normal `end_turn`, no error or permission denial, and process cleanup. Natural exit records `exited/0`; necessary controlled SIGTERM records `terminated/-15`, never a fabricated zero. Other negative exits, crashes, timeouts, or missing completion evidence are not success. Do not place secrets in task bodies.

### Gateway-native model sessions

`seatmux --home <state> model-session` is an interactive NDJSON interface, not another persistent service:

- The first stdin `start` supplies `model/prompt/tools/timeout`; later messages are only `tool_result` with the original tool ID, or `cancel`.
- stdout emits `ready/text/tool/usage/done/error`; stderr is diagnostic only. Tool events wait for caller-owned execution and results. SeatMux does not run the caller's file or shell tools itself.
- Official ACP/MCP reuses quota refresh, atomic leases, personal OAuth, and process isolation. The bridge mounts only its private temporary directory, not the user's project. Only the registered MCP relay may connect; other native tool permissions remain denied. Business operations must pass through the caller's native permission system.
- Tool rounds keep the same account and session. EOF, cancellation, timeout, and terminal states clean up processes and release leases. Post-start failures do not switch accounts or replay. Terminal results preserve actual exit codes and cleanup facts.

Offline protocol and permission tests are in `tests/test_messages_bridge.py`. Use temporary state under `/tmp`, not host credential directories. External-scheduler consumption and end-to-end outcomes need separate integration verification; protocol doubles establish only this repository's interface behavior.

## Security

For explicit project visibility, managed Antigravity supports `--workspace-include` and `--workspace-exclude`; OAuth ACP follows the same mount limits. The `.claude` root defaults to a hidden, read-only synthetic view. Projects require explicit selection; sensitive configuration and session entry points remain protected. See the [workspace mount guide](workspace-isolation.md) for arguments, path restrictions, and examples.

### Process and credential isolation

- **Antigravity (`managed`):** changing `HOME` alone does not isolate the system keyring ([upstream #1610](https://github.com/google-antigravity/antigravity-cli/issues/1610)). Linux bubblewrap isolates HOME, XDG directories, temporary directories, and the D-Bus session bus, without host browser/keyring forwarding. Official sign-in, CLI quota, and execution use the same sandbox boundary. Fast quota queries run inside SeatMux and read only the selected canonical profile, retaining account/configuration/path checks without launching or bypassing the CLI sandbox. If user namespaces are forbidden, CLI startup fails without host-account fallback.
- **Claude/Codex (`managed`):** official `CLAUDE_CONFIG_DIR` and `CODEX_HOME` isolate configuration directories.
- **Permissions:** profiles require `0700`; isolated subprocesses use `umask 0077`.

### Local Web protections

- Bind only to `127.0.0.1`, using an ordinary URL without an administration token. Validate Host, Origin, and request headers; reject cross-site browser requests. No CORS, generic shell execution, or arbitrary file-read interface is provided.
- Other local programs that can reach the loopback port can call management APIs. This is not a local-process or credential security boundary. Never expose it publicly.
- Strict CSP and plain-text DOM rendering protect against task-output XSS.
- Strip other accounts' authentication environment and third-party endpoint overrides by default, retaining ordinary HTTP(S) egress proxies.
- Refuse SeatMux state, profiles, host credential directories, and filesystem roots as task workspaces.

> Isolation prevents cross-account authentication-state writes. Official CLIs still have the selected workspace's task permissions; review the task before execution.

## Development and testing

Python 3.11+, SQLite, FastAPI/Uvicorn, and native HTML/CSS/JavaScript. CLI-only use does not load Web dependencies; there is no Node build chain.

```bash
uv sync --frozen --extra web
.venv/bin/ruff check src tests
bash -n seatmux.sh
node --check src/seatmux/static/app.js
# Keep test state outside credential directories, even if an agent overrides TMPDIR.
export TMPDIR=/tmp
# Bounded batches rather than one full-suite invocation.
.venv/bin/pytest -q tests/test_operations.py tests/test_jobs.py tests/test_verification.py
.venv/bin/pytest -q tests/test_web.py
.venv/bin/pytest -q tests/test_login.py tests/test_browser_login.py
.venv/bin/pytest -q tests/test_service.py tests/test_launcher.py tests/test_cli.py
.venv/bin/pytest -q tests/test_history.py tests/test_store.py tests/test_dynamic_accounts.py
.venv/bin/pytest -q tests/test_lifecycle.py tests/test_native.py tests/test_selector.py
.venv/bin/pytest -q tests/test_agy_isolation.py tests/test_agy_integration.py tests/test_acp.py

# Optional: existing local Chromium with a temporary browser profile.
SEATMUX_BROWSER=/path/to/chromium .venv/bin/pytest -q tests/test_browser.py tests/test_browser_concurrency.py
# Optional: SEATMUX_SCREENSHOTS=/path/to/output retains multitask screenshots.
```

Tests use temporary state and local synthetic CLI processes, not real provider APIs or model quota. Browser flows check queued cancellation, intermediate quota progress, copy/edit actions, nonoverlapping slow requests, and mobile keyboard interaction. CI installs Chromium separately and runs these two browser files; local runs never download it implicitly. See [CONTRIBUTING.md](../CONTRIBUTING.md).

## Contributing and feedback

Submit issues or pull requests through [GitHub](https://github.com/zhouguuyuan/SeatMux/issues). Include OS, SeatMux and official CLI versions, and redacted errors. **Never upload profiles, account databases, or credentials.**

## License

[MIT](../LICENSE) © SeatMux contributors

Interface organization and visual style reference the CPA management console; the official-CLI architecture is independently implemented. SeatMux is not officially affiliated with the client vendors or CPA.
