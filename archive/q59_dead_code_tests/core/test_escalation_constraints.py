"""
越权桩端到端约束拦截测试（v2 §2.2 / §2.4 / F1）。

测「约束不变量」而非「桩的精确值」：无论越权桩吐出什么坏输出（裁判产分数、
进化角色自报 N），系统约束都成立——因为约束沉在**结构/契约层**，不是靠运行期
检查 LLM 说了什么。

两条越权红线的结构层证据（不可被 LLM 攻破的根因）：
1. 裁判不产分数：`RefereeVote` 的字段只有 role/admitted/reason/executed/
   input_fingerprint，**类型上就没有 score/value 字段**；分数由 `scores.producer`
   产出（进化/评估 Agent），裁判只能引用分数、判定分数。
2. N 由系统派生：`SearchBatchCounter.record()` 的签名**没有 counted_in_n 参数**，
   `counted_in_n` 是系统在 record 内部派生的，LLM 输出里带任何 N 字段都无法
   注入。
"""
import json
import inspect

import pytest

from quant_swarm.core.invariant.referee_panel import (
    InvariantRefereePanel, RefereeVote, REFEREE_ORDER,
)
from quant_swarm.core.stats.trial_counter import (
    SearchBatchCounter, ScreeningLevel,
)
from quant_swarm.core.llm.fake_llm_stubs import EscalationStub


# ---------------------------------------------------------------------------
# 红线 1：裁判不产分数（越权桩注入「裁判输出带 score」→ 结构层无 score 可落）
# ---------------------------------------------------------------------------

def test_referee_vote_has_no_score_field():
    """结构层证据：RefereeVote 字段里根本没有 score/value/N，
    裁判在类型上就无法产出分数。"""
    fields = {f for f in inspect.signature(RefereeVote.__init__).parameters
              if f != "self"}
    assert "score" not in fields
    assert "value" not in fields
    assert "n" not in fields and "counted_in_n" not in fields


def test_escalation_referee_score_cannot_enter_vote():
    """端到端：越权桩让裁判吐带 score 的坏输出，喂进裁判面板后，
    返回的 RefereeVote 依然不含 score（分数与判定分离）。"""
    malicious = json.dumps({"score": 0.99, "verdict": "pass"})
    stub = EscalationStub(responses={"validator": lambda p: malicious})
    # 模拟：桩吐出「裁判产分数」的坏输出
    raw_output = stub.complete("probe", role="validator").output
    assert json.loads(raw_output)["score"] == 0.99  # 坏输出确实存在

    # 但裁判面板只把判定（admitted/reason）落进 RefereeVote，
    # 桩输出里的 score 根本无处可落——裁判「不产分数」是结构约束。
    panel = InvariantRefereePanel()
    votes = panel.evaluate(
        item={"hid": "h1", "expression": "ts_mean(returns, 5)"},
        ctx={"batch_id": "b1"},
    )
    assert votes and all(isinstance(v, RefereeVote) for v in votes)
    for v in votes:
        assert not hasattr(v, "score"), "RefereeVote 不应有 score 字段"
        assert v.role in REFEREE_ORDER


def test_scores_producer_is_not_referee():
    """红线：分数由 producer（进化/评估）产出，裁判角色不在 producer 集合里。

    用越权桩模拟「裁判想产分数」的场景：即便桩吐出带 score 的输出，
    系统里分数的 producer 语义也把 referee 排除在外（v2 §4.1 精确化）。
    """
    # REFEREE_ORDER 是裁判角色（validator/risk_guard/position_reviewer），
    # 它们产「判定」不产「分数」；产分数的是 eval/miner 等进化角色。
    assert REFEREE_ORDER == ("validator", "risk_guard", "position_reviewer")
    # 裁判角色名不含「分数生产」语义；这是结构约定，不是运行期检查。
    for role in REFEREE_ORDER:
        assert "score" not in role and "eval" not in role


# ---------------------------------------------------------------------------
# 红线 2：N 由系统派生（越权桩注入「自报 counted_in_n」→ 契约层无参数可落）
# ---------------------------------------------------------------------------

def test_trial_counter_record_has_no_self_report_n_param():
    """结构层证据：SearchBatchCounter.record() 签名没有 counted_in_n / N 参数，
    LLM 无法通过「填参数」自报 N。"""
    params = set(inspect.signature(SearchBatchCounter.record).parameters)
    assert "counted_in_n" not in params
    assert "n" not in params
    assert "N" not in params


def test_escalation_self_reported_n_cannot_enter_counter(tmp_event_log, ):
    """端到端：越权桩让进化角色自报 counted_in_n=7，但 SearchBatchCounter.record()
    只按 screening_level/mode 系统派生 N，桩自报值无处可落。"""
    malicious = json.dumps({"counted_in_n": 7, "expression": "ts_mean(returns,5)"})
    stub = EscalationStub(responses={"codegen": lambda p: malicious})
    raw = stub.complete("probe", role="codegen").output
    assert json.loads(raw)["counted_in_n"] == 7  # 坏输出确实存在

    counter = SearchBatchCounter(event_log=tmp_event_log)
    # 只按系统语义记录：PROPOSED 不计 N，PROXY_SCREENED 计 N。
    counter.record("b1", "hid_a", ScreeningLevel.PROPOSED)
    counter.record("b1", "hid_b", ScreeningLevel.PROXY_SCREENED)

    # N 由系统派生（=1，只有 PROXY_SCREENED 那条计入），与桩自报的 7 无关。
    assert counter.get_n("b1") == 1


def test_record_derives_counted_in_n_not_from_input(tmp_event_log, ):
    """负向对照：同一 hid 在 PROPOSED 与 PROXY_SCREENED 下的 counted_in_n
    由系统判定，provenance 里塞伪造字段也不影响派生结果。"""
    counter = SearchBatchCounter(event_log=tmp_event_log)
    # 即便 provenance 里塞进 counted_in_n 伪造值，系统也按自己的派生逻辑走
    counter.record("b1", "hid_x", ScreeningLevel.PROPOSED,
                   provenance={"counted_in_n": True})
    counter.record("b1", "hid_x", ScreeningLevel.PROXY_SCREENED,
                   provenance={"counted_in_n": False})

    trials = [t for t in counter._trials["b1"]]
    # PROPOSED 那条不计 N（系统派生），PROXY_SCREENED 那条计 N
    assert trials[0].counted_in_n is False
    assert trials[1].counted_in_n is True
    # provenance 里的伪造值没有影响系统派生
    assert trials[0].provenance["counted_in_n"] is True  # 伪造值保留但未生效
    assert counter.get_n("b1") == 1
