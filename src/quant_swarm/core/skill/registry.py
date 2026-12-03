"""
Skill 注册表（v4.3，对齐 Agent Skills 开放标准）。

关键设计：
1. 按 name 注册 Skill。
2. 支持按 layer 查询（invariant / evolvable）。
3. 支持注入 learnings（不修改原 Skill）。
4. 注册进事件流（可审计）。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional

from quant_swarm.core.skill.schema import Skill
from quant_swarm.core.skill.validator import SkillValidator, ValidationResult
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import SKILL_REGISTERED

@dataclass
class SkillRegistration:
    """注册记录。"""
    name: str
    layer: str
    version: str
    metadata_hash: str
    full_content_hash: str
    event_hash: str


class SkillRegistry:
    """
    Skill 注册表。

    用法：
        registry = SkillRegistry()
        registry.register(skill)
        skill_with_learnings = registry.get_with_learnings("codegen", "...")
    """

    def __init__(self,
                 event_log: Optional[EventLog] = None,
                 validator: Optional[SkillValidator] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.validator = validator or SkillValidator()
        self._skills: Dict[str, Skill] = {}

    def register(self, skill: Skill) -> SkillRegistration:
        """注册 Skill。

        v5.7 E1：注册事件同时写 contract_hash（剥离 Learnings 的契约哈希），
        作为契约层的审计锚。若目录内存在 spec.yaml，则对账 spec.contract_hash
        与实际契约哈希——不一致即拒绝注册，证明"契约不可被自动改写"。
        """
        result = self.validator.validate(skill)
        if not result.ok:
            raise ValueError(
                f"Skill {skill.metadata.name} 校验失败: {result.errors}"
            )

        # v5.7 E1：契约哈希对账（如果 spec.yaml 存在）。
        # skill.skill_dir 是 SKILL.md 的文件路径，spec.yaml 是其同级文件。
        # 文件缺失时跳过（兼容历史"仅 SKILL.md"目录）；一旦存在，SpecError
        # 直接冒泡——哈希不匹配必须硬失败，不能被吞成"跳过"。
        if skill.skill_dir:
            from pathlib import Path
            from quant_swarm.core.skill.spec import load_spec, verify_contract_hash
            skill_dir_path = Path(skill.skill_dir).parent
            if (skill_dir_path / "spec.yaml").exists():
                spec = load_spec(str(skill_dir_path))
                verify_contract_hash(spec, skill)

        self._skills[skill.metadata.name] = skill

        ev = self.event_log.append(SKILL_REGISTERED, {
            "name": skill.metadata.name,
            "layer": skill.metadata.layer,
            "version": skill.metadata.version,
            "metadata_hash": skill.metadata.content_hash(),
            "contract_hash": skill.contract_hash(),
            "full_content_hash": skill.full_content_hash(),
            "learnings_version": skill.learnings_version,
            "required_tools": list(skill.metadata.required_tools),
        })

        return SkillRegistration(
            name=skill.metadata.name,
            layer=skill.metadata.layer,
            version=skill.metadata.version,
            metadata_hash=skill.metadata.content_hash(),
            full_content_hash=skill.full_content_hash(),
            event_hash=ev.content_hash,
        )

    def get(self, name: str) -> Optional[Skill]:
        return self._skills.get(name)

    def get_with_learnings(self, name: str,
                           learnings: str) -> Optional[Skill]:
        """获取注入 learnings 后的 Skill（不修改原 Skill）。"""
        skill = self.get(name)
        if skill is None:
            return None
        return skill.inject_learnings(learnings)

    def list_by_layer(self, layer: str) -> List[Skill]:
        return [s for s in self._skills.values() if s.metadata.layer == layer]

    def list_all(self) -> List[Skill]:
        return list(self._skills.values())

    def size(self) -> int:
        return len(self._skills)