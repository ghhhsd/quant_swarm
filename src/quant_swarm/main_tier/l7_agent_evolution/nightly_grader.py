"""
夜间评分（短期自进化）。

频率：每个交易日结束后。
输入：当日 L2 的 NetworkResult + 实际回测结果。
输出：结构化评分记录，写入 shared_memory。

关键约束：
- 评分由代码计算，不由 LLM 生成。
- LLM 只负责"归因标签"，数值必须来自回测引擎和 DSL 检查。
"""
from dataclasses import dataclass
from typing import Optional, List, Dict, Any
import time

from core.event_log import EventLog, GLOBAL_EVENT_LOG


@dataclass
class NightlyGrade:
    """单日评分记录。"""
    date: str
    hid: str
    debate_quality: float      # 辩论分歧度是否合理（0-1）
    codegen_quality: float     # 表达式是否通过 L4/L5（0/1）
    realized_sharpe: float     # 实际净 Sharpe
    root_cause: Optional[str]  # 错误根因（9 类之一）


class NightlyGrader:
    """夜间评分器。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._grades: List[NightlyGrade] = []

    def grade(self, date: str, hid: str,
              network_result: Any,
              bt_result: Any,
              gate_decision: Any,
              root_cause: Optional[str] = None) -> NightlyGrade:
        """
        评分。

        数值全部来自代码：
        - debate_quality：从 network_result.debate.final_divergence 推导
        - codegen_quality：从 gate_decision.admitted 推导
        - realized_sharpe：从 bt_result.net_sharpe 读
        - root_cause：LLM 归因（可选）
        """
        # 辩论质量：分歧度 0.15-0.5 之间为最佳（既有对抗又有收敛）
        divergence = network_result.debate.final_divergence
        if 0.15 <= divergence <= 0.5:
            debate_quality = 1.0
        elif divergence < 0.15:
            debate_quality = 0.7  # 太容易收敛，可能没充分对抗
        else:
            debate_quality = 0.5  # 分歧过大，可能辩论失败

        codegen_quality = 1.0 if gate_decision.admitted else 0.0
        realized_sharpe = float(bt_result.net_sharpe)

        grade = NightlyGrade(
            date=date, hid=hid,
            debate_quality=debate_quality,
            codegen_quality=codegen_quality,
            realized_sharpe=realized_sharpe,
            root_cause=root_cause,
        )
        self._grades.append(grade)

        self.event_log.append("nightly_grade", {
            "date": date, "hid": hid,
            "debate_quality": debate_quality,
            "codegen_quality": codegen_quality,
            "realized_sharpe": realized_sharpe,
            "root_cause": root_cause,
        })
        return grade

    def get_grades(self) -> List[NightlyGrade]:
        return list(self._grades)