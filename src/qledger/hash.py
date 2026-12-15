"""
递归规范化哈希（唯一真相源）。

关键设计：
1. 递归规范化任意嵌套结构。
2. dict 的键排序，确保顺序不影响哈希。
3. list 保持顺序（顺序有意义）。
4. 输出规范化 JSON 字符串，再 sha256。
"""
import hashlib
import json
from typing import Any


def canonicalize(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: canonicalize(v) for k, v in sorted(obj.items())}
    elif isinstance(obj, list):
        return [canonicalize(v) for v in obj]
    elif isinstance(obj, tuple):
        return [canonicalize(v) for v in obj]
    else:
        return obj


def canonical_json(obj: Any) -> str:
    canonical = canonicalize(obj)
    return json.dumps(
        canonical, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"),
    )


def compute_hash(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def compute_hash_with_prefix(obj: Any, prefix: str = "") -> str:
    h = compute_hash(obj)
    return f"{prefix}:{h}" if prefix else h