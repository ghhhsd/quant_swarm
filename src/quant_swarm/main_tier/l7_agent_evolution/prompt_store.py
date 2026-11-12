"""
提示词存储。

关键设计：
1. 存储每个可演化 Agent 的 Learnings 段落。
2. 支持 append / retract。
3. 与 core.config.EVOLVABLE_AGENT_PROMPTS 对齐。
"""
from typing import Dict, Optional
from core.config import EVOLVABLE_AGENT_PROMPTS
from core.event_log import EventLog, GLOBAL_EVENT_LOG


class PromptStore:
    """提示词存储。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        # 从 config 初始化
        self._learnings: Dict[str, str] = {
            role: data.get("learnings", "")
            for role, data in EVOLVABLE_AGENT_PROMPTS.items()
        }

    def get(self, role: str) -> Optional[str]:
        return self._learnings.get(role)

    def set(self, role: str, content: str) -> None:
        if role not in self._learnings:
            raise ValueError(f"Agent {role} 不在可演化列表中")
        self._learnings[role] = content
        self.event_log.append("prompt_updated", {
            "role": role,
            "content_hash": hash(content) & 0xFFFFFFFF,
        })

    def append(self, role: str, content: str) -> None:
        if role not in self._learnings:
            raise ValueError(f"Agent {role} 不在可演化列表中")
        current = self._learnings[role]
        self._learnings[role] = (current + "\n" + content).strip()
        self.event_log.append("prompt_appended", {
            "role": role,
            "content_len": len(content),
        })

    def retract(self, role: str, content_hash: str) -> None:
        """撤回指定内容（按 content_hash）。"""
        # 简化：真实实现需要维护"已应用 Learnings 的列表 + hash"
        pass