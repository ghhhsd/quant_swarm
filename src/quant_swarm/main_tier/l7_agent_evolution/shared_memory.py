"""
三层共享记忆（v3.4：借鉴 Harness 记忆子系统）。

- 工作记忆：当前循环迭代的历史（短期，循环内）
- 会话记忆：当前轮次的辩论摘要（中期，轮次内）
- 长期记忆：跨轮次的 Learnings（长期，持久化）

按 Agent 角色分层加载，避免上下文污染：
- 辩手：只要短期记忆（最近 3 轮分歧摘要）
- 编码员：短期 + 长期（市场状态 + 最近 5 条 Learnings）
- 分析师：只要短期（市场状态）
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any
import hashlib


@dataclass
class SharedMemory:
    """三层共享记忆。"""

    def __init__(self):
        # v5.5：本类为 v3.4 遗留实现，运行时不接入主链路；记忆统一走
        # core.session.SessionManager（事件流投影 + ContextAssembler）。
        import warnings
        warnings.warn(
            "SharedMemory 已弃用（v3.4 遗留），请使用 core.session.SessionManager",
            DeprecationWarning, stacklevel=2,
        )
        self._working: Dict[str, List] = {}   # agent_role → 迭代历史
        self._session: Dict[str, Any] = {}    # 当前轮次摘要
        self._persistent: Dict[str, str] = {} # Learnings

    def get_for_agent(self, agent_role: str,
                      memory_type: str = "all") -> str:
        """按角色和记忆类型返回。"""
        if memory_type == "working":
            return self._format_working(agent_role)
        elif memory_type == "session":
            return self._format_session()
        elif memory_type == "persistent":
            return self._format_persistent(agent_role)
        else:
            return (self._format_working(agent_role) + "\n"
                    + self._format_session() + "\n"
                    + self._format_persistent(agent_role))

    def update(self, agent_role: str, iteration: int,
               output: str) -> None:
        """更新工作记忆。"""
        self._working.setdefault(agent_role, []).append({
            "iteration": iteration,
            "output_hash": hashlib.sha256(output.encode()).hexdigest()[:16],
        })
        # 只保留最近 10 条
        self._working[agent_role] = self._working[agent_role][-10:]

    def update_session(self, key: str, value: Any) -> None:
        """更新会话记忆。"""
        self._session[key] = value

    def update_persistent(self, agent_role: str, learning: str) -> None:
        """更新长期记忆。"""
        current = self._persistent.get(agent_role, "")
        self._persistent[agent_role] = (current + "\n" + learning).strip()

    def _format_working(self, agent_role: str) -> str:
        history = self._working.get(agent_role, [])
        # P1 修复：旧实现只输出"轮N"，丢掉 output_hash，给模型的是无信息占位符。
        return "工作记忆: " + ", ".join(
            f"轮{h['iteration']}[hash={h.get('output_hash', '')[:8]}]"
            for h in history[-3:]
        )

    def _format_session(self) -> str:
        if not self._session:
            return "会话记忆: （空）"
        return "会话记忆: " + str(self._session)

    def _format_persistent(self, agent_role: str) -> str:
        learning = self._persistent.get(agent_role, "")
        if not learning:
            return f"长期记忆: （{agent_role} 无 Learnings）"
        return f"长期记忆: {learning}"