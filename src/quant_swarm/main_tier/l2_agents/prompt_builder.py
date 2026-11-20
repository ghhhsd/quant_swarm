"""L2 Agent prompt 构造：过滤 shadow 副本。

v5.3 P1-1：Skill.inject_learnings(mode="shadow") 返回的 Skill 带 shadow_id，
           这里在构造 prompt 时跳过 shadow 副本，保证影子 Learnings 不进主干。
出处：L7 v3 设计 §7.4 新刀5（canary / shadow-apply）。
"""
from __future__ import annotations

from typing import List, Optional

from core.skill.schema import Skill


def build_prompt(skills: List[Skill], include_shadow: bool = False) -> str:
    """把 Skill 列表拼成 prompt。

    include_shadow=False（默认）：跳过 shadow 副本（影子 Learnings 不进主干）。
    include_shadow=True：仅用于影子链路（调试 / 影子评估）。
    """
    parts: List[str] = []
    for skill in skills:
        if skill is None:
            continue
        if skill.is_shadow() and not include_shadow:
            continue
        parts.append(f"## {skill.metadata.name}\n{skill.body}")
    return "\n\n".join(parts)


def build_shadow_prompt(skills: List[Skill]) -> str:
    """影子链路专用：包含 shadow 副本，但不含 active 副本。"""
    parts: List[str] = []
    for skill in skills:
        if skill is None:
            continue
        if not skill.is_shadow():
            continue
        parts.append(f"## {skill.metadata.name}\n{skill.body}")
    return "\n\n".join(parts)