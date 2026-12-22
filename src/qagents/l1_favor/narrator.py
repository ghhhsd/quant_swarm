"""Narrator（L1）：把确定性 ResearchPolicy 的方向配额变成可证伪叙事。

为什么需要：
- 冷启动时没有任何历史因子可依赖，第一轮因子必须有"叙事"作为输入。
- 原代码只有 Narrative 数据结构、NarrativeGate 校验与 hypothesis_pool 的
  事件重建，完全没有生产生成者——叙事只能由测试手工构造。
- Narrator 补上这一环：由 LLM 按 (family, quota) 生成叙事，过 NarrativeGate
  校验与哈希预承诺，并写 narrative_proposed / 以 PROPOSED 层级记账留痕。

设计纪律：
- 方向由 ResearchPolicy 给定，LLM 只负责"在这个方向里写一段可证伪的经济学
  叙事"，不允许 LLM 自己提出方向（防止 FDR 从内部被松开）。
- 三要素（机制 + 可观测变量 + 预期符号）必须齐全，缺一由 NarrativeGate 拒绝。
- 输出解析失败不静默：写 narrative_proposed(passed=false) 事件并跳过该条。
"""
from dataclasses import dataclass
from typing import List, Optional, Dict, Any
import json

from qledger import events as flow_events
from qledger.event_log import SqliteEventLog
from qllm import AuditedLLMClient, Priority
from qkernel.research.research_policy import ResearchPolicyResult
from qkernel.dsl import dsl_contract_text  # Q139：与 codegen/AST 同一符号真相源
from qagents.l1_favor.narrative import (
    Narrative, Direction, DecayPattern,
)
from qagents.l1_favor.narrative_gate import (
    NarrativeGate, NarrativeGateResult,
)


@dataclass
class NarrationResult:
    """Narrator 一轮输出。"""
    narratives: List[Narrative]
    commitments: List[Any]
    proposals: List[Dict[str, Any]]
    rejected: List[Dict[str, Any]]


class Narrator:
    """把方向配额变成可证伪叙事。"""

    DEFAULT_TEMPERATURE = 0.7

    def __init__(self,
                 llm: AuditedLLMClient,
                 governance=None,
                 *, event_log: SqliteEventLog,
                 gate: Optional[NarrativeGate] = None):
        self.llm = llm
        self.gov = governance
        self.event_log = event_log
        self.gate = gate or NarrativeGate(self.event_log)

    def propose(self, policy_result: ResearchPolicyResult,
                batch_id: str = "cold_start") -> NarrationResult:
        """按 ResearchPolicy 的配额逐方向生成叙事。

        每个 (family, quota) 生成 quota 条叙事；hid 形如
        `{batch_id}_{family}_{i}`，保证跨轮可去重。
        """
        narratives: List[Narrative] = []
        commitments: List[Any] = []
        proposals: List[Dict[str, Any]] = []
        rejected: List[Dict[str, Any]] = []

        for family, quota in policy_result.budget_allocation.items():
            for i in range(max(0, quota)):
                hid = f"{batch_id}_{family}_{i}"
                raw = self._call_llm(family, hid, policy_result)
                narrative = self._parse(family, hid, raw)
                if narrative is None:
                    rejected.append({
                        "hid": hid, "family": family,
                        "reason": "LLM 输出解析失败", "raw": raw,
                    })
                    self._record_rejected(hid, family, policy_result, raw)
                    continue

                gate_result = self.gate.commit(narrative)
                if not gate_result.passed:
                    rejected.append({
                        "hid": hid, "family": family,
                        "reason": (gate_result.failure_trace.message
                                   if gate_result.failure_trace else "叙事门拒绝"),
                    })
                    self._record_rejected(hid, family, policy_result, raw,
                                          gate_result)
                    continue

                narratives.append(narrative)
                commitments.append(gate_result.commitment)
                payload = {
                    "hid": hid,
                    "family": family,
                    "quota": quota,
                    "narrative": narrative.to_dict(),
                    "narrative_hash": gate_result.commitment.hash,
                    "policy_hash": policy_result.policy_hash,
                }
                proposals.append(payload)
                self.event_log.append(flow_events.NARRATIVE_PROPOSED, payload)
                self._record_trial(hid, policy_result, narrative)

        return NarrationResult(
            narratives=narratives,
            commitments=commitments,
            proposals=proposals,
            rejected=rejected,
        )

    def _call_llm(self, family: str, hid: str,
                  policy_result: ResearchPolicyResult) -> str:
        # Q139 断口 1：叙事生成阶段就把 DSL 合法符号全集注入 system 契约，
        # 并要求显式声明 observable_fields。此前 narrator 只有一条裸 user
        # message，模型不知道数据契约里有什么，才写出「买卖价差 10% 分位」
        # 这类清单外变量，直到 codegen AST 才暴露。
        system = (
            "你是量化研究流水线中的叙事生成角色。不可违反的约束：\n"
            "1. 只输出一个 JSON 对象，不输出其他文字。\n"
            "2. economic_logic 中涉及的可观测变量必须逐字来自下方清单；"
            "禁止使用清单外的字段名或自造符号，也不得声称清单外变量可观测。\n"
            "3. 若研究直觉需要清单外数据，请改用清单内等价代理字段或特征，"
            "并在 economic_logic 中说明这是代理。\n"
            "4. 必须在 JSON 中输出 observable_fields 字符串数组，"
            "逐字列举本叙事实际依赖的合法字段或特征（至少一个，不得为空）。\n"
            + dsl_contract_text()
        )
        prompt = (
            f"请为研究方向 {family} 生成一条可证伪的经济学叙事。\n"
            f"必须包含三要素：\n"
            f"1. mechanism_family：机制族（填 {family}）\n"
            f"2. economic_logic：经济学逻辑，说明可观测变量与预期收益符号；"
            f"可观测变量必须来自 system 契约中的合法清单\n"
            f"3. falsifiable_statement：明确的证伪条件\n"
            f"另需给出 direction(long/short/neutral)、conditions(生效条件列表)、"
            f"decay(persistent/fast_decay/regime_dependent)、"
            f"observable_fields(合法字段/特征数组，至少一个)。\n"
            f"只输出 JSON，不要输出其他文字。\n"
            f"policy_hash={policy_result.policy_hash} hid={hid}"
        )
        try:
            resp = self.llm.complete_sync(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                role="narrator",
                trace_id=f"narrator:{hid}",
                priority=Priority.ANALYST,
                temperature=self.DEFAULT_TEMPERATURE,
            )
            return resp.output or ""
        except Exception:
            return ""

    @staticmethod
    def _parse(family: str, hid: str, raw: str) -> Optional[Narrative]:
        if not raw:
            return None
        try:
            obj = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(obj, dict):
            return None
        try:
            direction = Direction(obj.get("direction", "neutral"))
            decay = DecayPattern(obj.get("decay", "unknown"))
        except ValueError:
            return None
        conditions = obj.get("conditions") or []
        if not isinstance(conditions, list):
            conditions = [str(conditions)]
        # Q139：自主叙事必须显式声明非空 observable_fields；缺失即拒绝解析，
        # 由 propose 写 NARRATIVE_PROPOSED(passed=false) 留痕，不进叙事门。
        raw_fields = obj.get("observable_fields")
        if not isinstance(raw_fields, list) or not raw_fields:
            return None
        observable_fields = list(dict.fromkeys(str(f) for f in raw_fields))
        if not all(observable_fields):
            return None
        return Narrative(
            hid=hid,
            mechanism_family=family,
            direction=direction,
            conditions=[str(c) for c in conditions],
            decay=decay,
            economic_logic=str(obj.get("economic_logic", "")),
            falsifiable_statement=str(obj.get("falsifiable_statement", "")),
            observable_fields=observable_fields,
        )

    def _record_trial(self, hid: str, policy_result: ResearchPolicyResult,
                      narrative: Narrative) -> None:
        """以 PROPOSED 层级记账：留 proposed 痕迹但不计入 N（与流程一致）。"""
        if self.gov is None:
            return
        try:
            from qledger.trial_counter import ScreeningLevel
            self.gov.record_trial(
                batch_id=policy_result.policy_hash[:12] or "policy",
                hid=hid,
                net_sharpe=0.0,
                n_obs=0,
                screening_level=ScreeningLevel.PROPOSED,
                narrative_hash=narrative.content_hash(),
                policy_hash=policy_result.policy_hash,
                consume_backtest=False,
            )
        except Exception:
            # 记账失败不能阻断叙事生成；事件流里仍有 narrative_proposed。
            pass

    def _record_rejected(self, hid: str, family: str,
                         policy_result: ResearchPolicyResult, raw: str,
                         gate_result: Optional[NarrativeGateResult] = None) -> None:
        self.event_log.append(flow_events.NARRATIVE_PROPOSED, {
            "hid": hid,
            "family": family,
            "passed": False,
            "reason": (gate_result.failure_trace.message
                       if gate_result and gate_result.failure_trace
                       else "LLM 输出解析失败"),
            "raw": raw[:200],
            "policy_hash": policy_result.policy_hash,
        })
