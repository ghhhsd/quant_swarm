"""
提示词存储。

关键设计：
1. 存储每个可演化 Agent 的 Learnings 段落。
2. 支持 append / retract。
3. 与 core.config.EVOLVABLE_AGENT_PROMPTS 对齐。
"""
from typing import Dict, List, Optional, Tuple
import hashlib
from quant_swarm.core.config import EVOLVABLE_AGENT_PROMPTS
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import PROMPT_APPENDED, PROMPT_RETRACTED, PROMPT_UPDATED

class PromptStore:
    """提示词存储。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        # 从 config 初始化
        self._learnings: Dict[str, str] = {
            role: data.get("learnings", "")
            for role, data in EVOLVABLE_AGENT_PROMPTS.items()
        }
        # P2：每条 Learning 的 (content_hash, content)，支持按 hash 精确撤回与去重。
        self._entries: Dict[str, List[Tuple[str, str]]] = {
            role: [(self._hash(v), v)] if v else []
            for role, v in self._learnings.items()
        }

    @staticmethod
    def _hash(content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]

    def get(self, role: str) -> Optional[str]:
        return self._learnings.get(role)

    def set(self, role: str, content: str) -> None:
        if role not in self._learnings:
            raise ValueError(f"Agent {role} 不在可演化列表中")
        self._learnings[role] = content
        # P2：整段替换时同步重建条目索引，保持 append/retract/set 三者一致。
        self._entries[role] = [(self._hash(content), content)] if content else []
        self.event_log.append(PROMPT_UPDATED, {
            "role": role,
            "content_hash": self._hash(content),
        })

    def append(self, role: str, content: str) -> Optional[str]:
        """追加 Learning，返回 content_hash；内容重复时不重复追加。"""
        if role not in self._learnings:
            raise ValueError(f"Agent {role} 不在可演化列表中")
        ch = self._hash(content)
        if any(h == ch for h, _ in self._entries.get(role, [])):
            return None  # 内容去重：同一 Learning 不重复注入
        self._entries.setdefault(role, []).append((ch, content))
        current = self._learnings[role]
        self._learnings[role] = (current + "\n" + content).strip()
        self.event_log.append(PROMPT_APPENDED, {
            "role": role,
            "content_len": len(content),
            "content_hash": ch,
        })
        return ch

    def retract(self, role: str, content_hash: str) -> bool:
        """撤回指定内容（按 content_hash）；命中返回 True 并写审计事件。"""
        if role not in self._learnings:
            raise ValueError(f"Agent {role} 不在可演化列表中")
        entries = self._entries.get(role, [])
        kept = [(h, c) for h, c in entries if h != content_hash]
        if len(kept) == len(entries):
            return False  # 未命中：不写事件，保持审计干净
        self._entries[role] = kept
        self._learnings[role] = "\n".join(c for _, c in kept).strip()
        self.event_log.append(PROMPT_RETRACTED, {
            "role": role,
            "content_hash": content_hash,
            "remaining": len(kept),
        })
        return True

    def get_hashes(self, role: str) -> List[str]:
        """返回该角色当前生效的 Learning hash 列表（供探针/去重）。"""
        return [h for h, _ in self._entries.get(role, [])]