"""qledger：事实源地基包（Q89 G0，设计稿 §3.2/§3.6）。

职责：SQLite 四表事实源 + Effect 唯一索引 + 递归规范化哈希（content_hash）+
实验锚点（评分可比性一等键）+ N 计数门面。G0a 迁 hash/anchor，G0b 迁
event_log/effect/trial_counter/trial_recorder/events。

依赖闭环：全部在包内（含事件名真相源 qledger.events），对 quant_swarm 零依赖，
可被独立 import（G0 地基包）。旧路径 quant_swarm.core.events 为兼容 shim。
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
