"""L7 测试公共 fixture（真实 EventLog，不再用 FakeLog 掩盖接口差异）。"""
import pytest

from quant_swarm.ablation.efficacy_budget import EfficacyBudgetRegistry
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.skill.schema import Skill, SkillMetadata
from quant_swarm.core.skill.registry import SkillRegistry
from quant_swarm.main_tier.l7_agent_evolution.mde_provider import MdeProvider
from quant_swarm.main_tier.l7_agent_evolution.prompt_gate import PromptGate
from quant_swarm.main_tier.l7_agent_evolution.serialization import SerializationManager
from quant_swarm.main_tier.l7_agent_evolution.skill_state_tracker import SkillStateTracker


@pytest.fixture
def log(tmp_path):
    return SqliteEventLog(str(tmp_path / "l7_events.jsonl"))


@pytest.fixture
def skill_registry(log):
    registry = SkillRegistry(event_log=log)
    skill = Skill(
        metadata=SkillMetadata(
            name="codegen", description="test codegen skill",
            metadata={"layer": "evolvable", "version": "1.0"},
        ),
        body="base body",
    )
    registry.register(skill)
    return registry


@pytest.fixture
def performance_facts():
    return {"ic_drop": 0.15}


@pytest.fixture
def gate(log, skill_registry):
    tracker = SkillStateTracker(log, skill_registry)
    serialization = SerializationManager(log)
    mde_provider = MdeProvider(EfficacyBudgetRegistry(event_log=log))
    return PromptGate(log, skill_registry, tracker, serialization, mde_provider)
