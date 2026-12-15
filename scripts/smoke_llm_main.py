"""最小主链路冒烟：验证 LLM 主链路端到端跑通。

走真实后端（非 stub），路径：
  加载 .env → create_llm_client（真实 OpenAICompatibleAdapter）
  → resolve_provider（角色路由 + 画像二元 provider/model）
  → AuditedLLMClient.complete（真实 HTTP 调用 + 血统 + 成本追踪）

用法：
  cd src/quant_swarm && PYTHONPATH=. ../../.venv/Scripts/python.exe ../../scripts/smoke_llm_main.py [role]
  默认 role=narrator（reasoning 画像）
"""
from __future__ import annotations

import asyncio
import os
import sys
import time

# 项目根 .env 简单加载（不依赖 python-dotenv）
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))


def _load_env(path: str) -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


def main() -> int:
    _load_env(os.path.join(_ROOT, ".env"))

    from quant_swarm.core.event_log import SqliteEventLog
    from quant_swarm.core.llm import create_llm_client
    from quant_swarm.core.llm.routing import resolve_provider

    role = sys.argv[1] if len(sys.argv) > 1 else "narrator"

    # 1. 角色路由解析（走画像二元 provider/model，含 .env 覆盖）
    decision = resolve_provider(role)
    print(f"[1] 路由解析  role={role} -> 画像={decision.role_profile} "
          f"provider={decision.provider} model={decision.model or '(画像级未设，回落 provider 默认)'}")
    print(f"    table_hash={decision.table_hash[:16]}...")

    # 2. 构造真实后端 client（默认开角色路由）
    # event_log 为工厂必填的审计出口；真机主链路的 LLM 血统/成本落此 log。
    # 冒烟脚本用内存库即可（验证链路而非持久化），与 smoke_l7_real_llm 一致。
    event_log = SqliteEventLog(":memory:")
    client = create_llm_client(event_log=event_log)

    # 3. 真实调用
    messages = [
        {"role": "system", "content": "你是量化因子挖掘助手，回答要简洁。"},
        {"role": "user", "content": "用一句话说明什么是动量因子。"},
    ]
    t0 = time.time()
    resp = client.complete_sync(
        messages=messages,
        role=role,
        temperature=0.0,
        max_tokens=64,
        trace_id=f"smoke-{int(time.time())}",
    )
    dt = time.time() - t0

    print(f"\n[2] 调用结果  ok={resp.ok}  latency={dt:.1f}s")
    if resp.ok:
        print(f"    output={resp.output!r}")
        print(f"    served_model={resp.served_model!r}")
        print(f"    eval_anchor={resp.eval_anchor!r}")
        print(f"    usage={resp.usage}")
        print(f"    cache_hit={resp.cache_hit}")
    else:
        print(f"    error={resp.error!r}")

    print(f"\n=== 结果：{'✅ 主链路跑通' if resp.ok else '❌ 失败'} ===")
    return 0 if resp.ok else 1


if __name__ == "__main__":
    sys.exit(main())
