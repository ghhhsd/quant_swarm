#!/usr/bin/env bash
# 架构守卫快层（Q96 接受评审 D1）：死代码 + qharness 门禁 + 依赖方向。
# 实测约 36s，适合本地重复执行 / pre-commit；慢层用 check_architecture_all.sh。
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
exec "$PY" -m pytest -q --no-header \
  src/quant_swarm/tests/architecture/test_dead_code_guard.py \
  src/quant_swarm/tests/architecture/test_qharness_gate.py \
  src/quant_swarm/tests/architecture/test_layer_dependencies.py
