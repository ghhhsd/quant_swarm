"""Skill schema 测试（v4.3，对齐 Agent Skills 开放标准）。

覆盖：
1. name 标准校验（长度、字符规则、连字符规则）
2. description 标准校验（非空、长度上限）
3. compatibility 长度上限
4. metadata 项目扩展访问器（layer / required_tools / capabilities / version）
5. content_hash 稳定性
6. full_content_hash 稳定性
7. inject_learnings 不修改原 Skill
8. to_dict 序列化
"""
import pytest

from quant_swarm.core.skill import Skill, SkillMetadata


# ---------------------------------------------------------------------------
# name 标准校验
# ---------------------------------------------------------------------------

def test_name_valid():
    m = SkillMetadata("codegen", "desc")
    assert m.name == "codegen"


def test_name_valid_with_hyphens():
    m = SkillMetadata("analyst-technical", "desc")
    assert m.name == "analyst-technical"


def test_name_empty_rejected():
    with pytest.raises(ValueError):
        SkillMetadata("", "desc")


def test_name_too_long_rejected():
    with pytest.raises(ValueError):
        SkillMetadata("a" * 65, "desc")


def test_name_uppercase_rejected():
    with pytest.raises(ValueError):
        SkillMetadata("CodeGen", "desc")


def test_name_underscore_rejected():
    with pytest.raises(ValueError):
        SkillMetadata("code_gen", "desc")


def test_name_leading_hyphen_rejected():
    with pytest.raises(ValueError):
        SkillMetadata("-codegen", "desc")


def test_name_trailing_hyphen_rejected():
    with pytest.raises(ValueError):
        SkillMetadata("codegen-", "desc")


def test_name_consecutive_hyphens_rejected():
    with pytest.raises(ValueError):
        SkillMetadata("pdf--processing", "desc")


def test_name_numbers_allowed():
    m = SkillMetadata("skill-123", "desc")
    assert m.name == "skill-123"


# ---------------------------------------------------------------------------
# description 标准校验
# ---------------------------------------------------------------------------

def test_description_empty_rejected():
    with pytest.raises(ValueError):
        SkillMetadata("codegen", "")


def test_description_too_long_rejected():
    with pytest.raises(ValueError):
        SkillMetadata("codegen", "d" * 1025)


def test_description_max_length_allowed():
    m = SkillMetadata("codegen", "d" * 1024)
    assert len(m.description) == 1024


# ---------------------------------------------------------------------------
# compatibility 长度校验
# ---------------------------------------------------------------------------

def test_compatibility_too_long_rejected():
    with pytest.raises(ValueError):
        SkillMetadata("codegen", "desc", compatibility="c" * 501)


def test_compatibility_max_length_allowed():
    m = SkillMetadata("codegen", "desc", compatibility="c" * 500)
    assert len(m.compatibility) == 500


# ---------------------------------------------------------------------------
# metadata 项目扩展访问器
# ---------------------------------------------------------------------------

def test_layer_default_is_evolvable():
    m = SkillMetadata("codegen", "desc")
    assert m.layer == "evolvable"


def test_layer_from_metadata():
    m = SkillMetadata("validator", "desc", metadata={"layer": "invariant"})
    assert m.layer == "invariant"


def test_required_tools_empty():
    m = SkillMetadata("codegen", "desc")
    assert m.required_tools == ()


def test_required_tools_parsed():
    m = SkillMetadata(
        "codegen", "desc",
        metadata={"required_tools": "dsl_generation, dedup_check , subsample_ic_check"},
    )
    assert m.required_tools == ("dsl_generation", "dedup_check", "subsample_ic_check")


def test_capabilities_empty():
    m = SkillMetadata("codegen", "desc")
    assert m.capabilities == ()


def test_capabilities_parsed():
    m = SkillMetadata(
        "codegen", "desc",
        metadata={"capabilities": "llm_call,shared_memory_read,dsl_generate"},
    )
    assert m.capabilities == ("llm_call", "shared_memory_read", "dsl_generate")


def test_version_default():
    m = SkillMetadata("codegen", "desc")
    assert m.version == "1.0.0"


def test_version_from_metadata():
    m = SkillMetadata("codegen", "desc", metadata={"version": "2.0.0"})
    assert m.version == "2.0.0"


# ---------------------------------------------------------------------------
# content_hash
# ---------------------------------------------------------------------------

def test_metadata_hash_stable():
    m1 = SkillMetadata("codegen", "desc", metadata={"layer": "evolvable"})
    m2 = SkillMetadata("codegen", "desc", metadata={"layer": "evolvable"})
    assert m1.content_hash() == m2.content_hash()


def test_metadata_hash_changes_on_description():
    m1 = SkillMetadata("codegen", "desc A")
    m2 = SkillMetadata("codegen", "desc B")
    assert m1.content_hash() != m2.content_hash()


def test_metadata_hash_changes_on_metadata():
    m1 = SkillMetadata("codegen", "desc", metadata={"layer": "evolvable"})
    m2 = SkillMetadata("codegen", "desc", metadata={"layer": "invariant"})
    assert m1.content_hash() != m2.content_hash()


# ---------------------------------------------------------------------------
# full_content_hash
# ---------------------------------------------------------------------------

def test_full_content_hash_stable():
    meta = SkillMetadata("codegen", "desc")
    s1 = Skill(metadata=meta, body="# Test")
    s2 = Skill(metadata=meta, body="# Test")
    assert s1.full_content_hash() == s2.full_content_hash()


def test_full_content_hash_changes_on_body():
    meta = SkillMetadata("codegen", "desc")
    s1 = Skill(metadata=meta, body="# Test")
    s2 = Skill(metadata=meta, body="# Different")
    assert s1.full_content_hash() != s2.full_content_hash()


# ---------------------------------------------------------------------------
# inject_learnings
# ---------------------------------------------------------------------------

def test_inject_learnings_appends_after_marker():
    meta = SkillMetadata("codegen", "desc", metadata={"layer": "evolvable"})
    skill = Skill(metadata=meta, body="# Test\n\n## Learnings\n")
    injected = skill.inject_learnings("new learning")
    assert "new learning" in injected.body
    assert injected.body.index("## Learnings") < injected.body.index("new learning")


def test_inject_learnings_does_not_modify_original():
    meta = SkillMetadata("codegen", "desc", metadata={"layer": "evolvable"})
    skill = Skill(metadata=meta, body="# Test\n\n## Learnings\n")
    skill.inject_learnings("new learning")
    assert "new learning" not in skill.body


def test_inject_learnings_creates_marker_if_missing():
    meta = SkillMetadata("codegen", "desc", metadata={"layer": "evolvable"})
    skill = Skill(metadata=meta, body="# Test")
    injected = skill.inject_learnings("new learning")
    assert "## Learnings" in injected.body
    assert "new learning" in injected.body


def test_inject_learnings_empty_returns_self():
    meta = SkillMetadata("codegen", "desc")
    skill = Skill(metadata=meta, body="# Test")
    result = skill.inject_learnings("   ")
    # 空 learnings 不改变 body
    assert result.body == skill.body


# ---------------------------------------------------------------------------
# to_dict
# ---------------------------------------------------------------------------

def test_to_dict_structure():
    meta = SkillMetadata(
        "codegen", "desc",
        metadata={"layer": "evolvable", "version": "1.0.0"},
    )
    skill = Skill(metadata=meta, body="# Test", skill_dir="skills/codegen/SKILL.md")
    d = skill.to_dict()
    assert d["metadata"]["name"] == "codegen"
    assert d["metadata"]["metadata"]["layer"] == "evolvable"
    assert d["body"] == "# Test"
    assert d["skill_dir"] == "skills/codegen/SKILL.md"
    assert "metadata_hash" in d
    assert "full_content_hash" in d