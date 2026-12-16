#!/usr/bin/env bash
# Start from any working directory; dependencies sync only on first run, explicit install, or service update.
# Run `-m seatmux` with the virtual-environment Python so a stale .venv/bin/seatmux shebang after moving the checkout is not fatal.
set -euo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VENV_PY="$ROOT/.venv/bin/python"
# Confirm seatmux resolves to this checkout's src (editable install), not a pre-move path; -P keeps the current directory off sys.path.
PROBE='import importlib.util as u, os, sys
s = u.find_spec("seatmux")
src = os.path.realpath(sys.argv[1]) + os.sep
if not s or not s.origin or not os.path.realpath(s.origin).startswith(src):
    sys.exit(3)
try:
    from _seatmux_history_kernel import validate_object
except ImportError:
    sys.exit(4)'
VENV_ERROR=""

check_venv() {
  if [[ ! -x "$VENV_PY" ]]; then
    VENV_ERROR="no executable $VENV_PY (first run, or its interpreter was deleted/moved)"
    return 1
  fi
  local out status=0
  out="$("$VENV_PY" -P -c "$PROBE" "$ROOT/src" 2>&1)" || status=$?
  if (( status == 0 )); then
    return 0
  elif (( status == 3 )); then
    VENV_ERROR="seatmux is not installed in the virtual environment or still points to another checkout (for example a pre-move path)"
  elif (( status == 4 )); then
    VENV_ERROR="required Rust extension missing or incompatible; install stable Rust and Cargo to rebuild SeatMux"
  else
    VENV_ERROR="virtual-environment Python cannot run (exit code $status): $out"
  fi
  return 1
}

sync_project() {
  if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' 'Installing or repairing the virtual environment requires uv and Python 3.11+. Install uv from https://docs.astral.sh/uv/getting-started/installation/ and rerun this script.' >&2
    exit 69
  fi
  local status=0
  uv sync --project "$ROOT" --reinstall-package seatmux --frozen --extra web --no-dev --inexact --no-python-downloads >&2 || status=$?
  if (( status == 0 )); then
    return 0
  fi
  if ! uv python find --project "$ROOT" --no-python-downloads >/dev/null 2>&1; then
    printf 'Dependency sync failed (uv exit code %s): no usable Python 3.11+ was found, and this script does not download Python.\nInstall Python 3.11+ with your system package manager (or run uv python install 3.12), confirm uv python find ">=3.11" finds it, then run %q install.\n' \
      "$status" "$ROOT/seatmux.sh" >&2
  else
    printf 'Dependency sync failed (uv exit code %s): check the uv output above for network/proxy, disk space, or permission problems, then rerun %q install.\nIf %q came from another machine or is damaged, delete that directory manually and install again (the script never deletes it).\n' \
      "$status" "$ROOT/seatmux.sh" "$ROOT/.venv" >&2
  fi
  exit "$status"
}

require_ready() {
  if check_venv; then
    return 0
  fi
  printf 'uv sync finished, but the SeatMux virtual environment is still unusable: %s\nDelete %q manually, then run %q install to rebuild it (the script never deletes it).\n' \
    "$VENV_ERROR" "$ROOT/.venv" "$ROOT/seatmux.sh" >&2
  exit 70
}

ensure_ready() {
  if check_venv; then
    return 0
  fi
  if [[ -e "$ROOT/.venv" || -L "$ROOT/.venv" ]]; then
    printf 'Virtual environment unusable: %s; repairing with uv sync (no business task is replayed).\n' "$VENV_ERROR" >&2
  fi
  sync_project
  require_ready
}

if [[ "${1-}" == "--help" || "${1-}" == "-h" ]]; then
  if check_venv; then
    exec "$VENV_PY" -P -m seatmux "$@"
  fi
  HELP_PY="${PYTHON:-python3}"
  if ! command -v "$HELP_PY" >/dev/null 2>&1; then
    printf 'Offline help requires Python 3.11+, but %q was not found. Install Python 3.11+, set PYTHON=/path/to/python3, or run %q install first.\n' \
      "$HELP_PY" "$ROOT/seatmux.sh" >&2
    exit 127
  fi
  PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}" exec "$HELP_PY" -P -m seatmux "$@"
fi

case "${1-}" in
  install)
    shift
    sync_project
    require_ready
    ;;
  update)
    shift
    # The update subcommand owns fast-forward pull and dependency sync; bootstrap only when not installed or the environment is broken.
    ensure_ready
    set -- update "$@"
    ;;
  *)
    ensure_ready
    ;;
esac

if [[ "$#" -eq 0 ]]; then
  set -- start
fi
exec "$VENV_PY" -P -m seatmux "$@"
