"""请求指纹（v5.2：规范化，同输入必得同指纹）。

关键设计：
1. 规范化 JSON：键排序、去 None。
2. 不含时间戳 / 随机数 → 同输入必得同指纹。
3. reasoning_content 不进入指纹（见文档：推理内容落快照但不进历史）。
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
import hashlib
import json


@dataclass(frozen=True)
class RequestFingerprint:
    """请求指纹。"""
    model: str
    messages_hash: str
    params_hash: str
    system_prompt_hash: str
    schema_hash: str
    combined_hash: str

    @staticmethod
    def compute(model: str, messages: List[Dict[str, Any]],
                params: Dict[str, Any],
                system_prompt: str = "",
                schema: Optional[Dict] = None) -> "RequestFingerprint":
        """
        计算指纹。

        关键：规范化 JSON（键排序、去 None、无时间戳）。
        """
        # 规范化 messages：去 None、键排序
        normalized_messages = _normalize(messages)
        normalized_params = _normalize(params)
        normalized_schema = _normalize(schema) if schema else {}

        messages_str = json.dumps(normalized_messages, sort_keys=True,
                                  ensure_ascii=False, separators=(",", ":"))
        params_str = json.dumps(normalized_params, sort_keys=True,
                                ensure_ascii=False, separators=(",", ":"))
        system_hash = hashlib.sha256(system_prompt.encode()).hexdigest()
        schema_str = json.dumps(normalized_schema, sort_keys=True,
                                ensure_ascii=False, separators=(",", ":"))

        messages_hash = hashlib.sha256(messages_str.encode()).hexdigest()
        params_hash = hashlib.sha256(params_str.encode()).hexdigest()
        schema_hash = hashlib.sha256(schema_str.encode()).hexdigest()
        combined = hashlib.sha256(
            f"{model}|{messages_hash}|{params_hash}|{system_hash}|{schema_hash}"
            .encode()
        ).hexdigest()
        return RequestFingerprint(
            model=model,
            messages_hash=messages_hash,
            params_hash=params_hash,
            system_prompt_hash=system_hash,
            schema_hash=schema_hash,
            combined_hash=combined,
        )


def _normalize(obj: Any) -> Any:
    """递归规范化：去 None、键排序。"""
    if isinstance(obj, dict):
        return {k: _normalize(v) for k, v in sorted(obj.items())
                if v is not None}
    elif isinstance(obj, list):
        return [_normalize(v) for v in obj if v is not None]
    else:
        return obj