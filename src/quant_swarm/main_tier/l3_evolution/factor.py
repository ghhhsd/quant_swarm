"""
Factor 数据结构与内容哈希。
"""
from dataclasses import dataclass, replace
from typing import List, Optional, Dict, Any
import hashlib
import json


@dataclass(frozen=True)
class Factor:
    """不可变因子。"""
    fid: str
    family: str
    code: str
    ast_depth: int
    parent_fids: tuple = ()
    sharpe: Optional[float] = None
    marginal_gain: Optional[float] = None

    def content_hash(self) -> str:
        payload = {
            "fid": self.fid,
            "family": self.family,
            "code": self.code,
            "ast_depth": self.ast_depth,
            "parent_fids": list(self.parent_fids),
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()

    def with_metrics(self, sharpe: Optional[float] = None,
                     marginal_gain: Optional[float] = None) -> "Factor":
        return replace(
            self,
            sharpe=sharpe if sharpe is not None else self.sharpe,
            marginal_gain=(marginal_gain if marginal_gain is not None
                           else self.marginal_gain),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "fid": self.fid,
            "family": self.family,
            "code": self.code,
            "ast_depth": self.ast_depth,
            "parent_fids": list(self.parent_fids),
            "sharpe": self.sharpe,
            "marginal_gain": self.marginal_gain,
            "content_hash": self.content_hash(),
        }

    def is_evaluated(self) -> bool:
        return self.sharpe is not None and self.marginal_gain is not None