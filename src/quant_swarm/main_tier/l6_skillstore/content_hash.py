"""
内容哈希（含 LLM 调用记录）。
"""
import hashlib
import json
from typing import Dict, Any, List, Optional

from quant_swarm.core.data import DATA_CONTRACT
from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord


def llm_calls_hash(calls: List[LLMCallRecord]) -> str:
    if not calls:
        return ""
    combined = "|".join(c.content_hash() for c in calls)
    return hashlib.sha256(combined.encode()).hexdigest()


def compute_skill_hash(code: str,
                       gate_params: Dict[str, Any],
                       llm_calls: List[LLMCallRecord],
                       data_contract: Optional[Dict[str, str]] = None) -> str:
    dc = data_contract or DATA_CONTRACT
    payload = {
        "ast": code,
        "data_contract": dc,
        "gate_params": gate_params,
        "llm_calls_hash": llm_calls_hash(llm_calls),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()