"""上下文工程（v5.5，增量2）。

统一上下文组装：按 role + mode 拼装，真实 token 计数，
裁剪必须落显式 context_compacted 事件（前后 hash 可重算），
System Prompt / 契约层不可裁，post_hoc 信息物理隔离。
"""
from quant_swarm.core.context.assembler import (
    ContextAssembler, ContextBlock, AssembledContext,
    CONTEXT_COMPACTED, SYSTEM_PROMPT_IMMUTABLE,
)

__all__ = [
    "ContextAssembler", "ContextBlock", "AssembledContext",
    "CONTEXT_COMPACTED", "SYSTEM_PROMPT_IMMUTABLE",
]
