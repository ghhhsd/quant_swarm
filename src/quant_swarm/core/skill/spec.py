"""Skill 契约制品（v5.7 E1）：spec.yaml + golden_cases.yaml 的解析与校验。

设计纪律（不可让步）：
1. 契约层（SKILL.md / spec.yaml / golden_cases.yaml）是冻结制品，只能人工
   ADR 变更；本模块只负责"解析 + 校验 + 哈希对账"，绝不提供写接口。
2. spec.contract_hash 必须与 Skill.contract_hash() 相等。对不上说明契约被
   篡改或 spec 陈旧，注册/装载必须拒绝（E1 断言 2 的生产证据）。
3. eval_anchor 是进化的准入门槛：没有 golden_cases + 客观 metrics 的 Skill
   不允许开启 Learnings 进化（E3 会把 assert_evolution_allowed 接进 PromptGate）。
   本批先把数据结构与断言函数落地，不提前改变写路径行为。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import yaml

from quant_swarm.core.skill.schema import Skill


class SpecError(ValueError):
    """契约制品解析/校验失败。"""


@dataclass(frozen=True)
class EvalAnchor:
    """评估锚点：可评估性是 Skill 开启进化的准入门槛。

    - golden_cases: 黄金用例文件名（相对 skill 目录）
    - metrics: 确定性指标名（编译通过率 / schema 通过率 / 消融稳健度等）
    - baseline: 基线锚（如 "v2@frozen"）
    """
    golden_cases: str
    metrics: Tuple[str, ...] = ()
    baseline: str = ""

    def is_actionable(self) -> bool:
        """是否构成可执行的评估锚点。"""
        return bool(self.golden_cases) and bool(self.metrics) and bool(self.baseline)


@dataclass(frozen=True)
class LearningsPolicy:
    """经验层治理策略（E2 会消费 max_items / decay_window / scope_default）。"""
    max_items: int = 12
    decay_window: int = 20
    scope_default: str = "skill_global"


@dataclass(frozen=True)
class SkillSpec:
    """spec.yaml 解析结果（冻结契约制品）。"""
    skill_id: str
    version: int = 1
    contract_hash: str = ""
    learnings: LearningsPolicy = field(default_factory=LearningsPolicy)
    tools_allowlist: Tuple[str, ...] = ()
    io_schema: Dict[str, str] = field(default_factory=dict)
    eval_anchor: Optional[EvalAnchor] = None
    budget: Dict[str, int] = field(default_factory=dict)

    def evolution_allowed(self) -> bool:
        """是否允许开启 Learnings 进化（E3 消费）。"""
        return self.eval_anchor is not None and self.eval_anchor.is_actionable()


@dataclass(frozen=True)
class GoldenCase:
    """黄金用例：固定输入 → 可断言的输出性质（不是精确文本匹配）。"""
    case_id: str
    input: Dict[str, Any] = field(default_factory=dict)
    assertions: Tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------
def parse_spec(raw: str) -> SkillSpec:
    """解析 spec.yaml 文本。严格：skill_id 必填，非法类型直接抛错。"""
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise SpecError(f"spec.yaml YAML 解析失败: {exc}")
    if not isinstance(data, dict):
        raise SpecError("spec.yaml 顶层必须是映射")
    skill_id = data.get("skill_id")
    if not skill_id or not isinstance(skill_id, str):
        raise SpecError("spec.yaml 缺少合法的 skill_id")

    learn_raw = data.get("learnings") or {}
    if not isinstance(learn_raw, dict):
        raise SpecError("spec.yaml.learnings 必须是映射")
    policy = LearningsPolicy(
        max_items=int(learn_raw.get("max_items", 12)),
        decay_window=int(learn_raw.get("decay_window", 20)),
        scope_default=str(learn_raw.get("scope_default", "skill_global")),
    )

    anchor_raw = data.get("eval_anchor")
    anchor: Optional[EvalAnchor] = None
    if anchor_raw is not None:
        if not isinstance(anchor_raw, dict):
            raise SpecError("spec.yaml.eval_anchor 必须是映射")
        metrics = anchor_raw.get("metrics") or ()
        if not isinstance(metrics, (list, tuple)):
            raise SpecError("spec.yaml.eval_anchor.metrics 必须是列表")
        anchor = EvalAnchor(
            golden_cases=str(anchor_raw.get("golden_cases", "")),
            metrics=tuple(str(m) for m in metrics),
            baseline=str(anchor_raw.get("baseline", "")),
        )

    tools = data.get("tools_allowlist") or ()
    if not isinstance(tools, (list, tuple)):
        raise SpecError("spec.yaml.tools_allowlist 必须是列表")

    io_schema = data.get("io_schema") or {}
    if not isinstance(io_schema, dict):
        raise SpecError("spec.yaml.io_schema 必须是映射")
    budget = data.get("budget") or {}
    if not isinstance(budget, dict):
        raise SpecError("spec.yaml.budget 必须是映射")

    return SkillSpec(
        skill_id=skill_id,
        version=int(data.get("version", 1)),
        contract_hash=str(data.get("contract_hash", "")),
        learnings=policy,
        tools_allowlist=tuple(str(t) for t in tools),
        io_schema={str(k): str(v) for k, v in io_schema.items()},
        eval_anchor=anchor,
        budget={str(k): int(v) for k, v in budget.items()},
    )


def load_spec(skill_dir: str) -> SkillSpec:
    """从 skill 目录加载 spec.yaml。"""
    path = Path(skill_dir) / "spec.yaml"
    if not path.exists():
        raise SpecError(f"缺少契约制品: {path}")
    return parse_spec(path.read_text(encoding="utf-8"))


def parse_golden_cases(raw: str) -> List[GoldenCase]:
    """解析 golden_cases.yaml。严格：每条必须有 case_id 与 assertions。"""
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise SpecError(f"golden_cases.yaml YAML 解析失败: {exc}")
    if data is None:
        return []
    if not isinstance(data, list):
        raise SpecError("golden_cases.yaml 顶层必须是列表")
    cases: List[GoldenCase] = []
    for idx, item in enumerate(data):
        if not isinstance(item, dict):
            raise SpecError(f"golden_cases[{idx}] 必须是映射")
        case_id = item.get("case_id")
        assertions = item.get("assertions") or ()
        if not case_id:
            raise SpecError(f"golden_cases[{idx}] 缺少 case_id")
        if not isinstance(assertions, (list, tuple)) or not assertions:
            raise SpecError(f"golden_cases[{idx}].assertions 必须是非空列表")
        case_input = item.get("input") or {}
        if not isinstance(case_input, dict):
            raise SpecError(f"golden_cases[{idx}].input 必须是映射")
        cases.append(GoldenCase(
            case_id=str(case_id),
            input=case_input,
            assertions=tuple(str(a) for a in assertions),
        ))
    return cases


def load_golden_cases(skill_dir: str) -> List[GoldenCase]:
    """从 skill 目录加载黄金用例。"""
    path = Path(skill_dir) / "golden_cases.yaml"
    if not path.exists():
        raise SpecError(f"缺少契约制品: {path}")
    return parse_golden_cases(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 校验（E1 断言 2 的生产证据）
# ---------------------------------------------------------------------------
def verify_contract_hash(spec: SkillSpec, skill: Skill) -> None:
    """spec.contract_hash 必须与 Skill.contract_hash() 一致。

    注意：用 Skill.contract_hash()（剥离 Learnings）而非 full_content_hash()，
    否则注入经验后哈希漂移，会把正常进化误判为契约篡改。
    """
    if not spec.contract_hash:
        raise SpecError(f"Skill {spec.skill_id} 的 spec.yaml 缺少 contract_hash")
    actual = skill.contract_hash()
    if spec.contract_hash != actual:
        raise SpecError(
            f"Skill {spec.skill_id} 契约哈希不匹配: "
            f"spec={spec.contract_hash} actual={actual}"
        )


def assert_evolution_allowed(spec: SkillSpec) -> None:
    """准入门槛断言：无评估锚点的 Skill 不得开启 Learnings 进化（E3 接线）。"""
    if not spec.evolution_allowed():
        raise SpecError(
            f"Skill {spec.skill_id} 缺少可用 eval_anchor，禁止开启 Learnings 进化"
        )
