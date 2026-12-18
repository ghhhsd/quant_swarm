"""Q127 门控事件 payload JSON 安全（numpy 标量泄漏修复）。

真机候选通过统计/经济/分层/多样性全部前置门后，写 GATE_DECISION 时
ChainVerifier.compute_hash 的 json.dumps 对 numpy 2.x 的 np.bool_ 抛
TypeError（类名显示 "bool"），放行路径直接崩。根因：consistency 的衰减
比较在 numpy 数组上产生 np.bool_，且 GateDecision.to_dict 未做边界归一化。
"""
import json

import numpy as np
import pytest

from qagents.l1_favor import DecayPattern, Direction
from qagents.l1_favor.narrative import Narrative
from qagents.l5_vag.consistency import NarrativeConsistencyChecker
from qagents.l5_vag.result import ConsistencyResult, GateDecision


def _narrative(decay=DecayPattern.PERSISTENT, direction=Direction.LONG):
    return Narrative(
        hid="h1", mechanism_family="momentum", direction=direction,
        conditions=[], decay=decay, economic_logic="",
        falsifiable_statement="",
    )


@pytest.mark.parametrize("decay,ic", [
    (DecayPattern.PERSISTENT, np.array([0.2, 0.2, 0.2, 0.15])),
    (DecayPattern.FAST_DECAY, np.array([0.2, 0.1, 0.05, 0.01])),
    (DecayPattern.REGIME_DEPENDENT, np.array([0.2, -0.15, 0.18, -0.12])),
])
def test_consistency_decay_returns_python_bool(decay, ic):
    checker = NarrativeConsistencyChecker()
    out = checker.check_decay(_narrative(decay=decay), ic)
    assert type(out) is bool


def test_consistency_direction_returns_python_bool_for_numpy_float():
    checker = NarrativeConsistencyChecker()
    out = checker.check_direction(_narrative(), np.float64(0.3))
    assert type(out) is bool and out is True


def test_gate_decision_to_dict_is_json_serializable_with_numpy_values():
    decision = GateDecision(
        admitted=True, fid="h1",
        statistical={"mean_oos_sharpe": np.float64(0.42),
                     "sharpe_sign_stable": np.bool_(True),
                     "fdr_passed": np.bool_(True),
                     "n_trials": np.int64(9)},
        consistency=ConsistencyResult(
            consistent=np.bool_(True), direction_match=np.bool_(True),
            decay_match=np.bool_(True), condition_match=True,
            reasons=[], factor_returns_corr=np.float64(0.1)).to_dict(),
    )
    payload = decision.to_dict()
    dumped = json.dumps(payload)
    back = json.loads(dumped)
    assert back["admitted"] is True
    assert back["statistical"]["sharpe_sign_stable"] is True
    assert back["statistical"]["n_trials"] == 9
    assert back["consistency"]["consistent"] is True


def test_negative_control_raw_numpy_bool_still_breaks_json_dumps():
    """负向对照：未归一化的 np.bool_ 仍会抛 TypeError（证明测试真有判别力）。"""
    with pytest.raises(TypeError):
        json.dumps({"ok": np.bool_(True)})
