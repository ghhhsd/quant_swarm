"""
v5.x 入库侧防冗余 / FDR / 容量权重 断言测试。

覆盖三处修正：
1. 入库侧防冗余门（DiversityGate）——结构近重复 / 收益共拥挤 / 子集有效秩塌缩；
2. statistical.py 的 BH-FDR 真正对批次 p 值序列做校正（非 p <= alpha 单点）；
3. 经济性硬门 → 生命周期容量权重连续回写。
"""
import numpy as np
import pytest

from quant_swarm.main_tier.l5_vag.diversity_gate import DiversityGate
from quant_swarm.main_tier.l5_vag.marginal import MarginalGainChecker
from quant_swarm.main_tier.l6_skillstore.factor_lifecycle import FactorLifecycleManager
from quant_swarm.core.event_log import SqliteEventLog


# ---------------------------------------------------------------------------
# 1) DiversityGate 入库侧防冗余
# ---------------------------------------------------------------------------
def test_diversity_structural_near_duplicate(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    gate = DiversityGate(event_log=log)
    # 近重复：仅调参（常数不同）应被判结构距离过近
    verdict = gate.check(
        candidate_code="ts_mean(returns, 20)",
        candidate_returns=None,
        pool_expressions=["ts_mean(returns, 21)"],
        candidate_sharpe=0.3,
        pool_sharpes={"ts_mean(returns, 21)": 0.3},
    )
    assert not verdict.ok
    assert verdict.constraint == "structural"
    assert len(log.query("diversity_rejected")) == 1


def test_diversity_correlation_crowding(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    gate = DiversityGate(event_log=log)
    rng = np.random.default_rng(0)
    base = rng.normal(0, 0.01, 300)
    cand = base + rng.normal(0, 0.0005, 300)  # 高度相关
    verdict = gate.check(
        candidate_code="ts_rank(close, 10)",
        candidate_returns=cand,
        pool_expressions=["ts_std(volume, 20)"],  # 结构上明显不同
        pool_returns={"ts_std(volume, 20)": base},
        candidate_sharpe=0.5,
        pool_sharpes={"ts_std(volume, 20)": 0.5},
    )
    assert not verdict.ok
    assert verdict.constraint == "correlation"


def test_diversity_effective_rank_collapse(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    gate = DiversityGate(event_log=log)
    rng = np.random.default_rng(1)
    # 构造 pairwise 相关都低于 0.85、但整体有效秩塌缩的收益矩阵：
    # 各因子 = 公共因子 c + 独立小噪声，两两相关 ~ 0.7，有效秩接近 1。
    c = rng.normal(0, 0.01, 300)
    n_factors = 6
    series = [c + rng.normal(0, 0.008, 300) for _ in range(n_factors)]
    pool_returns = {f"f{i}": series[i] for i in range(n_factors)}
    verdict = gate.check(
        candidate_code="ts_sum(pe_ratio, 40)",
        candidate_returns=c + rng.normal(0, 0.008, 300),
        pool_expressions=list(pool_returns.keys()),
        pool_returns=pool_returns,
        candidate_sharpe=0.5,
        pool_sharpes={k: 0.5 for k in pool_returns},
    )
    # 7 个 pairwise 相关 ~0.7 的因子，有效秩比例 < 0.5，应被有效秩/条件数拒
    assert not verdict.ok
    assert verdict.constraint in ("effective_rank", "condition_number")
    assert verdict.effective_rank is not None


def test_diversity_ok_on_distinct(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    gate = DiversityGate(event_log=log)
    rng = np.random.default_rng(2)
    pool_returns = {
        f"f{i}": rng.normal(0, 0.01, 300) for i in range(3)
    }
    verdict = gate.check(
        candidate_code="ts_sum(pe_ratio, 40)",
        candidate_returns=rng.normal(0, 0.01, 300),
        pool_expressions=list(pool_returns.keys()),
        pool_returns=pool_returns,
        candidate_sharpe=0.5,
        pool_sharpes={k: 0.5 for k in pool_returns},
    )
    assert verdict.ok
    assert verdict.constraint == "none"


# ---------------------------------------------------------------------------
# 2) 边际增益 BH-FDR 真正接线
# ---------------------------------------------------------------------------
def test_marginal_fdr_uses_flags_not_single_point(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    checker = MarginalGainChecker(
        threshold=0.02, use_fdr=True, fdr_alpha=0.10, event_log=log,
    )
    # 构造一批 p 值，其中末尾（本候选）即便 < alpha，也应服从 BH 排序结果
    # 这里 batch p 值都很大 → 本候选 flag 应为 False（BH 不通过）
    batch_p = [0.9, 0.8, 0.7, 0.6]
    result = checker.check(
        existing_codes=[], new_code="c",
        portfolio_sharpe_fn=lambda codes: 0.5,
        batch_marginal_gains=batch_p, current_index=3,
    )
    # 单点 gain 0.5 >= 0.02 通过，但 BH-FDR 校正后应拒绝
    assert not result.passed
    assert "BH-FDR" in result.reason


def test_marginal_gain_pvalue_returns_float(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    checker = MarginalGainChecker(event_log=log)
    rng = np.random.default_rng(3)
    base = rng.normal(0, 0.01, 300)
    extra = rng.normal(0.001, 0.01, 300)

    def returns_fn(codes):
        return base + extra if codes else base

    p = checker.marginal_gain_pvalue(returns_fn, [], "new")
    assert p is not None
    assert 0.0 <= p <= 1.0


# ---------------------------------------------------------------------------
# 3) 容量权重连续回写
# ---------------------------------------------------------------------------
def test_capacity_weight_apply(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    mgr = FactorLifecycleManager(event_log=log)
    mgr.register("f1")
    mgr.apply_capacity_weight("f1", 0.6, capacity_status="healthy")
    assert mgr.get_weight_multiplier("f1") == pytest.approx(0.6)
    # 事件化：投影层可见
    assert len(log.query("factor_weight_updated")) == 1


def test_capacity_weight_clamped(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    mgr = FactorLifecycleManager(event_log=log)
    mgr.register("f1")
    mgr.apply_capacity_weight("f1", 2.5)  # 越界 → clamp 到 1.0
    assert mgr.get_weight_multiplier("f1") == 1.0
    mgr.apply_capacity_weight("f1", -0.3)  # 越界 → clamp 到 0.0
    assert mgr.get_weight_multiplier("f1") == 0.0
