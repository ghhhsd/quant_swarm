"""
Shadow 输出（v3.3 新增：只写不读）。

问题：候选层 shadow 运行，操作者可能"依赖"其输出，
      形成沉没成本与既成事实，反向施压晋升。
修正：shadow 输出只写不读，操作者只能看聚合统计。
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List
import threading


@dataclass
class ShadowAggregate:
    """聚合统计（只暴露聚合，不暴露具体）。"""
    n_total: int
    n_flagged: int
    flag_rate: float
    mean_metric: float


@dataclass
class ShadowRecord:
    """Shadow 观察记录（只写；主干不能 read 具体条目）。"""
    fid: str
    expression: str
    started_at: str
    ends_at: str = ""
    threshold: float = 0.0
    net_sharpe: float = 0.0
    flagged: bool = False
    metric: float = 0.0

    def to_event_payload(self) -> Dict[str, Any]:
        return {
            "fid": self.fid, "expression": self.expression,
            "started_at": self.started_at, "ends_at": self.ends_at,
            "threshold": self.threshold, "net_sharpe": self.net_sharpe,
        }


class ShadowOutput:
    """
    Shadow 输出。

    - write()：写入具体输出（内部存储）
    - read()：禁止——抛 PermissionError
    - get_aggregate()：只返回聚合统计
    """

    def __init__(self):
        self._outputs: Dict[str, Any] = {}
        self._lock = threading.Lock()

    def write(self, key: str, value: Any) -> None:
        """只写——主干不可查询具体输出。"""
        with self._lock:
            self._outputs[key] = value

    def read(self, key: str) -> Any:
        """禁止读具体输出。"""
        raise PermissionError(
            "shadow 输出不可被主干读取（防依赖型事实晋升）。"
            "只能通过 get_aggregate() 看聚合统计。"
        )

    def get_aggregate(self) -> ShadowAggregate:
        """只暴露聚合统计。"""
        with self._lock:
            n_total = len(self._outputs)
            if n_total == 0:
                return ShadowAggregate(0, 0, 0.0, 0.0)
            flagged = [
                v for v in self._outputs.values()
                if ((isinstance(v, dict) and v.get("flagged", False))
                    or (isinstance(v, ShadowRecord) and v.flagged))
            ]
            metrics = [
                (v.get("metric", 0.0) if isinstance(v, dict) else v.metric)
                for v in self._outputs.values()
                if isinstance(v, (dict, ShadowRecord))
            ]
            return ShadowAggregate(
                n_total=n_total,
                n_flagged=len(flagged),
                flag_rate=len(flagged) / n_total,
                mean_metric=float(sum(metrics) / len(metrics))
                if metrics else 0.0,
            )