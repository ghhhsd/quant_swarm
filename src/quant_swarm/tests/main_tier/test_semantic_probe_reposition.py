"""v6.11 异构 LLM 校验器归位：semantic_probe 降为旁路证据，不再一票否决。

覆盖：
1. 角色重分类：semantic_probe → LLM_AGENT（可走 provider）；validator 仍
   INVARIANT_REFEREE（确定性裁判，保留）。
2. LLM 校验结论不驱动 gate：llm_pass=False 时因子门仍可 passed（最终 gate
   由 facts.py 确定性校验 + 因果隔离/方向一致性决定）。
3. 旁路证据落事件流：semantic_probe_verdict / semantic_probe_error 事件。
4. 探针异常不阻断 gate。
"""
import pytest
import numpy as np

from quant_swarm.main_tier.l1_favor import NarrativeGate, Narrative, Direction, DecayPattern
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.core.role_taxonomy import RoleClass, role_class, is_referee
from quant_swarm.core.config import KernelConfig
from quant_swarm.core.event_log import SqliteEventLog


def _make_gov(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=20, triggered_by="test")
    return gov, log


def _make_narrative(hid="h_test", family="momentum",
                    direction=Direction.LONG,
                    decay=DecayPattern.PERSISTENT):
    return Narrative(
        hid=hid, mechanism_family=family,
        direction=direction,
        conditions=["高流动性市场"],
        decay=decay,
        economic_logic="动量延续效应",
        falsifiable_statement="若 OOS 期 IC 不显著为正，则假设被证伪",
    )


# ----------------------------------------------------------------------
# 角色重分类
# ----------------------------------------------------------------------
def test_semantic_probe_is_llm_agent_and_has_provider():
    assert role_class("semantic_probe") == RoleClass.LLM_AGENT
    assert not is_referee("semantic_probe")


def test_validator_remains_invariant_referee():
    # 裁判 validator 保留不动（指 referee_panel 的确定性裁判）
    assert role_class("validator") == RoleClass.INVARIANT_REFEREE
    assert is_referee("validator")




# ----------------------------------------------------------------------
# 一票否决权移除：llm_pass=False 不再阻断 gate
# ----------------------------------------------------------------------
class _FailProbeLLM(StubLLMClient):
    """模拟语义探针输出 verdict=fail（但仍应不阻断 gate）。"""

    def complete(self, prompt, *, role, temperature=0.7,
                 max_tokens=1024, seed=None):
        import json
        from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord
        return LLMCallRecord(
            agent_role=role, model=self.model, temperature=temperature,
            prompt=prompt,
            output=json.dumps({
                "mechanism_valid": False,
                "data_observable": False,
                "counterexamples": ["伪逻辑反例"],
                "verdict": "fail",
                "reason": "机制不成立",
            }, ensure_ascii=False),
            tokens_in=1, tokens_out=1,
        )








