"""请求指纹（v5.2：递归规范化，含 schema）。

关键修正（v5.2）：
1. 递归规范化嵌套结构（json.dumps(sort_keys=True) 只排顶层）。
2. 包含 schema（第三方设计已含，但规范化不彻底）。
3. 不含时间戳 / 随机数 → 同输入必得同指纹。
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
import hashlib
import json


def _canonicalize(obj: Any) -> Any:
    """递归规范化：dict 键排序，list 保持顺序，标量原样。"""
    if isinstance(obj, dict):
        return {k: _canonicalize(v) for k, v in sorted(obj.items())}
    elif isinstance(obj, list):
        return [_canonicalize(v) for v in obj]
    elif isinstance(obj, tuple):
        return [_canonicalize(v) for v in obj]
    return obj


def _canonical_json(obj: Any) -> str:
    return json.dumps(
        _canonicalize(obj),
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )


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
    def compute(provider: str, model: str,
                messages: List[Dict[str, Any]],
                params: Dict[str, Any],
                schema: Optional[Dict] = None,
                system_prompt: str = "") -> "RequestFingerprint":
        messages_hash = hashlib.sha256(
            _canonical_json(messages).encode()).hexdigest()
        params_hash = hashlib.sha256(
            _canonical_json(params).encode()).hexdigest()
        system_hash = hashlib.sha256(system_prompt.encode()).hexdigest()
        schema_hash = hashlib.sha256(
            _canonical_json(schema).encode()).hexdigest() if schema else ""

        combined = hashlib.sha256(
            _canonical_json({
                "provider": provider, "model": model,
                "messages_hash": messages_hash,
                "params_hash": params_hash,
                "system_hash": system_hash,
                "schema_hash": schema_hash,
            }).encode()
        ).hexdigest()

        return RequestFingerprint(
            model=model, messages_hash=messages_hash,
            params_hash=params_hash, system_prompt_hash=system_hash,
            schema_hash=schema_hash, combined_hash=combined,
        )