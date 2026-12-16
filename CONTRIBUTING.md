# Contributing

SeatMux brings local official CLI accounts, quota observations, and task execution into one workbench. Contributions should improve the complete user journey while preserving official authentication, account isolation, and safety checks.

## Start developing

Install stable Rust, Cargo and a C linker before syncing the source checkout.

```bash
uv sync --frozen --extra web
.venv/bin/ruff check src tests
node --check src/seatmux/static/app.js
bash -n seatmux.sh
```

Use a separate state directory and an ephemeral port, never your everyday account directory:

```bash
.venv/bin/python -m seatmux --home /tmp/seatmux-development ui --port 0 --no-open
```

This starts an empty local console without registering accounts, authenticating, or generating tasks. The interface uses native HTML/CSS/JavaScript, with no Node build step or CDN dependency. It listens only on loopback; do not expose it through a public reverse proxy.

## Test changes

Run relevant tests in batches of no more than three files. The [usage guide](docs/usage.md#development-and-testing) provides batch commands; CI uses the same entry points.

```bash
# Keep temporary state outside official credential and other protected directories.
export TMPDIR=/tmp
# Quota and scheduling
.venv/bin/pytest -q tests/test_operations.py tests/test_jobs.py tests/test_web.py

# User interface; requires an existing Chromium installation
SEATMUX_BROWSER=/path/to/chromium .venv/bin/pytest -q tests/test_browser.py tests/test_browser_concurrency.py
```

Browser tests create temporary services, state, workspaces, and synthetic CLIs, then close their own services and browsers. Set `SEATMUX_SCREENSHOTS` to retain screenshots in a chosen directory; otherwise they use pytest temporary storage. These tests establish local integration behavior, not real provider authentication, quota, or model availability.

For interface changes, check light and dark themes, phone widths around 390 px, long names and output, keyboard focus, empty states, and failures. Do not convey status through color alone. Unknown quota must not appear as full or zero. Avoid polling large bodies or rebuilding forms while users edit them.

Use English for owned documentation, skills, prompts, interface text, diagnostics, comments, and ordinary fixtures. Keep deliberate Unicode payload coverage, stable identifiers, and original third-party legal notices intact.

## Essential boundaries

- Web and CLI share `operations.py`. SQLite short-transaction leases through `Store.reserve()/release()` are the sole source of account concurrency state.
- Web `Jobs` owns only this process's execution slots, FIFO queues, and session results. Quota queries have a separate budget and coalesce in-flight checks. A process-local budget is not a machine-wide limit.
- Subprocesses must use the existing runtime's timeouts, output limits, and process-group cleanup. New cancellation paths need tests that would fail with an incorrect implementation.
- Never persist prompts or responses in the database or browser storage. Do not accept passwords, tokens, verification codes, or OAuth codes.
- Do not silently install official CLIs, sign in, switch providers, enable paid fallback, or replay tasks that may have side effects.
- Preserve licenses and copyright when reusing third-party source. Design references do not imply dependencies that were never added.

## Issues and pull requests

Include reproduction steps, expected and actual behavior, operating system and CLI versions, and the checks actually run. Identify unrun or skipped tests. Use synthetic screenshots and remove private paths and account details.

**Never upload profiles, state databases, credentials, raw authentication logs, or screenshots containing private task bodies.** For credential exposure or security-boundary issues, avoid posting exploitable details publicly. Use a private channel supplied by the maintainer; if none is available, submit only a contact request without sensitive details.

## Implementation references

Concurrency lifecycle follows [FastAPI lifespan](https://fastapi.tiangolo.com/advanced/events/). Task-observability research included [fastapi-jobs](https://github.com/stackadnan/fastapi-jobs) and [fastapi-bgtasks-dashboard](https://github.com/Harshil-Jani/fastapi-bgtasks-dashboard), without adopting their workers, storage, or automatic replay. Interface hierarchy draws on [Tabler layout and accessibility guidance](https://docs.tabler.io/ui/layout/page-layouts), without adding its framework, plugins, or remote resources.
