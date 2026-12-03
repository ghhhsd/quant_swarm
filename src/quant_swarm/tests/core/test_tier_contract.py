"""三层职责测试。"""
import pytest
from quant_swarm.core.storage import (
    StorageTier, TIER_CONTRACTS, get_tier_contract,
)


def test_tier_contracts_complete():
    """三层职责完整。"""
    assert len(TIER_CONTRACTS) == 3
    assert StorageTier.L0_FACT in TIER_CONTRACTS
    assert StorageTier.L1_MATERIALIZED in TIER_CONTRACTS
    assert StorageTier.L2_DERIVED in TIER_CONTRACTS


def test_l0_immutable():
    """L0 不可重建。"""
    c = get_tier_contract(StorageTier.L0_FACT)
    assert c.mutability == "append_only"
    assert "不可重建" in c.rebuild_source


def test_l1_partition_immutable():
    """L1 分区级不可变。"""
    c = get_tier_contract(StorageTier.L1_MATERIALIZED)
    assert c.mutability == "partition_immutable"
    assert "可重放" in c.rebuild_source


def test_l2_rebuildable():
    """L2 可重建。"""
    c = get_tier_contract(StorageTier.L2_DERIVED)
    assert c.mutability == "rebuildable"
    assert "重建" in c.failure_semantics