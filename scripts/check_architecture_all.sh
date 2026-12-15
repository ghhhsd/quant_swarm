#!/usr/bin/env bash
# 架构守卫慢层（Q96 接受评审 D1）：tests/architecture 全量。
# 实测约 8 分钟，适合合并前 / 定时执行；不适合 pre-commit。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/Scripts/python.exe"
if [[ ! -x "$PY" ]]; then
  PY="$ROOT/.venv/bin/python"
fi
if [[ ! -x "$PY" ]]; then
  echo "未找到虚拟环境 Python：$ROOT/.venv" >&2
  exit 2
fi

cd "$ROOT"
exec "$PY" -m pytest -q --no-header src/quant_swarm/tests/architecture
