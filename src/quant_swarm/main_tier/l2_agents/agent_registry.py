"""
Agent 能力注册表（v3.3：借鉴 DSH 插件模式）。

关键设计：
1. 加分层 Agent、加新的辩手、加新的分析师，只需 registry.register()，
   不需要改 network.py。
2. AgentRegistry 本身是不可变的——EVOLVABLE_AGENT_PROMPTS 的键
   必须在注册时锁定，L7 不能通过"注册新 Agent"来绕过类型约束。
3. 两层设计：
   - 核心 Agent：注册时冻结，类型约束不可绕过
   - 实验 Agent：可注册但只能进 Candidate Tier，必须经消融晋升
"""
from typing import Dict, List, Optional, Type
from quant_swarm.main_tier.l2_agents.base_agent import BaseAgent


class AgentRegistry:
    """Agent 能力注册表。"""

    def __init__(self, frozen_roles: Optional[List[str]] = None):
        self._agents: Dict[str, Type[BaseAgent]] = {}
        self._frozen_roles: set = set(frozen_roles or [])
        self._frozen: bool = False

    def register(self, role: str, agent_cls: Type[BaseAgent]) -> None:
        """注册 Agent。"""
        if self._frozen and role not in self._frozen_roles:
            raise ValueError(
                f"Registry 已冻结，只能注册预声明的核心 Agent: "
                f"{self._frozen_roles}"
            )
        if role in self._agents:
            raise ValueError(f"Agent {role} 已注册")
        self._agents[role] = agent_cls

    def freeze(self) -> None:
        """冻结注册表（只允许预声明的核心 Agent 后续注册）。"""
        self._frozen = True

    def get(self, role: str) -> Type[BaseAgent]:
        if role not in self._agents:
            raise KeyError(f"Agent {role} 未注册")
        return self._agents[role]

    def list_roles(self) -> List[str]:
        return list(self._agents.keys())

    def is_frozen(self) -> bool:
        return self._frozen