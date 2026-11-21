"""
三层职责定义（v4.0 存储层协议）。

关键设计：
1. L0 事实层：events.jsonl 段文件 + 链头。只追加，不可改。不可重建。
2. L1 物化层：Parquet 面板、因子库、冻结产物。分区级不可变。可从 L0 重放。
3. L2 派生层：DuckDB 索引、投影视图、报表。随时可删可重建。

规则：
- 任何模块不得直接 write_parquet / 追加事件，一律走提交器。
- 判定"某日期分区存在"的唯一标准是提交标记，不是文件存在。
"""
from enum import Enum
from dataclasses import dataclass


class StorageTier(str, Enum):
    """存储层。"""
    L0_FACT = "l0_fact"           # 事实层
    L1_MATERIALIZED = "l1_materialized"  # 物化层
    L2_DERIVED = "l2_derived"     # 派生层


@dataclass(frozen=True)
class TierContract:
    """层契约。"""
    tier: StorageTier
    content: str            # 内容描述
    mutability: str         # "append_only" / "partition_immutable" / "rebuildable"
    unique_writer: str      # 唯一写入者
    rebuild_source: str     # 重建来源
    failure_semantics: str  # 失败语义


TIER_CONTRACTS = {
    StorageTier.L0_FACT: TierContract(
        tier=StorageTier.L0_FACT,
        content="events.jsonl 段文件 + 链头",
        mutability="append_only",
        unique_writer="提交器（单写者）",
        rebuild_source="不可重建（唯一事实源）",
        failure_semantics="断链=事故，停止主链",
    ),
    StorageTier.L1_MATERIALIZED: TierContract(
        tier=StorageTier.L1_MATERIALIZED,
        content="Parquet 面板、因子库、冻结产物",
        mutability="partition_immutable",
        unique_writer="各计算模块经提交器",
        rebuild_source="可从 L0 + 原始数据重放（可重放）",
        failure_semantics="缺失=可重算，不阻塞审计",
    ),
    StorageTier.L2_DERIVED: TierContract(
        tier=StorageTier.L2_DERIVED,
        content="DuckDB 索引、投影视图、报表",
        mutability="rebuildable",
        unique_writer="投影任务",
        rebuild_source="从 L0/L1 全量重建",
        failure_semantics="损坏=重建，零风险",
    ),
}


def get_tier_contract(tier: StorageTier) -> TierContract:
    """获取层契约。"""
    return TIER_CONTRACTS[tier]