"""
Skill 加载器（v4.3，对齐 Agent Skills 开放标准）。

关键设计：
1. 递归扫描 `skills/` 目录下的 SKILL.md。
2. 标准目录结构：`skills/<name>/SKILL.md`。
3. Progressive Disclosure：启动时仅加载元数据，正文按需读取。
"""
from pathlib import Path
from typing import List, Optional

from quant_swarm.core.skill.parser import SkillParser, SkillParseError
from quant_swarm.core.skill.registry import SkillRegistry
from quant_swarm.core.skill.schema import Skill


class SkillLoader:
    """
    Skill 加载器。

    用法：
        loader = SkillLoader("skills/")
        skills = loader.load_all()
    """

    def __init__(self, skills_dir: str,
                 registry: Optional[SkillRegistry] = None):
        self.skills_dir = Path(skills_dir)
        self.parser = SkillParser()
        self.registry = registry

    def load_all(self) -> List[Skill]:
        """递归加载目录下所有 SKILL.md。"""
        if not self.skills_dir.exists():
            return []

        skills: List[Skill] = []
        errors: List[str] = []

        for path in sorted(self.skills_dir.glob("*/SKILL.md")):
            try:
                skill = self.parser.parse_file(str(path))
                skills.append(skill)
                if self.registry is not None:
                    self.registry.register(skill)
            except SkillParseError as e:
                errors.append(f"{path.parent.name}: {e}")

        if errors:
            raise SkillParseError(
                f"加载失败 {len(errors)} 个 Skill: {errors}")

        return skills

    def load_one(self, name: str) -> Optional[Skill]:
        """加载单个 Skill。"""
        path = self.skills_dir / name / "SKILL.md"
        if not path.exists():
            return None
        return self.parser.parse_file(str(path))