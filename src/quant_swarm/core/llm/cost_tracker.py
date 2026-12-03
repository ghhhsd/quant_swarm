"""成本追踪与预算熔断（v6.6）。

补的是「可观测性与成本追踪」里缺的最后一公里：

事件流里已经记录了每次调用的 usage（input/output/total tokens），但三件事
没做——(1) token 没折成金额；(2) 没有每日预算上限；(3) 没有聚合查询视图。
本模块补前两件：把 token 按 provider 定价表折成金额，累计每日成本，超预算
即抛 CostBudgetExceeded（调用方在发起真实 HTTP 前先 check，超了直接拒发）。

设计纪律：
- 定价表是「公开口径、可配置」，不是硬编码真相——模型与价格随市场变化，
  改价格只需改 PRICING 或传入覆盖表，不碰调用逻辑。
- 金额只作「成本观测 + 熔断」用，不进入指纹、不进入 N 口径、不参与评分分段
  （成本是运维维度，不是评分维度，避免把价格波动误读成信号变化）。
- 熔断是「显式、可审计」的：超预算写 cost_budget_exceeded 事件并抛异常，
  绝不静默截断、静默降级。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from quant_swarm.core.llm.errors import LLMError

from quant_swarm.core.events import COST_BUDGET_EXCEEDED

class CostBudgetExceeded(LLMError):
    """每日成本预算超限。"""


# 每百万 token 的美元单价（公开口径，2026 年 12 月，可配置覆盖）。
# 键：provider 名。值：(input_price_per_1M_usd, output_price_per_1M_usd)
PRICING: Dict[str, Tuple[float, float]] = {
    "openai": (2.50, 10.00),     # gpt-4o 量级（公开口径，签约以官方为准）
    "deepseek": (0.27, 1.10),    # deepseek-chat 公开价
    "qwen": (0.28, 1.12),        # qwen-plus 公开量级
}

# 美元 → 人民币汇率（观测用，非结算，可配置覆盖）
USD_TO_CNY = 7.0


@dataclass
class CostRecord:
    """一次调用的成本（人民币元）。"""
    provider: str
    input_tokens: int
    output_tokens: int
    cost_cny: float
    ts: float = field(default_factory=time.time)


class CostTracker:
    """按 provider 累计成本，超每日预算即拒绝。

    线程安全：同一进程内并发调用共用同一个 tracker（AuditedLLMClient 默认
    全局单例），用 RLock 保护累计器。
    """

    def __init__(self,
                 daily_budget_cny: float = 50.0,
                 pricing: Optional[Dict[str, Tuple[float, float]]] = None,
                 usd_to_cny: float = USD_TO_CNY,
                 event_log=None):
        self.daily_budget_cny = daily_budget_cny
        self.pricing = pricing or PRICING
        self.usd_to_cny = usd_to_cny
        self.event_log = event_log
        self._lock = threading.RLock()
        # date_key -> {provider: [CostRecord, ...]}（多次调用累加，不覆盖）
        self._records: Dict[str, Dict[str, list]] = {}
        self._day = self._today_key()

    @staticmethod
    def _today_key() -> str:
        return time.strftime("%Y-%m-%d")

    def _rollover_if_needed(self) -> None:
        """跨天自动清零（每日预算按自然日计）。"""
        today = self._today_key()
        if today != self._day:
            self._day = today
            self._records.clear()

    @staticmethod
    def cost_cny(provider: str, input_tokens: int, output_tokens: int,
                 pricing: Dict[str, Tuple[float, float]],
                 usd_to_cny: float = USD_TO_CNY) -> float:
        """token → 人民币金额。未知 provider 视为零价（观测降级，不阻塞）。"""
        ip, op = pricing.get(provider, (0.0, 0.0))
        usd = (input_tokens * ip + output_tokens * op) / 1_000_000.0
        return usd * usd_to_cny

    def remaining_budget(self) -> float:
        with self._lock:
            self._rollover_if_needed()
            spent = self.total_spent_today()
            return max(0.0, self.daily_budget_cny - spent)

    def total_spent_today(self) -> float:
        with self._lock:
            self._rollover_if_needed()
            return sum(r.cost_cny for recs in self._records.values()
                       for rl in recs.values() for r in rl)

    def check(self, provider: str, input_tokens: int,
              output_tokens: int, *, trace_id: str = "") -> None:
        """发起真实 HTTP 前调用：预算不足则抛 CostBudgetExceeded。"""
        with self._lock:
            self._rollover_if_needed()
            cost = self.cost_cny(
                provider, input_tokens, output_tokens,
                self.pricing, self.usd_to_cny)
            spent = self.total_spent_today()
            if spent + cost > self.daily_budget_cny:
                if self.event_log is not None:
                    self.event_log.append(COST_BUDGET_EXCEEDED, {
                        "provider": provider,
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                        "estimated_cost_cny": round(cost, 6),
                        "spent_cny": round(spent, 6),
                        "budget_cny": self.daily_budget_cny,
                        "trace_id": trace_id,
                        "decision": "reject_call_no_switch",
                    })
                raise CostBudgetExceeded(
                    f"每日成本预算 {self.daily_budget_cny} 元已用尽"
                    f"（已花 {spent:.4f}，本次预估 {cost:.4f}，"
                    f"provider={provider}）")

    def record(self, provider: str, input_tokens: int,
               output_tokens: int) -> CostRecord:
        """调用成功后累计成本，返回记录。"""
        with self._lock:
            self._rollover_if_needed()
            cost = self.cost_cny(
                provider, input_tokens, output_tokens,
                self.pricing, self.usd_to_cny)
            rec = CostRecord(
                provider=provider, input_tokens=input_tokens,
                output_tokens=output_tokens, cost_cny=cost)
            self._records.setdefault(self._day, {}).setdefault(
                provider, []).append(rec)
            return rec

    def summary(self) -> Dict[str, Dict[str, float]]:
        """聚合视图：{provider: {calls 计数, cost_cny}}。"""
        with self._lock:
            self._rollover_if_needed()
            out: Dict[str, Dict[str, float]] = {}
            for recs in self._records.values():
                for provider, rl in recs.items():
                    d = out.setdefault(provider, {"calls": 0.0, "cost_cny": 0.0})
                    d["calls"] += len(rl)
                    d["cost_cny"] += sum(r.cost_cny for r in rl)
            for d in out.values():
                d["cost_cny"] = round(d["cost_cny"], 6)
            return out


__all__ = [
    "CostTracker", "CostRecord", "CostBudgetExceeded",
    "PRICING", "USD_TO_CNY",
]
