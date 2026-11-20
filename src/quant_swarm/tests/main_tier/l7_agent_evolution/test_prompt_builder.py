"""L2 prompt builder 测试：shadow 副本不进主干。"""
import pytest
from main_tier.l2_agents.prompt_builder import build_prompt, build_shadow_prompt
from core.skill.schema import Skill, SkillMetadata


def _make_skill(name, body, layer="evolvable", shadow_id=None):
    return Skill(
        metadata=SkillMetadata(name=name, layer=layer, version="1.0"),
        body=body, raw="", skill_dir="/tmp", shadow_id=shadow_id,
    )


def test_shadow_excluded_from_main_prompt():
    """shadow 副本不进主干 prompt。"""
    active = _make_skill("codegen", "active body")
    shadow = _make_skill("codegen", "shadow body", shadow_id="s1")
    prompt = build_prompt([active, shadow])
    assert "active body" in prompt
    assert "shadow body" not in prompt


def test_shadow_included_when_requested():
    active = _make_skill("codegen", "active body")
    shadow = _make_skill("codegen", "shadow body", shadow_id="s1")
    prompt = build_prompt([active, shadow], include_shadow=True)
    assert "shadow body" in prompt


def test_shadow_prompt_only_shadow():
    active = _make_skill("codegen", "active body")
    shadow = _make_skill("codegen", "shadow body", shadow_id="s1")
    prompt = build_shadow_prompt([active, shadow])
    assert "shadow body" in prompt
    assert "active body" not in prompt