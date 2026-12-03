"""Provider 健康门控（v6.8）：冷启动探活 + 运行期暂停态。

设计出处与纪律：
- 不引入备用 / fallback（provider 评审结论：显式失败 > 静默降级，评分序列
  必须在同一 provider+版本上可比）。
- 冷启动：key 有值 ≠ key 可用，故发 1-token 极小请求验证真实连通。
- 运行期：provider 不可用时进入「暂停态」，后续调用显式拒绝并提示用户，
  而不是静默空转或反复失败；用户解决后显式 resume 恢复。
- 暂停 / 恢复均写事件留痕（真相源唯一，append-only）。

与 CircuitBreaker 的分工：
- CircuitBreaker：短时故障的快速失败（连续失败→打开→超时试探恢复），
  属于自动化的「熔断」。
- ProviderHealthGate：人工介入的「暂停 / 恢复」，暂停后不自动恢复，
  必须等用户显式 resume（或重启进程）。两者可叠加：熔断自动恢复是给
  瞬时抖动，暂停是给「需要人处理」的持续不可用。
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from quant_swarm.core.llm.config import ProviderConfig, get_api_key
from quant_swarm.core.llm.errors import LLMError

from quant_swarm.core.events import PROVIDER_PAUSED, PROVIDER_RESUMED

class ProviderPaused(LLMError):
    """provider 处于暂停态，调用被拒绝；需用户解决后 resume。"""

    def __init__(self, provider: str, reason: str = ""):
        super().__init__(
            f"provider {provider} 已暂停，请检查并解决后恢复"
            + (f"（原因：{reason}）" if reason else "")
        )
        self.provider = provider
        self.reason = reason


class ProviderHealthError(LLMError):
    """冷启动探活失败（key 就位但请求不通）。"""


@dataclass
class ProbeResult:
    """一次连通性探活结果。"""
    provider: str
    ok: bool
    latency_ms: float = 0.0
    status_code: int = 0
    error: str = ""
    model: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider, "ok": self.ok,
            "latency_ms": self.latency_ms, "status_code": self.status_code,
            "error": self.error, "model": self.model,
        }


class ProviderHealthGate:
    """运行期 provider 暂停 / 恢复门控（人工介入，不自动恢复）。"""

    def __init__(self, event_log=None):
        self._paused: Dict[str, str] = {}  # provider -> reason
        self._event_log = event_log

    def pause(self, provider: str, *, reason: str = "", trace_id: str = "",
              event_log=None) -> None:
        """暂停 provider：后续调用显式拒绝，直到 resume。"""
        self._paused[provider] = reason
        log = event_log or self._event_log
        if log is not None:
            log.append(PROVIDER_PAUSED, {
                "provider": provider, "reason": reason,
                "trace_id": trace_id,
            })

    def resume(self, provider: str, *, trace_id: str = "",
               event_log=None) -> None:
        """恢复 provider（用户已解决）。"""
        if provider in self._paused:
            del self._paused[provider]
        log = event_log or self._event_log
        if log is not None:
            log.append(PROVIDER_RESUMED, {
                "provider": provider, "trace_id": trace_id,
            })

    def is_paused(self, provider: str) -> bool:
        return provider in self._paused

    def reason(self, provider: str) -> str:
        return self._paused.get(provider, "")

    def assert_available(self, provider: str) -> None:
        """调用前守卫：暂停则抛 ProviderPaused（显式，不 fallback）。"""
        if provider in self._paused:
            raise ProviderPaused(provider, self._paused[provider])

    def paused_providers(self) -> List[str]:
        return sorted(self._paused)


async def probe_provider_async(
    cfg: ProviderConfig,
    *,
    http_client=None,
    timeout: float = 30.0,
) -> ProbeResult:
    """发一个 1-token 极小请求，验证 key + 端点 + 模型真实连通。

    复用 effective_model()（v6.7），因此探活的模型与真实调用一致。
    不发重试——探活要的是「现在能不能通」的即时信号，而非重试掩盖。
    """
    t0 = time.time()
    model = cfg.effective_model()
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {get_api_key(cfg)}",
        "Content-Type": "application/json",
    }
    try:
        import httpx
        own_client = http_client is None
        client = http_client or httpx.AsyncClient()
        try:
            resp = await client.post(
                f"{cfg.base_url}/chat/completions",
                json=payload, headers=headers, timeout=timeout,
            )
        finally:
            if own_client:
                await client.aclose()
        dt = (time.time() - t0) * 1000
        if resp.status_code == 200:
            return ProbeResult(provider=cfg.name, ok=True,
                               latency_ms=dt, status_code=200, model=model)
        return ProbeResult(provider=cfg.name, ok=False, latency_ms=dt,
                           status_code=resp.status_code, model=model,
                           error=resp.text[:300])
    except Exception as e:  # noqa: BLE001 —— 探活要把一切异常归一为「不可用」
        dt = (time.time() - t0) * 1000
        return ProbeResult(provider=cfg.name, ok=False, latency_ms=dt,
                           model=model, error=f"{type(e).__name__}: {e}")


def probe_provider(cfg: ProviderConfig, *, timeout: float = 30.0) -> ProbeResult:
    """同步门面（供冷启动脚本 / 非 async 入口使用）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(probe_provider_async(cfg, timeout=timeout))
    raise RuntimeError(
        "probe_provider 不能在已运行的事件循环内调用，请使用 "
        "await probe_provider_async()"
    )


async def probe_all_async(
    providers: Dict[str, ProviderConfig],
    *,
    timeout: float = 30.0,
) -> Dict[str, ProbeResult]:
    """并发探活所有 provider（冷启动检查用）。"""
    results = await asyncio.gather(
        *[probe_provider_async(cfg, timeout=timeout)
          for cfg in providers.values()],
    )
    return {r.provider: r for r in results}


__all__ = [
    "ProviderPaused", "ProviderHealthError", "ProbeResult",
    "ProviderHealthGate", "probe_provider_async", "probe_provider",
    "probe_all_async",
]
