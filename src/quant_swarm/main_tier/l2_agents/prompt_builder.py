"""L2 Agent prompt 构造：过滤 shadow 副本。

v5.3 P1-1：Skill.inject_learnings(mode="shadow") 返回的 Skill 带 shadow_id，
           这里在构造 prompt 时跳过 shadow 副本，保证影子 Learnings 不进主干。
出处：L7 v3 设计 §7.4 新刀5（canary / shadow-apply）。
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple
import hashlib

from quant_swarm.core.skill.schema import Skill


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


def build_prompt_with_learnings(
    skills: List[Skill],
    learnings_by_skill: Dict[str, List[Tuple[str, str]]],
    include_shadow: bool = False,
) -> Tuple[str, str]:
    """把 L7 active learnings 注入 prompt，返回 (prompt, prompt_hash)。

    - shadow 副本默认仍被过滤，影子 learnings 不进主干；
    - prompt_hash 是注入后正文的 sha256，可被事件流直接断言。
    """
    injected: List[Skill] = []
    for skill in skills:
        if skill is None or (skill.is_shadow() and not include_shadow):
            continue
        learnings = "\n".join(
            content for _, content in learnings_by_skill.get(
                skill.metadata.name, [])
        )
        injected.append(
            skill.inject_learnings(learnings, mode="active")
            if learnings.strip() else skill
        )
    prompt = "\n\n".join(
        f"## {s.metadata.name}\n{s.body}" for s in injected
    )
    return prompt, hashlib.sha256(prompt.encode("utf-8")).hexdigest()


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