"""
配置层测试（v3.1 九条纪律）。

1. 不变核心只定义值（不重复哈希计算）
2. 冻结阈值 frozen=True
3. 冻结阈值 commit 含推导依据
4. 冻结阈值二次 commit 被拒
5. 全局配置 frozen=True
6. 全局配置 with_overrides 产生新实例
7. 全局配置修改需调用方注册版本
8. ConfigVersionManager 记录三类配置
9. 校验不变核心从未修改
"""
import pytest

from quant_swarm.core.config import (
    INVARIANT_CORE, FrozenThresholds, KernelConfig,
    GLOBAL_THRESHOLDS, GLOBAL_KERNEL, ConfigVersionManager,
)
from quant_swarm.core.invariant import compute_hash, InvariantRegistry
from quant_swarm.core.threshold_commit import (
    ThresholdCommitter, ThresholdDerivation, ThresholdViolation,
)


def test_config_no_duplicate_hash():
    import quant_swarm.core.config as config_mod
    assert not hasattr(config_mod, "compute_invariant_hash")
    assert not hasattr(config_mod, "INVARIANT_CORE_HASH")


def test_invariant_core_defined():
    assert "version" in INVARIANT_CORE
    assert "risk_breaker" in INVARIANT_CORE
    assert "position_sizing" in INVARIANT_CORE
    assert "ast_whitelist" in INVARIANT_CORE
    assert INVARIANT_CORE["version"] == "ic-1.0.0"


def test_invariant_registry_uses_unique_hash(tmp_event_log, ):
    registry = InvariantRegistry(event_log=tmp_event_log)
    core = registry.get(log_access=False)
    assert compute_hash(core) == registry.get_hash()


def test_frozen_thresholds_validation():
    th = FrozenThresholds()
    assert th.frozen
    with pytest.raises(ValueError):
        FrozenThresholds(frozen=False)
    with pytest.raises(ValueError):
        FrozenThresholds(fdr_alpha=1.5)


def test_threshold_commit_with_derivation(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    committer = ThresholdCommitter(log)
    th = FrozenThresholds()
    derivation = ThresholdDerivation(
        budget_n=50, acceptable_fdr=0.10, acceptable_dsr=0.95,
        calibration_note="首轮",
    )
    committed = committer.commit(th, derivation)
    assert committed.commit_hash
    assert committed.derivation.budget_n == 50
    assert committed.verify_integrity()
    events = log.query("threshold_committed")
    assert len(events) == 1


def test_threshold_commit_once(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    committer = ThresholdCommitter(log)
    th = FrozenThresholds()
    d = ThresholdDerivation(50, 0.10, 0.95)
    committer.commit(th, d)
    with pytest.raises(ThresholdViolation):
        committer.commit(th, d)


def test_kernel_frozen():
    config = KernelConfig()
    with pytest.raises(Exception):
        config.n_days = 9999


def test_kernel_with_overrides():
    config = KernelConfig()
    new_config = config.with_overrides(n_days=2000)
    assert config.n_days == 1500
    assert new_config.n_days == 2000
    assert config is not new_config


def test_kernel_validation():
    with pytest.raises(ValueError):
        KernelConfig(n_days=10)


def test_config_version_manager(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    mgr = ConfigVersionManager(log)
    mgr.register_initial(INVARIANT_CORE, FrozenThresholds(), KernelConfig())

    for config_type in ["invariant_core", "thresholds", "kernel"]:
        history = mgr.get_history(config_type)
        assert len(history) == 1
        assert history[0].reason == "initial"

    mgr.register_update("kernel", {"n_days": 2000}, "test update")
    assert len(mgr.get_history("kernel")) == 2
    assert len(log.query("config_version_registered")) == 3
    assert len(log.query("config_version_updated")) == 1


def test_config_version_invariant_unchanged(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    mgr = ConfigVersionManager(log)
    mgr.register_initial(INVARIANT_CORE, FrozenThresholds(), KernelConfig())
    errors = mgr.verify_no_invariant_change()
    assert not errors


def test_hash_nested_order():
    core_a = {"a": {"x": 1, "y": 2}, "b": 3}
    core_b = {"b": 3, "a": {"y": 2, "x": 1}}
    assert compute_hash(core_a) == compute_hash(core_b)