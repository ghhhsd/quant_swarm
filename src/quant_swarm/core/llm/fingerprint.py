"""请求指纹（v5.1）。"""
from dataclasses import dataclass
from typing import Any, Dict, List
import hashlib
import json


@dataclass(frozen=True)
class RequestFingerprint:
    """请求指纹。"""
    model: str
    messages_hash: str
    params_hash: str
    system_prompt_hash: str
    combined_hash: str

    @staticmethod
    def compute(model: str, messages: List[Dict[str, Any]],
                params: Dict[str, Any],
                system_prompt: str = "") -> "RequestFingerprint":
        messages_str = json.dumps(messages, sort_keys=True, ensure_ascii=False)
        params_str = json.dumps(params, sort_keys=True, ensure_ascii=False)
        messages_hash = hashlib.sha256(messages_str.encode()).hexdigest()
        params_hash = hashlib.sha256(params_str.encode()).hexdigest()
        system_hash = hashlib.sha256(system_prompt.encode()).hexdigest()
        combined = hashlib.sha256(
            f"{model}|{messages_hash}|{params_hash}|{system_hash}".encode()
        ).hexdigest()
        return RequestFingerprint(
            model=model,
            messages_hash=messages_hash,
            params_hash=params_hash,
            system_prompt_hash=system_hash,
            combined_hash=combined,
        )