"""v5.7 E2/E3 验收断言（可失败）：Learnings 五重治理 + 可评估性闭环。

断言 3：容量超限触发 learnings_archived，被淘汰项可复活（learnings_revived）。
断言 4：scope 过滤——regime 不匹配不出现在 prompt；匹配带显式标注。
断言 5：冲突拦截——互斥经验入人工清算队列，不自动转正，人工清算后放行。
断言 6：无 eval_anchor 的 Skill 开启进化被拒（EVOLUTION_ANCHOR_REJECTED）。
断言 7：转正后黄金用例指标下降 → 自动撤回（BASELINE_REGRESSION_RETRACTED）。
断言 8：Learnings 转正一期 FDR 分母 +1，counted_in_n 由 trial_counter 派生。

每条断言均带负向对照——构造违规输入 → 确定性失败 + 审计事件。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.skill import (
    ConflictPair, LearningScope, ScopeContext, ScopedLearning,
    assert_no_regression, compare_to_baseline, detect_conflict,
    injectable_text, normalize_scope, scope_allows, select_for_archive,
)
from quant_swarm.core.skill.schema import Skill, SkillMetadata
from quant_swarm.core.skill.registry import SkillRegistry
from quant_swarm.core.skill.spec import SkillSpec, EvalAnchor, LearningsPolicy
from quant_swarm.core.stats import SearchBatchCounter, ScreeningLevel
from quant_swarm.ablation.efficacy_budget import EfficacyBudgetRegistry
from quant_swarm.main_tier.l7_agent_evolution.mde_provider import MdeProvider
from quant_swarm.main_tier.l7_agent_evolution.prompt_gate import PromptGate
from quant_swarm.main_tier.l7_agent_evolution.schema import LearningAction, PromptLearning
from quant_swarm.main_tier.l7_agent_evolution.serialization import SerializationManager
from quant_swarm.main_tier.l7_agent_evolution.skill_state_tracker import SkillStateTracker

SKILLS_ROOT = Path(__file__).resolve().parents[3] / "skills"


def _log(tmp_path):
    return SqliteEventLog(str(tmp_path / "e23_events.jsonl"))


def _registry(log):
    r = SkillRegistry(event_log=log)
    r.register(Skill(
        metadata=SkillMetadata("codegen", "test",
                               metadata={"layer": "evolvable"}),
        body="base",
    ))
    return r


def _gate(log, registry, *, spec_map=None, baseline_evaluator=None,
          trial_counter=None, enforce_anchor=False):
    tracker = SkillStateTracker(log, registry)
    serialization = SerializationManager(log)
    mde = MdeProvider(EfficacyBudgetRegistry(event_log=log))
    return PromptGate(
        log, registry, tracker, serialization, mde,
        spec_by_skill=spec_map, baseline_evaluator=baseline_evaluator,
        trial_counter=trial_counter, enforce_evolution_anchor=enforce_anchor,
    )


def _learning(*, pid="q1:codegen:abc:0", scope="skill_global",
              scope_value="", content="编码时优先检查叙事承诺哈希与表达式一致性以避免漂移。",
              target_skill="codegen"):
    return PromptLearning(
        proposal_id=pid, target_skill=target_skill,
        action=LearningAction.APPEND, content=content,
        justification="基于 ic_drop=0.15 的观测，承诺哈希漂移导致表达式失真，需要优先核查一致性。",
        confidence=0.7, content_hash="abc", batch_id="q1",
        proposed_at="2026-01-01T00:00:00Z",
        referenced_facts={"ic_drop": 0.15},
        scope=scope, scope_value=scope_value,
    )


# ---------------------------------------------------------------------------
# 断言 3：容量上限 + 老化归档 + 复活
# ---------------------------------------------------------------------------
def test_select_for_archive_capacity_fifo():
    entries = [ScopedLearning(f"p{i}", f"content {i}", content_hash=f"h{i}")
               for i in range(5)]
    decisions = select_for_archive(
        entries, max_items=2, decay_window=0, current_round=1)
    archived = [d.proposal_id for d in decisions if d.reason == "capacity_exceeded"]
    assert archived == ["p0", "p1", "p2"]  # FIFO 淘汰最旧
    assert all(d.content_hash for d in decisions)


def test_select_for_archive_decay_and_revive(tmp_path):
    log = _log(tmp_path)
    registry = _registry(log)
    tracker = SkillStateTracker(log, registry)
    for i in range(3):
        log.append("prompt_learning_applied", {
            "proposal_id": f"p{i}", "target_skill": "codegen",
            "content": f"经验内容第 {i} 条用于测试衰减淘汰逻辑。",
            "content_hash": f"h{i}", "scope": "skill_global",
        })
    tracker.rebuild()
    assert len(tracker.get_all_learnings("codegen")) == 3
    # 老化窗口=2，current_round=10，从未命中（last_hit 默认 0）→ 全部淘汰
    written = tracker.enforce_capacity(
        "codegen", max_items=12, decay_window=2, current_round=10)
    assert len(written) == 3
    assert all(d["reason"] == "decayed" for d in written)
    assert len(log.query(flow_events.LEARNINGS_ARCHIVED)) == 3
    assert tracker.get_all_learnings("codegen") == []
    assert len(tracker.get_archived("codegen")) == 3
    # 复活一条 → 回到 active
    assert tracker.revive("codegen", "p1") is True
    assert len(tracker.get_all_learnings("codegen")) == 1
    assert len(log.query(flow_events.LEARNINGS_REVIVED)) == 1
    # 负向对照：复活不存在的条目返回 False，不写事件
    assert tracker.revive("codegen", "pX") is False
    assert len(log.query(flow_events.LEARNINGS_REVIVED)) == 1


# ---------------------------------------------------------------------------
# 断言 4：scope 作用域过滤
# ---------------------------------------------------------------------------
def test_scope_filter_and_annotation():
    bear = ScopedLearning("p1", "震荡窗口收紧阈值更稳健。",
                          scope=LearningScope.REGIME_SCOPED.value,
                          scope_value="bear")
    global_l = ScopedLearning("p2", "通用经验：先核对契约哈希。",
                              scope=LearningScope.SKILL_GLOBAL.value)
    # regime 不匹配 → 不注入
    assert scope_allows(bear, ScopeContext(regime="bull")) is False
    assert injectable_text(bear, ScopeContext(regime="bull")) is None
    # 匹配 → 带显式标注
    text = injectable_text(bear, ScopeContext(regime="bear"))
    assert text is not None and "仅在 bear 验证通过" in text
    assert "震荡窗口" in text
    # skill_global 总是注入，无标注
    assert injectable_text(global_l, ScopeContext(regime="bull")) == global_l.content
    # 非法 scope fail-closed
    bad = ScopedLearning("p3", "x", scope="unknown")
    assert normalize_scope(bad.scope) is None
    assert scope_allows(bad, ScopeContext()) is False


def test_family_scoped_filter():
    fam = ScopedLearning("p1", "动量家族经验。",
                         scope=LearningScope.FAMILY_SCOPED.value,
                         scope_value="momentum")
    assert scope_allows(fam, ScopeContext(family="momentum")) is True
    assert scope_allows(fam, ScopeContext(family="reversal")) is False
    assert "momentum 家族" in injectable_text(fam, ScopeContext(family="momentum"))


def test_tracker_scope_filter_end_to_end(tmp_path):
    log = _log(tmp_path)
    registry = _registry(log)
    tracker = SkillStateTracker(log, registry)
    log.append("prompt_learning_applied", {
        "proposal_id": "bear_p", "target_skill": "codegen",
        "content": "仅在熊市收紧窗口。", "content_hash": "hb",
        "scope": "regime_scoped", "scope_value": "bear",
    })
    log.append("prompt_learning_applied", {
        "proposal_id": "global_p", "target_skill": "codegen",
        "content": "通用经验：核对哈希一致性。", "content_hash": "hg",
        "scope": "skill_global",
    })
    tracker.rebuild()
    # 不启用 scope → 两条都在（向后兼容）
    assert len(tracker.get_active_learnings("codegen")) == 2
    # 启用 scope，bull regime → bear 经验被过滤
    bull = tracker.get_active_learnings("codegen", regime="bull", apply_scope=True)
    assert [pid for pid, _ in bull] == ["global_p"]
    # bear regime → 两条都在，且 bear 带标注
    bear = tracker.get_active_learnings("codegen", regime="bear", apply_scope=True)
    assert len(bear) == 2
    assert any("仅在 bear 验证通过" in c for _, c in bear)


# ---------------------------------------------------------------------------
# 断言 5：冲突检测 + 人工清算队列
# ---------------------------------------------------------------------------
def test_detect_conflict_positive_and_negative():
    new = ScopedLearning("p_new", "建议收紧窗口阈值以降低噪声。")
    existing_opposite = ScopedLearning(
        "p_old", "应当放宽窗口阈值以捕捉更多信号。")
    existing_same = ScopedLearning(
        "p_same", "继续收紧窗口阈值保持稳定。")
    existing_other = ScopedLearning(
        "p_other", "提高杠杆以增加收益。")
    conflict = detect_conflict(new, [existing_same, existing_other])
    assert conflict is None  # 同向 / 不同主题不算冲突
    conflict = detect_conflict(new, [existing_other, existing_opposite])
    assert conflict is not None
    assert conflict.subject == "窗口"
    assert {conflict.new_direction, conflict.existing_direction} == {"收紧", "放宽"}


def test_prompt_gate_rejects_conflict_into_clearance(tmp_path):
    log = _log(tmp_path)
    registry = _registry(log)
    gate = _gate(log, registry)
    tracker = gate._tracker
    # 先注入一条已转正的相反经验
    log.append("prompt_learning_applied", {
        "proposal_id": "p_old", "target_skill": "codegen",
        "content": "应当放宽窗口阈值以捕捉更多信号。",
        "content_hash": "hold", "scope": "skill_global",
    })
    tracker.rebuild()
    conflict_learning = _learning(
        pid="p_new", content="建议收紧窗口阈值以降低噪声并提升信号的稳定性。")
    decision = gate.apply(conflict_learning, {"ic_drop": 0.15})
    assert decision.applied is False
    assert "冲突" in decision.reason
    detected = log.query(flow_events.LEARNING_CONFLICT_DETECTED)
    assert len(detected) == 1
    assert detected[0].payload["new_proposal_id"] == "p_new"
    assert detected[0].payload["queue"] == "manual_clearance"
    assert tracker.in_clearance("codegen", "p_new") is True
    # 负向对照：无冲突的正常提案不被拦截（schema 通过，继续到后续阶段）
    ok = gate.apply(_learning(pid="p_ok"), {"ic_drop": 0.15})
    assert ok.applied is True or "排队" in ok.reason  # 不因冲突被拒
    # 人工清算放行
    assert gate.clear_conflict(
        "p_new", target_skill="codegen", decision="人工判定场景不同",
        cleared_by="human") is True
    assert len(log.query(flow_events.LEARNING_CONFLICT_CLEARED)) == 1
    tracker.rebuild()
    assert tracker.in_clearance("codegen", "p_new") is False
    assert gate.clear_conflict("p_missing", target_skill="codegen",
                               decision="x", cleared_by="human") is False


# ---------------------------------------------------------------------------
# 断言 6：eval_anchor 准入
# ---------------------------------------------------------------------------
def test_evolution_anchor_admission_rejects(tmp_path):
    log = _log(tmp_path)
    registry = _registry(log)
    no_anchor = SkillSpec(skill_id="codegen", version=1,
                          contract_hash="x", eval_anchor=None)
    gate = _gate(log, registry, spec_map={"codegen": no_anchor},
                 enforce_anchor=True)
    decision = gate.apply(_learning(), {"ic_drop": 0.15})
    assert decision.applied is False
    assert "准入" in (decision.schema_reject_reason or "")
    rejects = log.query(flow_events.EVOLUTION_ANCHOR_REJECTED)
    assert len(rejects) == 1
    assert rejects[0].payload["target_skill"] == "codegen"


def test_evolution_anchor_with_anchor_allows(tmp_path):
    log = _log(tmp_path)
    registry = _registry(log)
    with_anchor = SkillSpec(
        skill_id="codegen", version=1, contract_hash="x",
        eval_anchor=EvalAnchor("golden_cases.yaml", ("compile_pass_rate",), "v1@frozen"))
    gate = _gate(log, registry, spec_map={"codegen": with_anchor},
                 enforce_anchor=True)
    decision = gate.apply(_learning(), {"ic_drop": 0.15})
    assert decision.applied is True or "排队" in decision.reason
    assert not log.query(flow_events.EVOLUTION_ANCHOR_REJECTED)


# ---------------------------------------------------------------------------
# 断言 7：基线回归自动撤回
# ---------------------------------------------------------------------------
def test_compare_to_baseline_regression_and_pass():
    spec = SkillSpec(
        skill_id="codegen", eval_anchor=EvalAnchor(
            "golden_cases.yaml", ("compile_pass_rate", "schema_pass_rate"), "v1@frozen"))
    bad = compare_to_baseline(spec, {"compile_pass_rate": 0.5})  # 缺 schema + 低于基线
    assert bad.passed is False
    assert "compile_pass_rate" in bad.regressed
    assert "schema_pass_rate" in bad.regressed
    good = compare_to_baseline(spec, {"compile_pass_rate": 1.0, "schema_pass_rate": 1.0})
    assert good.passed is True
    with pytest.raises(ValueError, match="基线回归"):
        assert_no_regression(spec, {"compile_pass_rate": 0.0, "schema_pass_rate": 1.0})


def test_baseline_regression_retracts_on_promote(tmp_path):
    """转正前 evaluator 报指标下降 → 写撤回事件，不 promote。"""
    log = _log(tmp_path)
    registry = _registry(log)
    spec = SkillSpec(
        skill_id="codegen", eval_anchor=EvalAnchor(
            "golden_cases.yaml", ("compile_pass_rate",), "v1@frozen"))
    # evaluator 恒定返回下降指标
    gate = _gate(log, registry, spec_map={"codegen": spec},
                 baseline_evaluator=lambda skill: {"compile_pass_rate": 0.3})
    # 构造 applied + significant 转正条件：直接调内部基线闸门验证判定
    regressed = gate._baseline_regression_check(
        "codegen", "p1", {"content_hash": "h"})
    assert regressed is True
    gate._retract_baseline("p1", "codegen", "h")
    retracts = log.query(flow_events.BASELINE_REGRESSION_RETRACTED)
    assert len(retracts) == 1
    assert retracts[0].payload["reason"] == "baseline_regression"
    # 同步写标准撤回事件供投影移除
    assert len(log.query("prompt_learning_retracted")) == 1
    # 负向对照：指标不降 → 不回归
    gate2 = _gate(log, registry, spec_map={"codegen": spec},
                  baseline_evaluator=lambda skill: {"compile_pass_rate": 1.0})
    assert gate2._baseline_regression_check("codegen", "p2", {}) is False


# ---------------------------------------------------------------------------
# 断言 8：N 记账由 trial_counter 派生
# ---------------------------------------------------------------------------
def test_counted_in_n_derived_from_trial_counter(tmp_path):
    log = _log(tmp_path)
    registry = _registry(log)
    counter = SearchBatchCounter(event_log=log)
    gate = _gate(log, registry, trial_counter=counter)
    n_before = counter.get_n("l7:codegen")
    #  producer 自报 False 不生效：_derive_counted_in_n 完全由 counter 决定
    counted = gate._derive_counted_in_n("review:abc", "codegen")
    assert counted is True
    assert counter.get_n("l7:codegen") == n_before + 1
    rec = counter.get_records("l7:codegen")[-1]
    assert rec.counted_in_n is True
    assert rec.provenance["learning_review"] is True
    # 负向对照：post_hoc / acceptance 模式由 counter 派生 False（生产者无法自报）

    class StubCounter:
        def record(self, **kwargs):
            class R: counted_in_n = False
            return R()
    stub_gate = _gate(log, registry, trial_counter=StubCounter())
    assert stub_gate._derive_counted_in_n("review:stub", "codegen") is False
