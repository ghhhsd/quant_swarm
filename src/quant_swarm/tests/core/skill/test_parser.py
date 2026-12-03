import pytest
from quant_swarm.core.skill import SkillParser, SkillParseError

VALID = """---
name: codegen
description: Test skill. Use when testing.
metadata:
  layer: evolvable
  version: "1.0.0"
---

# Test
"""


def test_parse_valid():
    parser = SkillParser()
    skill = parser.parse(VALID)
    assert skill.metadata.name == "codegen"
    assert skill.metadata.layer == "evolvable"
    assert "# Test" in skill.body


def test_parse_no_frontmatter():
    parser = SkillParser()
    with pytest.raises(SkillParseError):
        parser.parse("# No frontmatter")


def test_parse_invalid_name():
    parser = SkillParser()
    raw = "---\nname: CodeGen\ndescription: d\n---\nbody"
    with pytest.raises(SkillParseError):
        parser.parse(raw)


def test_parse_name_too_long():
    parser = SkillParser()
    raw = f"---\nname: {'a'*65}\ndescription: d\n---\nbody"
    with pytest.raises(SkillParseError):
        parser.parse(raw)


def test_parse_consecutive_hyphens():
    parser = SkillParser()
    raw = "---\nname: pdf--processing\ndescription: d\n---\nbody"
    with pytest.raises(SkillParseError):
        parser.parse(raw)