#!/usr/bin/env bash
# 从任意工作目录启动；只安装本项目锁定依赖，不安装厂商CLI或操作账号凭证。
set -euo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if ! command -v uv >/dev/null 2>&1; then
  printf '%s\n' 'SeatMux 需要 uv 和 Python 3.11+。请先按 https://docs.astral.sh/uv/getting-started/installation/ 安装 uv。' >&2
  exit 69
fi
# inexact保留开发者已有工具；no-dev避免普通用户安装pytest/浏览器测试驱动。
uv sync --project "$ROOT" --frozen --extra web --no-dev --inexact --no-python-downloads
if [ "$#" -eq 0 ]; then
  set -- ui
fi
exec "$ROOT/.venv/bin/seatmux" "$@"
