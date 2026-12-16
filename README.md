<div align="center">

# ![SeatMux](docs/images/wordmark.svg)

**One local desk for your agent accounts and tasks.**

Manage official CLI accounts, inspect supported quota readings, and run headless work through a shared Web and JSON interface.

[![Checks](https://github.com/zhouguuyuan/SeatMux/actions/workflows/check.yml/badge.svg)](https://github.com/zhouguuyuan/SeatMux/actions/workflows/check.yml)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

[Quick start](#quick-start) · [Supported clients](#supported-clients) · [Agent integration](docs/AGENT.md) · [Contributing](CONTRIBUTING.md) · [Usage guide](docs/usage.md)

</div>

SeatMux gives Linux developers a local workspace for connecting independent official CLI profiles, checking account state, and running or cancelling tasks. The Web console and JSON CLI share the same account registry, quota observations, and execution layer.

## Why SeatMux?

- **An account desk you can see.** Connect through the official browser login, label profiles, and inspect account and task state together.
- **Useful quota information, with its source intact.** Supported readings distinguish fresh data, stale observations, unknown values, and genuine exhaustion.
- **From a prompt to a visible result.** Read replies in the workbench, cancel work, or use the same execution layer from a script.
- **Separate account state.** Official clients store authentication in independent profiles; account leases coordinate concurrent access.
- **A machine-readable handoff.** JSON results retain responses, reported usage, structured errors, and native exit information.

## See the workbench

Each numbered pad opens a recent run, newest first. Choose a status in **Session runs** to filter the records. Select it again to see every retained run. Account checks and quota refreshes are excluded.

![SeatMux workbench with an inline task response](docs/images/ux-workbench-dark.png)

*Screenshots use synthetic demonstration data. They show the interface, not real account quotas or vendor acceptance results.*

<details>
<summary>Light theme, connection flow, and mobile layout</summary>

![Light workbench](docs/images/ux-workbench-light.png)
![Account connection](docs/images/ux-connected.png)
![Mobile workbench](docs/images/ux-mobile.png)

</details>

<details>
<summary>Terminal lettering</summary>

Run `seatmux --help` in a wide UTF-8 terminal to see the wordmark. Redirected help stays plain.

```text
█████ █████ █████ █████   ▐█▌  █   █ █   █ █   █
█     █     █   █   █     █▌   ██ ██ █   █  █ █
█████ ████  █████   █    ▐█    █ █ █ █   █   █
    █ █     █   █   █    █▌    █   █ █   █  █ █
█████ █████ █   █   █   ▐█     █   █ █████ █   █
```

</details>

## Quick start

**Rust is required for historical tool argument validation.** A compatible wheel includes the [native extension](native/README.md). To build from source, put stable [Rust and Cargo](https://rustup.rs/) and a C linker on `PATH` before installing. There is no separate kernel install or Python fallback.

Requires **Linux, Git, Python 3.11+, and [uv](https://docs.astral.sh/uv/getting-started/installation/)**. Install your chosen official CLI separately. Antigravity profile isolation also requires working **bubblewrap (`bwrap`) and user namespaces**.

```bash
git clone https://github.com/zhouguuyuan/SeatMux.git
cd SeatMux
./seatmux.sh ui --port 0 --no-open
```

The launcher synchronizes locked dependencies on first run, then starts a foreground console. Open the **actual loopback URL printed in the terminal**.

1. Choose **Connect account**, select an agent, and complete the official browser authorization on the same machine.
2. Wait for the account verification result. Quota observations update separately where supported.
3. Select an account and an available model in the workbench, review the workspace, and send a task. Replies appear on the same page.

Login and MFA remain with the official client. Real tasks can read or modify their selected workspace and consume model allowance; review the task and native permissions before sending. Press `Ctrl+C` to stop the foreground service and cancel work it owns.

For a persistent user service, use `./seatmux.sh start` on a host with user-level systemd. Installation modes, state locations, updates, and rollback are in the [deployment guide](docs/deployment.md).

## Supported clients

SeatMux is a **0.1 preview for Linux**. Compatibility is scoped to these adapters, not every account, model, or client version.

| Client | Execution | Profile isolation | Quota visibility |
| --- | --- | --- | --- |
| Antigravity (`agy`) | Official ACP with personal OAuth | Linux bubblewrap | Supported official readings, with `gemini` / `3p` groups |
| Claude Code (`cc` / `claude`) | Native print JSON | `CLAUDE_CONFIG_DIR` | Remaining allowance is currently unavailable |
| Codex | Native exec JSONL | `CODEX_HOME` | Remaining allowance is currently unavailable |

The [support reference](docs/usage.md#supported-clients) records version-specific validation. Installation, login, quota retrieval, and a successful real task are separate checks.

## Use it from an agent or script

After creating and logging into an authorized profile, run a task with its real account and model IDs:

```bash
./seatmux.sh accounts list --json
./seatmux.sh schema
./seatmux.sh run --agent codex --account YOUR_ACCOUNT --model YOUR_MODEL \
  --prompt "Describe the project structure without changing files." \
  --cwd /path/to/project --timeout 120 --json
```

Replace the placeholders before executing. The JSON result includes `response`, `usage`, structured `error`, and `native_exit_code`. Authentication or a completed model turn is not, by itself, proof of the requested outcome.

For service consumers, `seatmux gateway` exposes task and model-message interfaces through the same local service. The [agent integration guide](docs/AGENT.md) owns endpoint contracts, tool approvals, and failure handling.

## Privacy, permissions, and limits

- **Keep the service local.** It binds to loopback and validates browser requests, but same-host processes can reach the management API. Do not expose it to the public internet.
- **Official authentication stays official.** Clients handle browser callbacks, credential exchange, and refresh. The Web UI does not accept tokens or authorization codes.
- **Quota transport is explicit.** Antigravity's default fast path reads only the selected profile's access token in memory for an official quota query. A CLI-only mode is available; neither mode copies credentials. The upstream quota interface may change.
- **Task permissions still apply.** Profile isolation protects authentication boundaries; it does not make arbitrary workspace operations harmless. Native tool approvals remain authoritative. Managed Antigravity tasks also support [explicit workspace includes and exclusions](docs/workspace-isolation.md).
- **Avoid duplicate effects.** Started tasks are not silently replayed through another account. Cancellation stops work; it does not undo completed changes. Full response bodies are retained only in the current service's bounded memory, not persistent history.

Use must comply with vendor terms, including [Antigravity's restrictions on third-party wrappers and automated account rotation](https://antigravity.google/docs/faq/). Profile isolation does not change those terms. SeatMux is independently maintained and has no official vendor affiliation.

Detailed login policies, quota semantics, concurrency, and the original verification notes are in the [operations guide](docs/usage.md). Development setup and targeted tests are in [Contributing](CONTRIBUTING.md).

## Contribute

A clearer connection guide, a reproducible quota-state fixture, or a small accessibility improvement can help new users. See the [community guide](docs/community.md) for scoped starting points. [Report issues](https://github.com/zhouguuyuan/SeatMux/issues/new/choose) with sanitized versions and steps; never upload profiles, account databases, credentials, or private task content.

## License

[MIT](LICENSE). Interface organization drew on the CPA management console; the official-CLI execution architecture is implemented independently.
