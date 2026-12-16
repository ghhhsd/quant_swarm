"""v5.7 E1 验收断言（可失败）：Skill 契约/经验双层分离。

断言 1：契约不可自动改（Reflector 提案 + 直接写文件两条路径都被拒并留痕）
断言 2：双层哈希分离（contract_hash 不随 Learnings 变；spec 对账失败硬拒绝）
断言 10：无隐式互调 + 技能图无环 + 未注册工具装载失败（结构化原因）

每条断言均带负向对照——构造违规输入 → 确定性失败 + 审计事件。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from qledger import events as flow_events
from qledger.event_log import SqliteEventLog
from qagents.skill.contract_guard import ContractGuard, ContractWriteRejected, check_staged_contract_paths
from qagents.skill.graph import SkillGraph, SkillGraphError, assert_no_implicit_skill_calls, check_skill_tools
from qagents.skill.schema import SkillMetadata, Skill
from qagents.skill.parser import SkillParser
from qagents.skill.registry import SkillRegistry
from qagents.skill.spec import SpecError, assert_evolution_allowed, load_golden_cases, load_spec, verify_contract_hash
from qagents.tool.registry import ToolRegistry
from qagents.l2_agents.schema import validate_schema
from qagents.l7_agent_evolution.mde_provider import MdeProvider
from qagents.l7_agent_evolution.prompt_gate import PromptGate
from qagents.l7_agent_evolution.schema import (
    LearningAction, PromptLearning,
)
from qagents.l7_agent_evolution.serialization import SerializationManager
from qagents.l7_agent_evolution.skill_state_tracker import SkillStateTracker
from qkernel.ablation.efficacy_budget import EfficacyBudgetRegistry

SKILLS_ROOT = Path(__file__).resolve().parents[3] / "skills"


def _log(tmp_path):
    return SqliteEventLog(str(tmp_path / "e1_events.jsonl"))


def _learning(*, target_artifact="LEARNINGS.md", target_skill="codegen"):
    return PromptLearning(
        proposal_id="q1:codegen:abc:0", target_skill=target_skill,
        action=LearningAction.APPEND,
        content="编码时优先检查叙事承诺哈希与表达式的一致性以避免漂移。",
        justification="基于 ic_drop=0.15 的观测，过去 30 期承诺哈希漂移导致表达式失真。",
        confidence=0.7, content_hash="abc", batch_id="q1",
        proposed_at="2026-01-01T00:00:00Z",
        referenced_facts={"ic_drop": 0.15},
        target_artifact=target_artifact,
    )


def _gate(log, skill_registry):
    from qagents.l7_agent_evolution.frozen_params import VERIFICATION_PARAMS  # noqa: F401
    tracker = SkillStateTracker(log, skill_registry)
    serialization = SerializationManager(log)
    mde = MdeProvider(EfficacyBudgetRegistry(event_log=log))
    return PromptGate(log, skill_registry, tracker, serialization, mde)


# ---------------------------------------------------------------------------
# 断言 1：契约不可自动改
# ---------------------------------------------------------------------------
def test_contract_guard_rejects_reflector_writing_skill_md(tmp_path):
    log = _log(tmp_path)
    guard = ContractGuard(log)
    with pytest.raises(ContractWriteRejected):
        guard.assert_contract_writable(
            "skills/codegen/SKILL.md", actor="reflector")
    rejects = log.query(flow_events.CONTRACT_WRITE_REJECTED)
    assert len(rejects) == 1
    assert rejects[0].payload["basename"] == "SKILL.md"
    assert rejects[0].payload["actor"] == "reflector"


def test_contract_guard_allows_human_adr_only(tmp_path):
    log = _log(tmp_path)
    guard = ContractGuard(log)
    # 负向对照：无 adr_ref 的人工也不放行
    with pytest.raises(ContractWriteRejected):
        guard.assert_contract_writable("spec.yaml", actor="human_adr", adr_ref="")
    # 正向：人工 + ADR 放行
    guard.assert_contract_writable(
        "spec.yaml", actor="human_adr", adr_ref="ADR-007")
    # Learnings 层永远放行
    guard.assert_contract_writable("LEARNINGS.md", actor="reflector")
    assert len(log.query(flow_events.CONTRACT_WRITE_REJECTED)) == 1


def test_prompt_gate_rejects_proposal_targeting_contract(tmp_path):
    """Reflector 提案把作用面指到 SKILL.md → Gate 第一层就拒并留痕。"""
    log = _log(tmp_path)
    registry = SkillRegistry(event_log=log)
    registry.register(Skill(
        metadata=SkillMetadata("codegen", "test", metadata={"layer": "evolvable"}),
        body="base",
    ))
    gate = _gate(log, registry)
    decision = gate.apply(_learning(target_artifact="SKILL.md"), {"ic_drop": 0.15})
    assert decision.applied is False
    assert "契约红线" in (decision.schema_reject_reason or "")
    assert len(log.query(flow_events.CONTRACT_WRITE_REJECTED)) == 1
    assert not log.query("prompt_learning_applied")


def test_staged_contract_paths_require_adr():
    flagged = check_staged_contract_paths(
        ["skills/codegen/SKILL.md", "skills/codegen/LEARNINGS.md"])
    assert flagged == ["skills/codegen/SKILL.md"]
    ok = check_staged_contract_paths(
        ["skills/codegen/spec.yaml"], allowed_adr_refs=["ADR-007"])
    assert ok == []


# ---------------------------------------------------------------------------
# 断言 2：双层哈希分离
# ---------------------------------------------------------------------------
def test_contract_hash_unchanged_after_learnings_injection():
    skill = SkillParser().parse_file(str(SKILLS_ROOT / "codegen" / "SKILL.md"))
    before_contract = skill.contract_hash()
    before_full = skill.full_content_hash()
    injected = skill.inject_learnings("一条经验：先查承诺哈希再编码。")

    assert injected.contract_hash() == before_contract, "契约哈希不得随 Learnings 变化"
    assert injected.full_content_hash() != before_full, "完整哈希应反映 Learnings"
    assert skill.contract_hash() == before_contract, "原实例不可被改动"
    assert injected.learnings_version == skill.learnings_version + 1
    assert skill.learnings_version == 0


def test_real_skill_specs_match_contract_hash():
    parser = SkillParser()
    for d in sorted(SKILLS_ROOT.iterdir()):
        if not d.is_dir():
            continue
        skill = parser.parse_file(str(d / "SKILL.md"))
        spec = load_spec(str(d))
        verify_contract_hash(spec, skill)  # 不匹配会抛 SpecError
        cases = load_golden_cases(str(d))
        assert cases and all(c.assertions for c in cases)


def test_tampered_spec_hash_is_rejected(tmp_path):
    """负向对照：改 spec.contract_hash → 注册硬失败。"""
    d = tmp_path / "codegen"
    d.mkdir()
    (d / "SKILL.md").write_text(
        "---\nname: codegen\ndescription: test\n"
        "metadata:\n  layer: evolvable\n---\n# body\n", encoding="utf-8")
    (d / "spec.yaml").write_text(
        "skill_id: codegen\nversion: 1\ncontract_hash: deadbeef\n"
        "eval_anchor:\n  golden_cases: golden_cases.yaml\n"
        "  metrics: [compile_pass_rate]\n  baseline: v1\n", encoding="utf-8")
    skill = SkillParser().parse_file(str(d / "SKILL.md"))
    with pytest.raises(SpecError, match="契约哈希不匹配"):
        SkillRegistry(event_log=_log(tmp_path)).register(skill)


def test_evolution_anchor_gate(tmp_path):
    """无可用 eval_anchor 的 invariant 裁判不得进化。"""
    validator_spec = load_spec(str(SKILLS_ROOT / "validator"))
    with pytest.raises(SpecError, match="禁止开启"):
        assert_evolution_allowed(validator_spec)
    # 正向：codegen 有完整锚点
    assert_evolution_allowed(load_spec(str(SKILLS_ROOT / "codegen")))


# ---------------------------------------------------------------------------
# 断言 10：技能图无环 / 无隐式互调 / 工具白名单
# ---------------------------------------------------------------------------
def test_skill_graph_rejects_cycle(tmp_path):
    log = _log(tmp_path)
    g = SkillGraph(log)
    g.add_edge("a", "b")
    g.add_edge("b", "a")
    with pytest.raises(SkillGraphError, match="环"):
        g.assert_acyclic()
    assert len(log.query(flow_events.SKILL_GRAPH_CYCLE_REJECTED)) == 1


def test_skill_graph_allows_dag(tmp_path):
    g = SkillGraph(_log(tmp_path))
    g.add_edge("narrator", "analyst-technical")
    g.add_edge("narrator", "analyst-fundamental")
    g.add_edge("analyst-technical", "debate-bull")
    g.assert_acyclic()  # 无环不抛
    assert g.find_cycle() is None


def test_implicit_skill_call_detected():
    bad = Skill(SkillMetadata("x", "d"), body="先 invoke_skill('y') 再编码。")
    with pytest.raises(SkillGraphError, match="隐式互调"):
        assert_no_implicit_skill_calls(bad)
    good = SkillParser().parse_file(str(SKILLS_ROOT / "codegen" / "SKILL.md"))
    assert_no_implicit_skill_calls(good)  # 生产 skill 无此痕迹


def test_unregistered_tool_load_fails_structured(tmp_path):
    log = _log(tmp_path)
    skill = SkillParser().parse_file(str(SKILLS_ROOT / "codegen" / "SKILL.md"))
    failures = check_skill_tools(skill, ToolRegistry(event_log=log), event_log=log)
    assert failures, "空注册表 → codegen 的工具应全部未注册"
    assert all(f.skill == "codegen" and f.tool and f.reason for f in failures)
    assert len(log.query(flow_events.SKILL_TOOL_UNREGISTERED)) == len(failures)

    # 正向对照：注册全部工具后零失败
    full = ToolRegistry(event_log=log)
    for tool in skill.metadata.required_tools:
        from qagents.tool.contract import ToolContract, ToolPermission
        full.register(ToolContract(
            name=tool, description="t", input_schema={}, output_schema={},
            permission=ToolPermission.EXECUTE, handler=lambda: None,
        ))
    assert check_skill_tools(skill, full, event_log=log) == []
