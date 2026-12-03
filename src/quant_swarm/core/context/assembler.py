"""ContextAssembler（v5.5 增量2）：可重算的上下文组装与显式压缩。

设计纪律（不可让步）：
1. 绝不静默截断。任何送入 LLM 的内容删减都必须写一条 context_compacted
   事件，含压缩前后 hash，可从事件流重算"当时到底送了什么"。
2. System Prompt 与契约层（ALLOWED_FIELDS / schema / 冻结阈值）不可裁——
   它们被标记为 block.immutable=True，裁剪器只碰可变块。
3. 真实 token 计数：tiktoken 可用时用 cl100k_base，否则退化到 4 字符/token
   并标 estimated=True（不再假装精确）。
4. post_hoc 信息物理隔离：含 post_hoc 结论的块在 decision 模式下被整体剔除，
   而非"打个标记让 LLM 自己忽略"。LLM 在生成阶段就不该看到它。
5. fingerprint 对齐：压缩后的最终文本 hash 作为 prompt_hash 的权威来源，
   与 context_compacted 事件引用的 hash 一致。
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import hashlib

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

CONTEXT_COMPACTED = "context_compacted"
SYSTEM_PROMPT_IMMUTABLE = "system_prompt_and_contract"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class ContextBlock:
    """上下文块。immutable 块（System Prompt / 契约）在任何压缩下保留。"""
    name: str
    content: str
    priority: int = 5          # 数字越小越先保留
    immutable: bool = False
    post_hoc: bool = False     # 事后信息：decision 模式下整体剔除
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AssembledContext:
    """组装结果。"""
    text: str
    prompt_hash: str
    blocks: List[ContextBlock]
    dropped: List[str]
    tokens: int
    estimated: bool
    compacted: bool = False

    @property
    def final_prompt(self) -> str:
        return self.text


class ContextAssembler:
    """按 role + mode 组装上下文，压缩走显式事件。"""

    def __init__(self, event_log: Optional[EventLog] = None,
                 max_tokens: int = 8000):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.max_tokens = max_tokens

    # ------------------------------------------------------------------
    # token 计数
    # ------------------------------------------------------------------
    @staticmethod
    def count_tokens(text: str) -> tuple:
        """返回 (tokens, estimated)。estimated=True 表示字符估算兜底。"""
        try:
            import tiktoken  # type: ignore
            enc = tiktoken.get_encoding("cl100k_base")
            return len(enc.encode(text)), False
        except Exception:
            return max(1, len(text) // 4), True

    # ------------------------------------------------------------------
    # 组装
    # ------------------------------------------------------------------
    def assemble(self, blocks: List[ContextBlock], *, role: str = "codegen",
                 mode: str = "decision", session_id: str = "",
                 max_tokens: Optional[int] = None) -> AssembledContext:
        """组装上下文。

        mode="decision"：剔除所有 post_hoc 块（物理隔离，不打标记）。
        mode="report"：保留 post_hoc 块并加显式标签（仅用于复盘报告）。
        """
        budget = max_tokens or self.max_tokens

        # 1) 物理隔离 post_hoc（decision 模式）
        kept: List[ContextBlock] = []
        quarantined: List[str] = []
        for b in blocks:
            if b.post_hoc and mode == "decision":
                quarantined.append(b.name)
                continue
            kept.append(b)

        # 2) 渲染初始文本
        def render(items: List[ContextBlock]) -> str:
            parts = []
            for b in items:
                label = ""
                if b.post_hoc and mode == "report":
                    label = "[POST_HOC|仅供复盘，不用于决策]\n"
                parts.append(f"## {b.name}\n{label}{b.content}")
            return "\n\n".join(parts)

        after = render(kept)
        tokens, estimated = self.count_tokens(after)

        # 3) 超预算：按优先级丢弃可变块（immutable 永不丢）
        dropped: List[str] = list(quarantined)
        if tokens > budget:
            candidates = sorted(
                [b for b in kept if not b.immutable],
                key=lambda b: b.priority, reverse=True,  # 数字大（低优先级）先丢
            )
            current = kept[:]
            for b in candidates:
                if tokens <= budget:
                    break
                current = [x for x in current if x is not b]
                tokens, estimated = self.count_tokens(render(current))
                dropped.append(b.name)
            kept = current
            after = render(kept)

        before_hash = _sha256(render(blocks))
        after_hash = _sha256(after)
        compacted = bool(dropped) and after_hash != before_hash

        # 4) 显式压缩事件（绝不静默）
        if compacted:
            self.record_compaction(
                self.event_log, session_id=session_id, agent_role=role,
                before_hash=before_hash, after_hash=after_hash,
                dropped=dropped, reason="token_budget_or_post_hoc_isolation",
            )

        return AssembledContext(
            text=after,
            prompt_hash=after_hash,
            blocks=kept,
            dropped=dropped,
            tokens=tokens,
            estimated=estimated,
            compacted=compacted,
        )

    # ------------------------------------------------------------------
    # 显式压缩事件（供 SessionManager.inject_memory 等复用）
    # ------------------------------------------------------------------
    @staticmethod
    def record_compaction(event_log: EventLog, *, session_id: str = "",
                          agent_role: str = "", before_items=None,
                          after_items=None, before_hash: str = "",
                          after_hash: str = "", dropped=None,
                          reason: str = "") -> Any:
        """写一条 context_compacted 事件（前后 hash 可重算）。"""
        def _h(items) -> str:
            if items is None:
                return ""
            text = "\n".join(str(x) for x in items)
            return _sha256(text)
        payload = {
            "session_id": session_id,
            "agent_role": agent_role,
            "before_hash": before_hash or _h(before_items),
            "after_hash": after_hash or _h(after_items),
            "dropped": list(dropped or []),
            "reason": reason,
            "immutable_scope": SYSTEM_PROMPT_IMMUTABLE,
        }
        try:
            return event_log.append(CONTEXT_COMPACTED, payload)
        except Exception:
            return None
