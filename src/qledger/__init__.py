"""qledger：事实源地基包（Q89 G0，设计稿 §3.2/§3.6）。

职责：递归规范化哈希（content_hash）+ 实验锚点（评分可比性一等键）。
G0b 将迁入 event_log（SQLite 四表 + Effect 唯一索引）与 effect 子系统。

零 quant_swarm 依赖（地基包，依赖方向最底层）；纯函数 + 标准库。
"""
from qledger.hash import (
    canonicalize, canonical_json, compute_hash, compute_hash_with_prefix,
)
from qledger.experiment_anchor import (
    ExperimentAnchor, AnchorFieldMissing, CrossAnchorComparisonError,
    REQUIRED_ANCHOR_FIELDS, AnchoredScore, assert_same_anchor, compare_scores,
)

__all__ = [
    "canonicalize", "canonical_json", "compute_hash", "compute_hash_with_prefix",
    "ExperimentAnchor", "AnchorFieldMissing", "CrossAnchorComparisonError",
    "REQUIRED_ANCHOR_FIELDS", "AnchoredScore", "assert_same_anchor", "compare_scores",
]
