#!/usr/bin/env bash
# 从任意工作目录启动；依赖只在首次运行、显式install或service update时同步。
# 用虚拟环境 Python 执行 `-m seatmux`，checkout 搬迁后 .venv/bin/seatmux 的旧 shebang 不再致命。
set -euo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VENV_PY="$ROOT/.venv/bin/python"
# 确认 seatmux 解析到本 checkout 的 src（可编辑安装），而不是搬迁前的旧路径；-P 不把当前目录加入 sys.path。
PROBE='import importlib.util as u, os, sys
s = u.find_spec("seatmux")
src = os.path.realpath(sys.argv[1]) + os.sep
sys.exit(0 if s and s.origin and os.path.realpath(s.origin).startswith(src) else 3)'
VENV_ERROR=""

check_venv() {
  if [[ ! -x "$VENV_PY" ]]; then
    VENV_ERROR="未找到可执行的 $VENV_PY（首次运行，或它指向的解释器已被删除/移动）"
    return 1
  fi
  local out status=0
  out="$("$VENV_PY" -P -c "$PROBE" "$ROOT/src" 2>&1)" || status=$?
  if (( status == 0 )); then
    return 0
  elif (( status == 3 )); then
    VENV_ERROR="虚拟环境中的 seatmux 未安装或仍指向其他 checkout（例如搬迁前的旧路径）"
  else
    VENV_ERROR="虚拟环境 Python 无法运行（退出码 $status）：$out"
  fi
  return 1
}

sync_project() {
  if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' '首次安装或修复虚拟环境需要 uv 和 Python 3.11+。请先按 https://docs.astral.sh/uv/getting-started/installation/ 安装 uv，然后重新运行本脚本。' >&2
    exit 69
  fi
  local status=0
  uv sync --project "$ROOT" --frozen --extra web --no-dev --inexact --no-python-downloads >&2 || status=$?
  if (( status == 0 )); then
    return 0
  fi
  if ! uv python find --project "$ROOT" --no-python-downloads >/dev/null 2>&1; then
    printf '依赖同步失败（uv 退出码 %s）：未找到可用的 Python 3.11+，且本脚本不会自动下载 Python。\n请用系统包管理器安装 Python 3.11+（或运行 uv python install 3.12），确认 uv python find ">=3.11" 能找到后，再运行 %q install。\n' \
      "$status" "$ROOT/seatmux.sh" >&2
  else
    printf '依赖同步失败（uv 退出码 %s）：请根据上方 uv 输出排查网络/代理、磁盘空间或权限问题后，运行 %q install 重试。\n若 %q 来自其他机器或已损坏，可手动删除该目录后再 install（脚本不会自动删除）。\n' \
      "$status" "$ROOT/seatmux.sh" "$ROOT/.venv" >&2
  fi
  exit "$status"
}

require_ready() {
  if check_venv; then
    return 0
  fi
  printf 'uv 同步完成，但 SeatMux 虚拟环境仍不可用：%s\n请手动删除 %q 后运行 %q install 重建（脚本不会自动删除）。\n' \
    "$VENV_ERROR" "$ROOT/.venv" "$ROOT/seatmux.sh" >&2
  exit 70
}

ensure_ready() {
  if check_venv; then
    return 0
  fi
  if [[ -e "$ROOT/.venv" || -L "$ROOT/.venv" ]]; then
    printf '检测到虚拟环境不可用：%s；正在用 uv 同步修复（不会重放任何业务任务）。\n' "$VENV_ERROR" >&2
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
    printf '离线帮助需要 Python 3.11+，但未找到 %q。请安装 Python 3.11+ 或设置 PYTHON=/path/to/python3，也可先运行 %q install。\n' \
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
    # update 子命令统一负责快进拉取和依赖同步；只在尚未安装或环境失效时引导环境。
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
