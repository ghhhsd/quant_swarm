"""最小连通冒烟：验证 DeepSeek 与千问(DashScope) 的 API key + 端点连通性。

只发一个 1-token 级的极小请求，用于确认：
  1. key 正确（401/403 会立刻暴露）
  2. 端点可达、模型名可用
  3. 返回格式符合 OpenAI-compatible

不写入任何事件流 / 成本追踪，独立于 quant_swarm 主链路——这是**探测专用旁路**：
真实计费请求不计入账本，模型名必须与 `core/llm/config.py` 的 pinned_model 对齐，
否则"探测通过"不能证明生产配置可用（Q96 接受评审 C1）。
"""
from __future__ import annotations

import os
import sys
import time

import httpx

# 尽力加载项目根 .env（简单解析，不依赖 python-dotenv）
_ENV_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")


def _load_env(path: str) -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


# 目标清单：(provider 名, base_url, 模型, 环境变量键)
TARGETS = [
    ("deepseek", "https://api.deepseek.com/v1", "deepseek-flash", "DEEPSEEK_API_KEY"),
    ("qwen",     "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus", "DASHSCOPE_API_KEY"),
]


def smoke(name: str, base_url: str, model: str, api_key: str) -> bool:
    if not api_key:
        print(f"[{name}] SKIP  —— 未配置 {name} 的 API key")
        return False
    url = f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "stream": False,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    t0 = time.time()
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, json=payload, headers=headers)
        dt = (time.time() - t0) * 1000
        if resp.status_code == 200:
            data = resp.json()
            content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
            usage = data.get("usage", {})
            print(
                f"[{name}] OK    status={resp.status_code} model={model} "
                f"latency={dt:.0f}ms reply={content!r} "
                f"usage={usage}"
            )
            return True
        else:
            print(f"[{name}] FAIL  status={resp.status_code} body={resp.text[:300]}")
            return False
    except httpx.HTTPError as e:
        dt = (time.time() - t0) * 1000
        print(f"[{name}] ERROR transport={type(e).__name__}: {e} (latency={dt:.0f}ms)")
        return False


def main() -> int:
    _load_env(_ENV_PATH)
    results = {}
    for name, base_url, model, env_key in TARGETS:
        results[name] = smoke(name, base_url, model, os.environ.get(env_key, ""))

    print("\n=== 汇总 ===")
    ok = [n for n, r in results.items() if r]
    fail = [n for n, r in results.items() if not r and os.environ.get(dict((t[0], t[3]) for t in TARGETS)[n])]
    for n, r in results.items():
        print(f"  {n}: {'连通' if r else '未通过/未配置'}")
    print(f"\n连通 {len(ok)}/{len(TARGETS)}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
