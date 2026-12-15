"""工具参数级 PIT / holdout 守卫（v6.1）。

graph.py 的白名单是装载期、粗粒度的"这个 Skill 能不能用 data_query"。
真正的 PIT 违规与 holdout 污染发生在调用参数里：一个被授权的数据工具，
参数里照样可以查未来区间或 holdout 封存分区。白名单全绿不等于数据没越界。

本守卫是 ToolExecutor 的**前置不变量**，和裁判一样不可被 Learnings 绕过；
违规确定性拒绝并写 tool_pit_violation 事件。
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Tuple

DATE_KEYS = (
    "as_of", "date", "trade_date", "start_date", "end_date",
    "cutoff", "evaluation_date",
)
HOLDOUT_KEYS = ("partition", "dataset", "source", "path")
HOLDOUT_MARKERS = ("holdout", "封存", "oos_final")
FUTURE_FLAGS = ("lookahead", "use_future", "include_holdout", "peek_future")


class PITGuard:
    """参数级 point-in-time 断言。"""

    def __init__(self, *, as_of: str = "",
                 holdout_cutoff: str = "",
                 allowed_requesters: Optional[set] = None):
        self.as_of = str(as_of or "")
        self.holdout_cutoff = str(holdout_cutoff or "")
        self.allowed_requesters = set(
            allowed_requesters or {"final_eval", "audit"})

    def check(self, tool_name: str, args: Mapping[str, Any],
              requester: str = "") -> Tuple[bool, str]:
        """返回 (允许, 拒绝理由)。"""
        for flag in FUTURE_FLAGS:
            if args.get(flag) is True:
                return False, (
                    f"工具 {tool_name} 参数含未来数据开关 {flag}=True")

        if self.as_of:
            for key in DATE_KEYS:
                value = args.get(key)
                if isinstance(value, str) and value and value > self.as_of:
                    return False, (
                        f"工具 {tool_name} 尝试读取未来数据: "
                        f"{key}={value} > as_of={self.as_of}")

        if self.holdout_cutoff:
            for key in DATE_KEYS:
                value = args.get(key)
                if isinstance(value, str) and value and value >= self.holdout_cutoff:
                    return False, (
                        f"工具 {tool_name} 命中 holdout 封存区间: "
                        f"{key}={value} >= cutoff={self.holdout_cutoff}")

        for key in HOLDOUT_KEYS:
            value = str(args.get(key) or "").lower()
            if any(marker in value for marker in HOLDOUT_MARKERS):
                if requester not in self.allowed_requesters:
                    return False, (
                        f"工具 {tool_name} 试图访问 holdout 分区 "
                        f"({key}={value})，requester={requester or 'unknown'} "
                        "不在白名单")
        return True, ""


__all__ = ["PITGuard", "DATE_KEYS", "HOLDOUT_KEYS", "HOLDOUT_MARKERS"]
