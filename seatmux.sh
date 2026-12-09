#!/usr/bin/env bash
# 从任意工作目录启动；依赖只在首次运行、显式install或service update时同步。
set -euo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VENV_SEATMUX="$ROOT/.venv/bin/seatmux"

if [[ "${1-}" == "--help" || "${1-}" == "-h" ]]; then
  if [[ -x "$VENV_SEATMUX" ]]; then
    exec "$VENV_SEATMUX" "$@"
  fi
  PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}" exec "${PYTHON:-python3}" -m seatmux "$@"
fi

sync_project() {
  if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' '首次安装需要 uv 和 Python 3.11+。请先按 https://docs.astral.sh/uv/getting-started/installation/ 安装 uv。' >&2
    exit 69
  fi
  uv sync --project "$ROOT" --frozen --extra web --no-dev --inexact --no-python-downloads >&2
}

case "${1-}" in
  install)
    shift
    sync_project
    ;;
  update)
    shift
    # update 子命令统一负责快进拉取和依赖同步；只在尚未安装时引导环境。
    if [[ ! -x "$VENV_SEATMUX" ]]; then
      sync_project
    fi
    set -- update "$@"
    ;;
esac

if [[ ! -x "$VENV_SEATMUX" ]]; then
  sync_project
fi

if [[ "$#" -eq 0 ]]; then
  set -- start
fi
exec "$VENV_SEATMUX" "$@"
