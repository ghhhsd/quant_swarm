"""技能图（v5.7 E1 断言 10）：静态可检查、无环、无隐式互调、工具白名单。

设计纪律（不可让步）：
1. Skill 不主动调用 Skill。组合关系由 Orchestrator 显式声明成 DAG，静态可查。
   本模块只验证"声明的图"，不提供任何 Skill→Skill 的运行时调用接口。
2. 有环即拒绝并写 skill_graph_cycle_rejected 事件。
3. Skill 声明的 required_tools 必须是 ToolRegistry 已注册工具；装载时校验，
   未注册写 skill_tool_unregistered 事件并给出结构化原因（非静默失败）。
4. 反向边检测：从 SKILL.md 正文静态扫描"调用其他 Skill"的痕迹，命中即视为
   隐式互调反模式（当前生产 skill 均无此痕迹）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set, Tuple
import time

from quant_swarm.core import events as flow_events
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core.skill.schema import Skill
from quant_swarm.core.tool.registry import ToolRegistry


class SkillGraphError(ValueError):
    """技能图非法（环 / 隐式互调 / 工具未注册）。"""


@dataclass(frozen=True)
class ToolLoadFailure:
    """结构化装载失败原因（不是裸字符串）。"""
    skill: str
    tool: str
    reason: str
    registered: Tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "skill": self.skill, "tool": self.tool,
            "reason": self.reason, "registered": list(self.registered),
        }


class SkillGraph:
    """显式声明的技能组合图（有向，必须无环）。

    用法：
        g = SkillGraph(event_log)
        g.add_edge("narrator", "analyst-technical")
        g.assert_acyclic()   # 有环 → 抛 SkillGraphError + 写事件
    """

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._edges: Dict[str, Set[str]] = {}

    def add_edge(self, caller: str, callee: str) -> None:
        """声明一条显式组合边（由 Orchestrator 调用，非 Skill 自调用）。"""
        self._edges.setdefault(str(caller), set()).add(str(callee))

    def edges(self) -> Dict[str, Tuple[str, ...]]:
        return {k: tuple(sorted(v)) for k, v in self._edges.items()}

    def find_cycle(self) -> Optional[List[str]]:
        """返回首个环的路径（如 [a, b, a]），无环返回 None。DFS 三色标记。"""
        WHITE, GRAY, BLACK = 0, 1, 2
        color: Dict[str, int] = {}
        stack: List[str] = []

        def visit(node: str) -> Optional[List[str]]:
            color[node] = GRAY
            stack.append(node)
            for nxt in sorted(self._edges.get(node, ())):
                state = color.get(nxt, WHITE)
                if state == GRAY:
                    idx = stack.index(nxt)
                    return stack[idx:] + [nxt]
                if state == WHITE:
                    found = visit(nxt)
                    if found:
                        return found
            stack.pop()
            color[node] = BLACK
            return None

        for node in sorted(set(self._edges) | {
                n for neighbors in self._edges.values() for n in neighbors}):
            if color.get(node, WHITE) == WHITE:
                found = visit(node)
                if found:
                    return found
        return None

    def assert_acyclic(self) -> None:
        """断言图无环；有环写事件 + 抛错。"""
        cycle = self.find_cycle()
        if cycle is None:
            return
        self.event_log.append(flow_events.SKILL_GRAPH_CYCLE_REJECTED, {
            "cycle": cycle, "rejected_at": time.time(),
        })
        raise SkillGraphError(f"技能图存在环: {' -> '.join(cycle)}")


# 正文中"Skill 互相调用"的痕迹模式（静态扫描，命中即反模式）
_IMPLICIT_CALL_PATTERNS = (
    "call_skill(", "invoke_skill(", "skill.execute(", "SkillExecutor(",
    "调用 skill ", "调用技能 ",
)


def assert_no_implicit_skill_calls(skill: Skill) -> None:
    """静态断言：SKILL.md 正文不得出现主动调用其他 Skill 的痕迹。"""
    hits = [p for p in _IMPLICIT_CALL_PATTERNS if p in skill.body]
    if hits:
        raise SkillGraphError(
            f"Skill {skill.metadata.name} 正文含隐式互调痕迹: {hits}"
        )


def check_skill_tools(
        skill: Skill, tool_registry: ToolRegistry,
        event_log: Optional[EventLog] = None) -> List[ToolLoadFailure]:
    """校验 Skill 声明的工具是否都已注册。

    返回结构化失败列表（空 = 全部已注册）。每个失败写一条
    skill_tool_unregistered 事件——装载失败必须可审计。
    """
    log = event_log or GLOBAL_EVENT_LOG
    registered = tuple(sorted(tool_registry.list_all()))
    failures: List[ToolLoadFailure] = []
    for tool in skill.metadata.required_tools:
        if tool_registry.exists(tool):
            continue
        failure = ToolLoadFailure(
            skill=skill.metadata.name, tool=tool,
            reason=f"Skill 依赖的 Tool 未注册: {tool}",
            registered=registered,
        )
        log.append(flow_events.SKILL_TOOL_UNREGISTERED, failure.to_dict())
        failures.append(failure)
    return failures
