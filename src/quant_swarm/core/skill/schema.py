"""Skill 数据结构（v4.3，严格对齐 Agent Skills 开放标准）。

标准来源：https://agentskills.io/specification

Frontmatter 必填：name + description。
Frontmatter 可选：license / compatibility / metadata / allowed-tools。
项目扩展字段（layer / required_tools / capabilities / version）放在 metadata 里，
不新增顶层字段，保证与标准客户端兼容。

v5.3 修正：
- inject_learnings(mode="shadow") 时，shadow_id 必须传给新 Skill 实例。
- 原版 bug：shadow_id 算出来但没传给 Skill()，导致 is_shadow() 恒 False。
"""
from dataclasses import dataclass, field
from typing import Dict, Tuple, Optional, Any
import hashlib
import json
import re
import uuid

# 标准 name 规则：小写字母/数字/连字符，不能以连字符开头/结尾，不能有连续连字符
_NAME_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

# v5.7 E1：Learnings 段的正文标记。契约哈希必须排除该段之后的全部内容，
# 否则 Learnings 一变，契约哈希跟着变——进化就等于改契约，违反红线。
_LEARNINGS_MARKER = "## Learnings"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SkillMetadata:
    """
    Skill 元数据（YAML frontmatter）。

    标准字段：
    - name：唯一标识，必须与父目录名一致
    - description：说明"做什么"和"何时用"
    - license：许可证（可选）
    - compatibility：环境要求（可选）
    - metadata：任意键值对（可选，用于项目扩展）

    项目扩展（放在 metadata 里，不新增顶层字段）：
    - layer：invariant / evolvable（本项目约定）
    - required_tools：依赖的 Tool 名称（本项目约定）
    - capabilities：Agent 能力矩阵（本项目约定）
    - version：版本号（本项目约定）
    """
    name: str
    description: str
    license: Optional[str] = None
    compatibility: Optional[str] = None
    metadata: Dict[str, str] = field(default_factory=dict)
    allowed_tools: Optional[str] = None

    def __post_init__(self):
        # 标准校验：name
        if not self.name:
            raise ValueError("name 不能为空")
        if len(self.name) > 64:
            raise ValueError(f"name 不能超过 64 字符，实际 {len(self.name)}")
        if not _NAME_PATTERN.match(self.name):
            raise ValueError(
                f"name 必须是小写字母/数字/连字符，不能以连字符开头/结尾，"
                f"不能有连续连字符，实际 {self.name}"
            )
        # 标准校验：description
        if not self.description:
            raise ValueError("description 不能为空")
        if len(self.description) > 1024:
            raise ValueError(
                f"description 不能超过 1024 字符，实际 {len(self.description)}"
            )
        # 标准校验：compatibility
        if self.compatibility and len(self.compatibility) > 500:
            raise ValueError(
                f"compatibility 不能超过 500 字符，实际 {len(self.compatibility)}"
            )

    # ---- 项目扩展访问器（从 metadata 读，不新增顶层字段）---------------
    @property
    def layer(self) -> str:
        return self.metadata.get("layer", "evolvable")

    @property
    def required_tools(self) -> Tuple[str, ...]:
        raw = self.metadata.get("required_tools", "")
        return tuple(t.strip() for t in raw.split(",") if t.strip())

    @property
    def capabilities(self) -> Tuple[str, ...]:
        raw = self.metadata.get("capabilities", "")
        return tuple(c.strip() for c in raw.split(",") if c.strip())

    @property
    def version(self) -> str:
        return self.metadata.get("version", "1.0.0")

    def content_hash(self) -> str:
        """元数据哈希。"""
        payload = {
            "name": self.name,
            "description": self.description,
            "license": self.license,
            "compatibility": self.compatibility,
            "metadata": self.metadata,
            "allowed_tools": self.allowed_tools,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()


@dataclass(frozen=True)
class Skill:
    """
    Skill（行为规范）。

    - metadata：元数据（frontmatter）
    - body：正文（Markdown）
    - raw：原始内容（审计用）
    - skill_dir：Skill 目录路径

    v5.3 新增：
    - shadow_id：影子副本标识。默认 None 表示非影子。
    """
    metadata: SkillMetadata
    body: str
    raw: str = ""
    skill_dir: str = ""
    # 【v5.3 新增】shadow 标记。默认 None 表示非影子；shadow 时存 shadow_id。
    # 出处：L7 v3 设计 §7.4 新刀5（canary / shadow-apply）
    shadow_id: Optional[str] = field(default=None, compare=False)
    # v5.7 E1：Learnings 独立版本。默认 0 表示尚未注入任何经验。
    # 每次 inject_learnings 生成一个新版本，与契约版本（metadata.version）分轴计数。
    learnings_version: int = field(default=0, compare=False)

    @staticmethod
    def _strip_learnings(body: str) -> str:
        """剥离 ## Learnings 及其后内容，得到纯契约正文。

        Learnings 段由 inject_learnings 追加在正文末尾，位于该标记之后的部分
        全部属于经验层。契约哈希只覆盖标记之前的内容。
        """
        idx = body.find(_LEARNINGS_MARKER)
        return body[:idx] if idx >= 0 else body

    def contract_body(self) -> str:
        """纯契约正文（不含 Learnings 段）。"""
        return self._strip_learnings(self.body)

    def contract_hash(self) -> str:
        """契约哈希（v5.7 E1 断言 2）。

        覆盖 metadata + 纯契约正文。**不随 Learnings 变化**——因为 Learnings
        被注入在 ## Learnings 之后，这里先剥离。历史 full_content_hash() 保留
        原语义（含 Learnings），供审计完整 prompt 使用，两者不可混用。
        """
        payload = {
            "metadata_hash": self.metadata.content_hash(),
            "body": self.contract_body(),
        }
        return _sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False))

    def full_content_hash(self) -> str:
        """完整内容哈希（元数据 + 正文，含注入的 Learnings）。"""
        payload = {
            "metadata_hash": self.metadata.content_hash(),
            "body": self.body,
        }
        return _sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False))

    def inject_learnings(self, learnings: str, mode: str = "active") -> "Skill":
        """注入 learnings（不修改原 Skill，返回新实例）。

        【v5.3 扩展】mode="active" 为原有行为（默认，向后兼容）；
        mode="shadow" 时返回带 shadow_id 的新实例，不进主干 prompt 构造。
        出处：L7 v3 设计 §7.4 新刀5。
        """
        # 原逻辑：一字不动
        if not learnings.strip():
            return self
        marker = "## Learnings"
        if marker in self.body:
            new_body = f"{self.body}\n\n{learnings.strip()}"
        else:
            new_body = f"{self.body}\n\n{marker}\n{learnings.strip()}"
        # 【v5.3 修正】shadow_id 算出来后必须传给 Skill()
        shadow_id = None
        if mode == "shadow":
            shadow_id = f"shadow_{uuid.uuid4().hex[:8]}"
        return Skill(
            metadata=self.metadata,
            body=new_body,
            raw=self.raw,
            skill_dir=self.skill_dir,
            shadow_id=shadow_id,   # ← 原版缺这一行
            learnings_version=self.learnings_version + 1,
        )

    def is_shadow(self) -> bool:
        """【v5.3 新增】是否为影子副本。"""
        return self.shadow_id is not None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "metadata": {
                "name": self.metadata.name,
                "description": self.metadata.description,
                "license": self.metadata.license,
                "compatibility": self.metadata.compatibility,
                "metadata": self.metadata.metadata,
                "allowed_tools": self.metadata.allowed_tools,
            },
            "body": self.body,
            "skill_dir": self.skill_dir,
            "metadata_hash": self.metadata.content_hash(),
            "contract_hash": self.contract_hash(),
            "full_content_hash": self.full_content_hash(),
            "shadow_id": self.shadow_id,
            "learnings_version": self.learnings_version,
        }