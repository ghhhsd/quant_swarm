"""批次七：双入口汇流验收。"""
from types import SimpleNamespace

from qledger.event_log import SqliteEventLog
from qledger.intake.budget import BudgetSplit
from qledger.intake.narrative_intake import NarrativeIntake, UserNarrativeIntake, UserNarrativeRequest, token_jaccard
from qledger.intake.schema import NarrativeMode, NarrativeRecord, NarrativeSource, Provenance
from qagents.l1_favor.narrative import (
    DecayPattern, Direction, Narrative,
)


def _agent_record(idx: int) -> NarrativeRecord:
    narrative = Narrative(
        hid=f"agent_{idx}", mechanism_family="value",
        direction=Direction.NEUTRAL, conditions=[f"cond_{idx}"],
        decay=DecayPattern.PERSISTENT,
        economic_logic=f"第{idx}条自主探索叙事关注估值与成交量之间的关系",
        falsifiable_statement=f"第{idx}条叙事样本外 IC 不显著则证伪",
    )
    return NarrativeRecord(
        narrative=narrative,
        commitment=SimpleNamespace(hash=narrative.content_hash()),
        narrative_hash=narrative.content_hash(),
        provenance=Provenance(
            source=NarrativeSource.AGENT_AUTONOMOUS,
            author="narrator", ts=float(idx), mode=NarrativeMode.PRODUCTION,
        ),
        family="value",
    )


class _FakeExplorer:
    def run(self, policy_result, batch_id, mode=NarrativeMode.PRODUCTION):
        return [_agent_record(i) for i in range(5)]


def test_user_narrative_has_provenance_and_respects_quota():
    log = SqliteEventLog(":memory:")
    user = UserNarrativeIntake(event_log=log)
    intake = NarrativeIntake(
        event_log=log, user_intake=user, explorer=None)
    allocation = BudgetSplit().allocate(5)
    requests = [
        UserNarrativeRequest(
            text=f"用户叙事{idx}：动量在成交量放大后具有延续性",
            author="analyst", family="momentum", ts=100.0 + idx,
        )
        for idx in range(3)
    ]
    records = intake.collect(
        SimpleNamespace(policy_hash="p1", round_idx=1),
        allocation, "b1", user_narratives=requests,
    )
    assert len(records) == 2
    assert all(r.provenance.source == NarrativeSource.USER_DIRECTED
               for r in records)
    assert all(r.provenance.author == "analyst" for r in records)
    accepted = log.query("narrative_intake_accepted")
    assert len(accepted) == 2
    rejected = log.query("narrative_intake_rejected")
    assert any(e.payload["reason"] == "user_quota_exceeded" for e in rejected)
    proposed = log.query("narrative_proposed")
    assert len(proposed) == 2


def test_dual_entry_merge_marks_epsilon_overflow():
    log = SqliteEventLog(":memory:")
    intake = NarrativeIntake(
        event_log=log,
        user_intake=UserNarrativeIntake(event_log=log),
        explorer=_FakeExplorer(),
    )
    records = intake.collect(
        SimpleNamespace(policy_hash="p2", round_idx=2),
        BudgetSplit().allocate(5), "b2",
        user_narratives=[UserNarrativeRequest(
            text="用户叙事：均线突破后动量效应可能延续",
            author="analyst", family="momentum", ts=200.0,
        )],
    )
    assert len(records) == 5
    sources = [r.provenance.source.value for r in records]
    assert sources.count("user_directed") == 1
    # 用户未用满的额度回流给自主通道；epsilon 至少占满分配份额。
    assert sources.count("agent_autonomous") >= 2
    assert sources.count("epsilon_explore") >= 1
    # 下游叙事载体完全统一，禁止 source 分支。
    assert all(hasattr(r.narrative, "hid") and r.commitment for r in records)


def test_token_jaccard_detects_near_duplicate():
    assert token_jaccard("动量 在 成交量 放大 后 延续", "动量 在 成交量 放大 后 延续") == 1.0
    assert token_jaccard("动量因子", "价值因子") < 0.85
