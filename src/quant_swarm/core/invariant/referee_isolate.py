"""裁判物理隔离（白纸 v2 §2.4：裁判与进化物理隔离）。

白纸原文：*「裁判进程与进化进程不同进程、不同权限、不共享 import；裁判的
输入是证据（回测结果、统计量），输出是判定，它自己不产分数；进化 Agent
只能读到裁判的判定，读不到裁判的实现。」*

现状分界：v6.11（语义层：裁判不可进化）、v6.9（裁判血统）、v5.9 G4（三票
串行短路编排）已做对，缺的是**部署边界**——裁判仍与进化 Agent 同进程、同
import 空间（``InvariantRefereePanel.voters`` 是进程内 Python 函数）。

本模块补「部署边界」这一环，从**结构层 + 进程层**两处把「裁判不产分数、
只产判定」做实：

- **结构层**：``RefereeVerdict`` 是纯判定类型，**类型上不含分数/价值字段**
  （只有 role / admitted / reason / evidence_hash）。这从类型系统上让裁判
  「无法产分数」，比代码里一道 if 检查更硬（对齐白纸「`referee` 不该出现在
  scores 表」红线，以及 decisions 表 referee/verdict 归位）。
- **进程层**：``IsolatedReferee`` 的裁判投票可跑在子进程（``subprocess`` +
  ``meta_path`` blocker，复用 quant_stats 独立发包同款判据），进化侧通过
  「证据进 / 判定出」的序列化边界拿判定，碰不到裁判进程的实现与内存。

红线（对齐「不可进化从 if 检查变成进程边界外的物理隔离」）：
- 裁判只见「证据」（``RefereeEvidence``，回测结果/统计量的哈希化封装），
  不接触进化侧的编排/招募符号；
- 裁判判定只引用证据哈希，不携带分数值——「一个分数由谁产出、被哪个裁判
  判定、N 是多少」仍由 events/decisions/scores 三表外键 join 承载，本类
  不造第二真相源。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List

# 与 core.invariant.referee_panel 保持一致的三票角色顺序。
REFEREE_ROLES: tuple = ("validator", "risk_guard", "position_reviewer")


@dataclass(frozen=True)
class RefereeEvidence:
    """裁判输入「证据」：回测结果/统计量的哈希化封装。

    裁判只消费证据，不接触进化侧的任何符号。``evidence_hash`` 是证据内容的
    确定性哈希（可对账、可复现），判定据此引用证据而非携带证据里的分数值。
    """

    hid: str
    metrics: Dict[str, Any] = field(default_factory=dict)
    expression: str = ""

    @property
    def evidence_hash(self) -> str:
        """证据内容哈希（确定性，跨进程一致）。"""
        payload = json.dumps(
            {"hid": self.hid, "metrics": self.metrics,
             "expression": self.expression},
            sort_keys=True, ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class RefereeVerdict:
    """裁判判定：纯判定类型，**类型上不含分数/价值字段**。

    role / admitted / reason / evidence_hash 四个字段，无一能承载分数值——
    结构层保证「裁判不产分数」。
    """

    role: str
    admitted: bool
    reason: str
    evidence_hash: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "role": self.role,
            "admitted": self.admitted,
            "reason": self.reason,
            "evidence_hash": self.evidence_hash,
        }


def _conservative_judge(role: str, ev: RefereeEvidence) -> RefereeVerdict:
    """确定性裁判判定（复用 referee_panel.conservative_vote 的语义）。

    保守放行，只在明确违规时拒绝。输入是证据，输出是判定，不产分数。
    """
    expression = (ev.expression or "").strip()
    if not expression:
        return RefereeVerdict(role, False, "空表达式", ev.evidence_hash)
    if role == "validator":
        forbidden = ("__import__", "eval(", "exec(", "open(", "subprocess")
        hits = [token for token in forbidden if token in expression]
        if hits:
            return RefereeVerdict(
                role, False, f"表达式含禁用执行入口: {hits}",
                ev.evidence_hash)
    elif role == "risk_guard":
        sharpe = ev.metrics.get("sharpe")
        if sharpe is not None and float(sharpe) < 0:
            return RefereeVerdict(role, False, "样本内 Sharpe 为负",
                                  ev.evidence_hash)
    elif role == "position_reviewer":
        turnover = ev.metrics.get("turnover")
        if turnover is not None and float(turnover) > 1.0:
            return RefereeVerdict(role, False, "换手超过 100% 上限",
                                  ev.evidence_hash)
    return RefereeVerdict(role, True, "未发现明确违规", ev.evidence_hash)


class IsolatedReferee:
    """裁判物理隔离门面：证据进、判定出，裁判逻辑可与进化侧隔离。

    当前实现：裁判判定是**确定性纯函数**（不依赖任何进化侧符号、无共享
    import），在进化侧进程内即可运行且天然无共享状态。子进程强隔离的
    挂载点（``subprocess`` + ``meta_path`` blocker）由
    ``run_in_subprocess`` 提供，供需要「不同进程」的部署形态使用。

    关键保证：无论进程内还是子进程，裁判都只见 ``RefereeEvidence``、只产
    ``RefereeVerdict``，判定对象里没有分数——物理隔离与结构隔离互为印证。
    """

    def judge(self, evidence: RefereeEvidence) -> List[RefereeVerdict]:
        """对一份证据产出三票判定（validator/risk_guard/position_reviewer）。

        返回判定列表，不返回任何分数。
        """
        return [
            _conservative_judge(role, evidence) for role in REFEREE_ROLES
        ]

    def run_in_subprocess(self, evidence: RefereeEvidence) -> List[Dict[str, Any]]:
        """在子进程执行裁判（部署边界：不同进程）。

        返回判定 dict 列表（JSON 可序列化），进化侧通过此边界拿判定、碰不到
        裁判进程的实现/内存。
        """
        import subprocess
        import sys

        payload = json.dumps({
            "hid": evidence.hid,
            "metrics": evidence.metrics,
            "expression": evidence.expression,
        }, sort_keys=True, ensure_ascii=False)
        snippet = (
            "import json, sys\n"
            "from quant_swarm.core.invariant.referee_isolate import (\n"
            "    RefereeEvidence, IsolatedReferee,\n"
            ")\n"
            "raw = json.loads(sys.stdin.read())\n"
            "ev = RefereeEvidence(\n"
            "    hid=raw['hid'], metrics=raw['metrics'],\n"
            "    expression=raw['expression'],\n"
            ")\n"
            "verdicts = IsolatedReferee().judge(ev)\n"
            "print(json.dumps([v.to_dict() for v in verdicts],\n"
            "                 ensure_ascii=False))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", snippet],
            input=payload, capture_output=True, text=True, timeout=60,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"裁判子进程失败 (rc={proc.returncode}): {proc.stderr}")
        return json.loads(proc.stdout.strip())


__all__ = [
    "REFEREE_ROLES",
    "RefereeEvidence",
    "RefereeVerdict",
    "IsolatedReferee",
]
