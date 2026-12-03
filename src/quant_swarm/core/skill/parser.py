"""
SKILL.md 解析器（v4.3，对齐 Agent Skills 开放标准）。

关键设计：
1. 严格解析：frontmatter 缺失或格式错误直接抛异常。
2. 不做容错——容错会降低 schema 校验的严格性。
3. 标准字段透传，项目扩展字段放在 metadata 里。
"""
from dataclasses import dataclass
from typing import Any, Dict
import yaml

from quant_swarm.core.skill.schema import Skill, SkillMetadata


class SkillParseError(Exception):
    """Skill 解析错误。"""
    pass


class SkillParser:
    """
    SKILL.md 解析器。

    用法：
        parser = SkillParser()
        skill = parser.parse_file("skills/codegen/SKILL.md")
    """

    def parse_file(self, path: str) -> Skill:
        """从文件解析。"""
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
        return self.parse(raw, skill_dir=path)

    def parse(self, raw: str, skill_dir: str = "") -> Skill:
        """
        解析原始内容。

        格式（标准）：
            ---
            name: codegen
            description: ...
            ---
            # 正文
        """
        if not raw.strip().startswith("---"):
            raise SkillParseError(
                "SKILL.md 必须以 YAML frontmatter (---) 开头")

        parts = raw.split("---", 2)
        if len(parts) < 3:
            raise SkillParseError("frontmatter 格式错误（缺少结束的 ---）")

        yaml_str = parts[1].strip()
        body = parts[2].strip()

        if not yaml_str:
            raise SkillParseError("frontmatter 为空")

        try:
            fm = yaml.safe_load(yaml_str)
        except yaml.YAMLError as e:
            raise SkillParseError(f"YAML 解析失败: {e}")

        if not isinstance(fm, dict):
            raise SkillParseError("frontmatter 必须是字典")

        # 标准必填字段
        if "name" not in fm:
            raise SkillParseError("frontmatter 缺少必填字段: name")
        if "description" not in fm:
            raise SkillParseError("frontmatter 缺少必填字段: description")

        # metadata：标准允许任意键值对，但值必须是字符串
        raw_metadata = fm.get("metadata", {})
        metadata: Dict[str, str] = {}
        if isinstance(raw_metadata, dict):
            for k, v in raw_metadata.items():
                metadata[str(k)] = str(v) if v is not None else ""

        try:
            meta = SkillMetadata(
                name=str(fm["name"]),
                description=str(fm["description"]),
                license=fm.get("license"),
                compatibility=fm.get("compatibility"),
                metadata=metadata,
                allowed_tools=fm.get("allowed-tools"),
            )
        except ValueError as e:
            raise SkillParseError(str(e))

        return Skill(
            metadata=meta,
            body=body,
            raw=raw,
            skill_dir=skill_dir,
        )