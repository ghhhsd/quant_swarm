"""v5.6 批次 C：角色四分法（受治理的分工，不是自由群体智能）。

判据：如果一个"Agent"的行为能被一份 if-else 完整描述，它就不该是 Agent。

四分类：
- LLM_AGENT：输出开放、无法规则穷举，必须走 AuditedLLMClient + schema。
- DETERMINISTIC：输入输出可枚举、规则可判，降级为纯函数（禁止用 LLM）。
- INVARIANT_REFEREE：裁判而非选手，永久排除在 Learnings 可演化集合外。
- DEPRECATED：无独立决策的转发骨架，保留文件兼容导入但不接主链路。

本模块是角色真相源（single source of truth）：AGENT_CAPABILITIES、EVOLVABLE
白名单、PromptGate 裁判校验都从这里派生，避免文档与代码两套体系。
"""
from __future__ import annotations

from enum import Enum
from typing import Dict, Set


class RoleClass(str, Enum):
    LLM_AGENT = "llm_agent"
    DETERMINISTIC = "deterministic"
    INVARIANT_REFEREE = "invariant_referee"
    DEPRECATED = "deprecated"


# 角色 → 分类。覆盖实际在跑的 5 类 L2 角色 + L1/L7 + 裁判 + 骨架。
ROLE_CLASSIFICATION: Dict[str, RoleClass] = {
    # 必须 LLM Agent（开放式语义生成）
    "narrator": RoleClass.LLM_AGENT,
    "analyst_technical": RoleClass.LLM_AGENT,
    "analyst_fundamental": RoleClass.LLM_AGENT,
    "debate_bull": RoleClass.LLM_AGENT,
    "debate_bear": RoleClass.LLM_AGENT,
    "codegen": RoleClass.LLM_AGENT,
    "planner": RoleClass.LLM_AGENT,
    "quarterly_reflector": RoleClass.LLM_AGENT,
    "nightly_attributor": RoleClass.LLM_AGENT,
    # v6.11：异构 LLM 校验器归位为「语义探针」（提怀疑的选手，非裁决的裁判）。
    # 它确实走 LLM，故归类 LLM_AGENT；与 INVARIANT_REFEREE 里的 validator
    # （确定性裁判，见 core.invariant.referee_panel）彻底解耦。
    "semantic_probe": RoleClass.LLM_AGENT,
    # 降级为确定性代码（规则可判，用 LLM 反而引入不可重算）
    "policy_input_builder": RoleClass.DETERMINISTIC,
    "budget_guard": RoleClass.DETERMINISTIC,
    "fingerprint": RoleClass.DETERMINISTIC,
    "narrative_gate": RoleClass.DETERMINISTIC,
    "statistical_gate": RoleClass.DETERMINISTIC,
    # invariant 裁判（裁判不可被 Learnings 修改）
    "validator": RoleClass.INVARIANT_REFEREE,
    "risk_guard": RoleClass.INVARIANT_REFEREE,
    "position_reviewer": RoleClass.INVARIANT_REFEREE,
    # 骨架 / 转发，移入 deprecated（文件保留，不接主链路）
    "runtime_engine": RoleClass.DEPRECATED,
    "tool_layer": RoleClass.DEPRECATED,
    "output_governor": RoleClass.DEPRECATED,
    "agent_registry": RoleClass.DEPRECATED,
    "shared_memory": RoleClass.DEPRECATED,
}


def role_class(role: str) -> RoleClass:
    """查角色分类；未知角色默认按 LLM_AGENT 处理（保守，不静默放行）。

    同时接受下划线（analyst_technical）与连字符（analyst-technical）两种写法，
    因为 Agent role 用下划线、Skill 名用连字符。
    """
    normalized = str(role).replace("-", "_")
    return ROLE_CLASSIFICATION.get(normalized, RoleClass.LLM_AGENT)


def is_referee(role: str) -> bool:
    """是否 invariant 裁判（禁止被 Learnings 进化）。"""
    return role_class(role) == RoleClass.INVARIANT_REFEREE


def is_evolvable(role: str) -> bool:
    """是否允许作为 Learnings 的 target_skill。"""
    rc = role_class(role)
    return rc in (RoleClass.LLM_AGENT,) and rc != RoleClass.DEPRECATED


# Learnings 可演化集合 = 所有 LLM_AGENT 角色（裁判/确定性/骨架一律排除）。
EVOLVABLE_ROLES: Set[str] = {
    role for role, cls in ROLE_CLASSIFICATION.items()
    if cls == RoleClass.LLM_AGENT
}

# 永久不可演化（裁判 + 确定性 + 骨架）。
INVARIANT_ROLES: Set[str] = {
    role for role, cls in ROLE_CLASSIFICATION.items()
    if cls != RoleClass.LLM_AGENT
}


def assert_evolvable(role: str) -> None:
    """代码级守卫：裁判/确定性/骨架角色不得作为 Learnings target。

    这是可失败断言——把 validator/risk_guard 等尝试注入可演化集合时确定性抛错。
    """
    if not is_evolvable(role):
        raise ValueError(
            f"角色 {role}（分类 {role_class(role).value}）不可被 Learnings 进化")


def assert_referee_protected(role: str) -> None:
    """代码级守卫：裁判角色不得进入可演化集合（别名语义）。"""
    if is_referee(role):
        raise ValueError(f"裁判角色 {role} 不得进入 Learnings 可演化集合")


__all__ = [
    "RoleClass", "ROLE_CLASSIFICATION", "role_class", "is_referee",
    "is_evolvable", "EVOLVABLE_ROLES", "INVARIANT_ROLES",
    "assert_referee_protected", "assert_evolvable",
]
