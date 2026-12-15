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
    """请求指纹。

    v6.0：新增 provider / served_model 两个血缘字段。
    - provider 早已进入 combined_hash（防止"同 prompt 仅换 provider 被误判
      同指纹"）；本版把它显式存为字段，便于响应后重算。
    - served_model 是**服务端实际返回的 model 版本**，调用前为空，响应后
      通过 ``for_served_model()`` 重算出 effective 指纹。厂商静默升级会
      改变 effective 指纹，不再被"同指纹可复用"吞掉。
    """
    model: str
    messages_hash: str
    params_hash: str
    system_prompt_hash: str
    schema_hash: str
    combined_hash: str
    provider: str = ""
    served_model: str = ""

    def for_served_model(self, served_model: str) -> "RequestFingerprint":
        """用服务端实际版本重算指纹（effective 指纹）。"""
        payload = {
            "provider": self.provider, "model": self.model,
            "messages_hash": self.messages_hash,
            "params_hash": self.params_hash,
            "system_hash": self.system_prompt_hash,
            "schema_hash": self.schema_hash,
            "served_model": str(served_model or ""),
        }
        effective = hashlib.sha256(
            _canonical_json(payload).encode()).hexdigest()
        return RequestFingerprint(
            model=self.model, messages_hash=self.messages_hash,
            params_hash=self.params_hash,
            system_prompt_hash=self.system_prompt_hash,
            schema_hash=self.schema_hash,
            provider=self.provider, served_model=str(served_model or ""),
            combined_hash=effective,
        )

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

        # 注意：调用前不含 served_model（还不知道）。空值不写入字典，
        # 保证与 v5.x 的预调用指纹完全兼容（缓存键不因升级而失效）。
        combined_obj: Dict[str, Any] = {
            "provider": provider, "model": model,
            "messages_hash": messages_hash,
            "params_hash": params_hash,
            "system_hash": system_hash,
            "schema_hash": schema_hash,
        }
        combined = hashlib.sha256(
            _canonical_json(combined_obj).encode()).hexdigest()

        return RequestFingerprint(
            model=model, messages_hash=messages_hash,
            params_hash=params_hash, system_prompt_hash=system_hash,
            schema_hash=schema_hash, provider=provider,
            combined_hash=combined,
        )