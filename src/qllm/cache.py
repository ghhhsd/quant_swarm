"""缓存（v5.2：仅 temperature=0 且无 tools 时命中）。

关键纪律（与 N 口径的接口）：
缓存命中必须写事件（cache_hit=true），且不重复计入试验数 N——
否则缓存会把同一次试验统计成多次，污染 FDR 分母。
"""
from dataclasses import dataclass
from typing import Dict, Optional


@dataclass
class CacheEntry:
    fingerprint: str
    response: dict


class LLMCache:
    """精确指纹缓存。"""

    def __init__(self):
        self._store: Dict[str, CacheEntry] = {}

    def can_use(self, temperature: float, tools: Optional[list]) -> bool:
        """仅 temperature=0 且无 tools 时允许缓存。"""
        return temperature == 0.0 and not tools

    def get(self, fingerprint: str) -> Optional[dict]:
        entry = self._store.get(fingerprint)
        return entry.response if entry else None

    def put(self, fingerprint: str, response: dict) -> None:
        self._store[fingerprint] = CacheEntry(fingerprint, response)