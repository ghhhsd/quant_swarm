#!/usr/bin/env bash
# gVisor 三连验证之 3：sandbox_runner.py 在 gVisor 容器内端到端求值（-i + stdin 传递）
set -u

WORK=/tmp/sandbox-test
mkdir -p "$WORK"
cp /mnt/d/softwares/IDE/workSpace/quant_swarm2/src/quant_swarm/core/executor/sandbox_runner.py "$WORK/"

echo "=== 合法求值（ts_mean 二维面板）在 gVisor 容器内 ==="
printf '%s' '{"code": "ts_mean(returns, 3)", "env": {"returns": [[1.0, 10.0], [2.0, 20.0], [3.0, 30.0], [4.0, 40.0], [5.0, 50.0]]}}' | \
  docker run --rm -i --runtime=runsc --network=none --cap-drop=ALL \
  --security-opt=no-new-privileges --read-only \
  -v "$WORK:/sandbox:ro" -w /sandbox \
  quant-sandbox:latest python sandbox_runner.py
echo ""

echo "=== 逃逸尝试（__import__）应被拦截 ==="
printf '%s' '{"code": "__import__(\"os\").system(\"echo hacked\")", "env": {}}' | \
  docker run --rm -i --runtime=runsc --network=none --cap-drop=ALL \
  --security-opt=no-new-privileges --read-only \
  -v "$WORK:/sandbox:ro" -w /sandbox \
  quant-sandbox:latest python sandbox_runner.py
echo ""
