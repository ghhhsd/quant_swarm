"""qcommon：跨层共享的中立领域类型（零 q* 依赖）。

角色四分法是角色分类真相源：LLM_AGENT / DETERMINISTIC /
INVARIANT_REFEREE / DEPRECATED。qagents 与 qllm 都从这里取，
不产生上层 q* 依赖。
"""
from qcommon.role_taxonomy import *  # noqa: F401,F403
from qcommon.role_taxonomy import __all__ as __all__  # noqa: F401