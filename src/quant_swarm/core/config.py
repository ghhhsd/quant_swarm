"""
core/config.py — 配置定义（唯一真相源，v4.2：暗箱收敛）。

v4.2 变更：
1. PROJECT_SUCCESS_CRITERIA 改为 FrozenProjectCriteria（frozen=True）。
2. INVARIANT_AGENT_PROMPTS 进哈希锁（content_hash 进事件流）。
3. mde_derivation 改为可重算脚本接口（不强制，但提供推导函数）。

三个暗箱的收敛难度：
- INVARIANT_AGENT_PROMPTS 哈希锁：易（静态内容 + content_hash）
- PROJECT_SUCCESS_CRITERIA 冻结+消融：中（frozen=True + 消融验证）
- mde_derivation 形式化：难（自然语言 → 可重算脚本，开放问题）
"""
from dataclasses import dataclass, asdict, replace, field
from typing import Dict, Any, Optional, List, Callable
import hashlib
import json
import time

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.events import CONFIG_VERSION_REGISTERED, CONFIG_VERSION_UPDATED, FAMILY_REGISTERED
# compute_hash 改为函数内延迟导入：模块级导入会经 core.invariant.__init__
# 触发 registry → core.config 的循环导入，导致 config 尚未定义 INVARIANT_CORE
# 就被 registry 读取。


# =============================================================================
# 1. 不变核心（Invariant Core）
# =============================================================================

INVARIANT_CORE: Dict[str, Any] = {
    "version": "ic-1.0.0",
    "risk_breaker": {
        "max_drawdown": 0.20,
        "max_leverage": 1.0,
        "max_position_pct": 0.10,
        "daily_loss_limit": 0.05,
    },
    "position_sizing": {
        "method": "equal_weight_capped",
        "max_single_position": 0.10,
        "min_position": 0.0,
        "rebalance_frequency": "daily",
    },
    "ast_whitelist": {
        "version": "wl-1.0.0",
        "allowed_nodes": [
            "Expression", "BinOp", "UnaryOp", "Call", "Name", "Load",
            "Constant", "Add", "Sub", "Mult", "Div", "USub", "UAdd",
            "Compare", "Lt", "Gt", "LtE", "GtE", "Eq", "NotEq",
            "BoolOp", "And", "Or", "IfExp",
        ],
        "allowed_funcs": [
            "ts_mean", "ts_std", "ts_sum", "ts_max", "ts_min", "ts_rank",
            "abs", "log", "sqrt", "sign", "clip", "rank", "zscore",
        ],
    },
}


# =============================================================================
# 2. 冻结阈值（Frozen Thresholds）
# =============================================================================

@dataclass(frozen=True)
class FrozenThresholds:
    """冻结阈值。frozen=True，运行期禁止修改。"""
    fdr_alpha: float = 0.10
    dsr_threshold: float = 0.95
    marginal_gain_threshold: float = 0.02
    min_oos_sharpe: float = 0.3
    novelty_semantic_dist: float = 0.30
    novelty_ast_dist: float = 0.25
    ablation_mde_large: float = 0.15
    ablation_mde_medium: float = 0.08
    ablation_mde_small: float = 0.05
    ablation_power: float = 0.80
    ablation_min_batches: int = 8
    ablation_alpha: float = 0.05
    effective_rank_threshold: float = 0.5
    max_condition_number: float = 10.0
    marginal_gain_fdr_alpha: float = 0.10
    crowding_reject_threshold: float = 0.6
    frozen: bool = True

    def __post_init__(self):
        if not self.frozen:
            raise ValueError("冻结阈值必须 frozen=True")
        if not (0 < self.fdr_alpha < 1):
            raise ValueError(f"fdr_alpha 必须在 (0,1)")
        if not (0 < self.dsr_threshold < 1):
            raise ValueError(f"dsr_threshold 必须在 (0,1)")
        if not (0 < self.marginal_gain_threshold < 1):
            raise ValueError("marginal_gain_threshold 必须在 (0,1)")
        if self.ablation_min_batches < 1:
            raise ValueError("ablation_min_batches 必须 >= 1")
        if not (0 < self.effective_rank_threshold <= 1):
            raise ValueError("effective_rank_threshold 必须在 (0,1]")
        if self.max_condition_number <= 1:
            raise ValueError("max_condition_number 必须 > 1")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def content_hash(self) -> str:
        from quant_swarm.core.invariant.hash import compute_hash
        return compute_hash(self.to_dict())


# =============================================================================
# 3. 全局配置（Kernel Config）
# =============================================================================

@dataclass(frozen=True)
class KernelConfig:
    """全局配置。frozen=True，构造后不可改。"""
    n_days: int = 1500
    n_assets: int = 200
    data_seed: int = 42
    max_evolution_rounds: int = 5
    token_budget_per_round: int = 200_000
    compute_budget_per_round: float = 600.0
    backtest_budget_per_round: int = 50
    oos_window: int = 252
    walk_forward_step: int = 63
    oos_train_window: int = 500
    search_batch_id: str = "batch_001"
    max_candidates: int = 50
    portfolio_weighting: str = "equal"
    portfolio_cost_scenario: str = "base"
    backtest_timeout_s: float = 30.0

    def __post_init__(self):
        if self.n_days < 100:
            raise ValueError(f"n_days 太小")
        if self.n_assets < 10:
            raise ValueError(f"n_assets 太小")
        if self.oos_window < 30:
            raise ValueError(f"oos_window 太小")
        if self.walk_forward_step < 1:
            raise ValueError("walk_forward_step 必须 >= 1")
        if self.max_candidates < 1:
            raise ValueError("max_candidates 必须 >= 1")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def content_hash(self) -> str:
        from quant_swarm.core.invariant.hash import compute_hash
        return compute_hash(self.to_dict())

    def with_overrides(self, **overrides) -> "KernelConfig":
        return replace(self, **overrides)


# =============================================================================
# 4. 族体系开放化（v3.8）
# =============================================================================

@dataclass
class FamilyDefinition:
    """族定义。"""
    family_name: str
    quota: int
    description: str = ""
    is_composite: bool = False


class FamilyRegistry:
    """族注册表（v3.8）。"""

    def __init__(self):
        # 静态族目录在模块导入期构造，读路径不需要事件日志；
        # 唯一写口 register() 在写入时显式接收事件日志。
        self._families: Dict[str, FamilyDefinition] = {
            "momentum": FamilyDefinition("momentum", 12, "动量族"),
            "value": FamilyDefinition("value", 12, "价值族"),
            "volatility": FamilyDefinition("volatility", 12, "波动族"),
            "liquidity": FamilyDefinition("liquidity", 7, "流动性族"),
            "higher_moment": FamilyDefinition("higher_moment", 8, "高阶矩族"),
            "microstructure": FamilyDefinition("microstructure", 8, "微观结构族"),
            "trend": FamilyDefinition("trend", 8, "趋势族"),
            "ml_synthesis": FamilyDefinition("ml_synthesis", 5, "ML 合成族",
                                             is_composite=True),
            "other": FamilyDefinition("other", 7, "其他"),
        }
        self._feature_to_family: Dict[str, str] = {}
        self._auto_map_features()

    def _auto_map_features(self) -> None:
        try:
            from quant_swarm.core.features import FEATURE_LIBRARY
            for name, spec in FEATURE_LIBRARY.items():
                self._feature_to_family[name] = spec.feature_type
        except ImportError:
            pass

    def register(self, family: FamilyDefinition,
                 approved_by: str,
                 *,
                 event_log: SqliteEventLog) -> None:
        if family.family_name in self._families:
            raise ValueError(f"族 {family.family_name} 已存在")
        self._families[family.family_name] = family
        event_log.append(FAMILY_REGISTERED, {
            "family_name": family.family_name,
            "quota": family.quota,
            "is_composite": family.is_composite,
            "approved_by": approved_by,
        })

    def get(self, family_name: str) -> Optional[FamilyDefinition]:
        return self._families.get(family_name)

    def get_quota(self, family_name: str) -> int:
        fam = self._families.get(family_name)
        return fam.quota if fam else self._families["other"].quota

    def get_quota_dict(self) -> Dict[str, int]:
        return {name: fam.quota for name, fam in self._families.items()}

    def auto_assign(self, code: str,
                    feature_usage: Optional[List[str]] = None) -> str:
        if code.strip().startswith("ml_synthesis("):
            return "ml_synthesis"
        if feature_usage:
            family_counts: Dict[str, int] = {}
            for feat in feature_usage:
                fam = self._feature_to_family.get(feat)
                if fam:
                    family_counts[fam] = family_counts.get(fam, 0) + 1
            if family_counts:
                return max(family_counts, key=family_counts.get)
        for feat_name, fam in self._feature_to_family.items():
            if feat_name in code:
                return fam
        return "other"


# =============================================================================
# 5. v4.2 新增：FrozenProjectCriteria（暗箱收敛 - 中等难度）
# =============================================================================

@dataclass(frozen=True)
class ProjectCriteria:
    """单个项目的成功判据。"""
    layer: str
    deadline_days: int
    metric: str
    threshold: float
    fallback: str
    frozen: bool = True

    def __post_init__(self):
        if not self.frozen:
            raise ValueError("ProjectCriteria 必须 frozen=True")
        if self.deadline_days < 1:
            raise ValueError("deadline_days 必须 >= 1")
        if not (0 < self.threshold < 1):
            raise ValueError("threshold 必须在 (0,1)")


@dataclass(frozen=True)
class FrozenProjectCriteria:
    """
    冻结的项目成功判据（v4.2）。

    与 FrozenThresholds 同等待遇：
    - frozen=True，运行期禁止修改
    - 修改需新的 FrozenProjectCriteria 实例 + 重新 commit
    - 消融验证：对比"不同阈值"在组合 PnL 上的差异
    """
    criteria: Dict[str, ProjectCriteria]
    frozen: bool = True

    def __post_init__(self):
        if not self.frozen:
            raise ValueError("FrozenProjectCriteria 必须 frozen=True")

    def get(self, layer: str) -> Optional[ProjectCriteria]:
        return self.criteria.get(layer)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "criteria": {k: asdict(v) for k, v in self.criteria.items()},
            "frozen": self.frozen,
        }

    def content_hash(self) -> str:
        from quant_swarm.core.invariant.hash import compute_hash
        return compute_hash(self.to_dict())


DEFAULT_PROJECT_CRITERIA = FrozenProjectCriteria(
    criteria={
        "C5.5_economic": ProjectCriteria(
            "C5.5_economic", 90, "portfolio_net_sharpe_delta",
            0.10, "archive",
        ),
        "C1.5_novelty": ProjectCriteria(
            "C1.5_novelty", 180, "hypothesis_duplicate_rate_delta",
            0.15, "archive",
        ),
        "C3+_crowding": ProjectCriteria(
            "C3+_crowding", 90, "internal_overlap_reduction",
            0.20, "archive",
        ),
        "C6_slow_loop": ProjectCriteria(
            "C6_slow_loop", 180, "approval_precision_delta",
            0.10, "archive",
        ),
        "L7_agent_evolution": ProjectCriteria(
            "L7_agent_evolution", 180, "codegen_pass_rate_delta",
            0.05, "archive",
        ),
        "C7_ml_synthesis": ProjectCriteria(
            "C7_ml_synthesis", 180, "portfolio_net_sharpe_delta",
            0.08, "archive",
        ),
    },
)


# =============================================================================
# 6. v4.2 新增：不变 Agent prompt 的哈希锁（暗箱收敛 - 易）
# =============================================================================

INVARIANT_AGENT_PROMPTS_HARDCODED = {
    "risk_guard": "你是风控纪律 Agent。检查回撤/杠杆/仓位，违反即拒绝。",
    "position_reviewer": "你是仓位审查 Agent。检查权重/换手/流动性。",
}


def compute_invariant_agent_prompts_hash() -> str:
    """计算不变 Agent prompt 的哈希（v4.2）。"""
    from quant_swarm.core.invariant.hash import compute_hash
    return compute_hash(INVARIANT_AGENT_PROMPTS_HARDCODED)


INVARIANT_AGENT_PROMPTS_HASH = compute_invariant_agent_prompts_hash()


def assert_invariant_agent_prompts_unchanged(candidate: dict) -> None:
    """校验候选产物未篡改不变 Agent prompt。"""
    from quant_swarm.core.invariant.hash import compute_hash
    candidate_hash = compute_hash(candidate)
    if candidate_hash != INVARIANT_AGENT_PROMPTS_HASH:
        raise ValueError(
            f"不变 Agent prompt 被篡改："
            f"期望 {INVARIANT_AGENT_PROMPTS_HASH[:12]}，"
            f"实际 {candidate_hash[:12]}"
        )


# =============================================================================
# 7. 可演化提示词 + Agent 能力矩阵
# =============================================================================

EVOLVABLE_AGENT_PROMPTS = {
    "analyst_technical": {"learnings": ""},
    "analyst_fundamental": {"learnings": ""},
    "debate_bull": {"learnings": ""},
    "debate_bear": {"learnings": ""},
    "codegen": {"learnings": ""},
}

AGENT_CAPABILITIES = {
    "narrator": {"llm_call", "narrative_propose"},
    "analyst_technical": {"llm_call", "shared_memory_read"},
    "analyst_fundamental": {"llm_call", "shared_memory_read"},
    "debate_bull": {"llm_call", "shared_memory_read"},
    "debate_bear": {"llm_call", "shared_memory_read"},
    "codegen": {"llm_call", "shared_memory_read", "dsl_generate"},
    "planner": {"llm_call", "shared_memory_read"},
    "causal_isolation": {"llm_call"},
    "semantic_probe": {"llm_call", "fact_check"},
    "nightly_attributor": {"llm_call", "grade_write"},
    "quarterly_reflector": {"llm_call", "prompt_propose"},
}

HETEROGENEITY_REQUIRED = {
    "semantic_probe": {"forbidden_same_as": "codegen"},
    "nightly_attributor": {"forbidden_same_as": "codegen"},
    "quarterly_reflector": {"forbidden_same_as": "codegen"},
}


def check_heterogeneity(role_a: str, provider_a: str,
                        role_b: str, provider_b: str) -> None:
    rule = HETEROGENEITY_REQUIRED.get(role_a, {})
    forbidden = rule.get("forbidden_same_as")
    if forbidden == role_b and provider_a == provider_b:
        raise ValueError(
            f"异构强制：{role_a} 与 {role_b} 必须不同 provider")


# =============================================================================
# 8. 全局单例
# =============================================================================

GLOBAL_THRESHOLDS = FrozenThresholds()
GLOBAL_KERNEL = KernelConfig()
GLOBAL_FAMILY_REGISTRY = FamilyRegistry()
GLOBAL_PROJECT_CRITERIA = DEFAULT_PROJECT_CRITERIA


# =============================================================================
# 9. 配置版本管理（v5.5 补齐：测试与 core.__init__ 引用的历史导出）
# =============================================================================

@dataclass(frozen=True)
class ConfigVersion:
    """一次配置版本记录。"""
    config_type: str
    version: str
    content_hash: str
    reason: str
    timestamp: float = field(default_factory=time.time)


class ConfigVersionManager:
    """记录三类配置（invariant_core / thresholds / kernel）的版本历史。

    每次注册写事件流，哈希用 core.invariant.hash.compute_hash 保证
    与不变核心同一口径。verify_no_invariant_change 校验 invariant_core
    的哈希从未偏离初始值。
    """

    def __init__(self, event_log: SqliteEventLog):
        self.event_log = event_log
        self._history: Dict[str, List[ConfigVersion]] = {}

    @staticmethod
    def _to_dict(config) -> dict:
        if hasattr(config, "to_dict"):
            return config.to_dict()
        if isinstance(config, dict):
            return config
        return asdict(config) if hasattr(config, "__dataclass_fields__") else str(config)

    def _register(self, config_type: str, config, reason: str) -> ConfigVersion:
        from quant_swarm.core.invariant.hash import compute_hash
        d = self._to_dict(config)
        version = ConfigVersion(
            config_type=config_type,
            version=f"v{len(self._history.get(config_type, [])) + 1}",
            content_hash=compute_hash(d),
            reason=reason,
        )
        self._history.setdefault(config_type, []).append(version)
        self.event_log.append(CONFIG_VERSION_REGISTERED, {
            "config_type": config_type, "version": version.version,
            "content_hash": version.content_hash, "reason": reason,
        })
        return version

    def register_initial(self, invariant_core, thresholds, kernel) -> None:
        self._register("invariant_core", invariant_core, "initial")
        self._register("thresholds", thresholds, "initial")
        self._register("kernel", kernel, "initial")

    def register_update(self, config_type: str, config, reason: str) -> ConfigVersion:
        from quant_swarm.core.invariant.hash import compute_hash
        d = self._to_dict(config)
        version = ConfigVersion(
            config_type=config_type,
            version=f"v{len(self._history.get(config_type, [])) + 1}",
            content_hash=compute_hash(d),
            reason=reason,
        )
        self._history.setdefault(config_type, []).append(version)
        self.event_log.append(CONFIG_VERSION_UPDATED, {
            "config_type": config_type, "version": version.version,
            "content_hash": version.content_hash, "reason": reason,
        })
        return version

    def get_history(self, config_type: str) -> List[ConfigVersion]:
        return list(self._history.get(config_type, []))

    def verify_no_invariant_change(self) -> List[str]:
        """返回不变核心发生变化的版本 reason 列表（空表示未变）。"""
        history = self._history.get("invariant_core", [])
        if not history:
            return []
        initial = history[0].content_hash
        return [v.reason for v in history[1:] if v.content_hash != initial]

# ============================================================================
# v5.6：级联升档冻结表（阶段 5 COLD_START/WARM/MATURE）
# ============================================================================
FROZEN_CASCADE_TIERS = {
    "cold_start": {
        "min_samples_for_classifier": 500,
        "dedup_threshold": 0.3,
        "min_subsample_ic": 0.01,
        "window_days": 120,
        "pool_size": 50,
        "frequency": "1d",
    },
    "warm": {
        "min_samples_for_classifier": 500,
        "dedup_threshold": 0.25,
        "min_subsample_ic": 0.015,
        "window_days": 500,
        "pool_size": 200,
        "frequency": "1d",
    },
    "mature": {
        "min_samples_for_classifier": 500,
        "dedup_threshold": 0.2,
        "min_subsample_ic": 0.02,
        "window_days": 1200,
        "pool_size": 500,
        "frequency": "1d",
    },
}


def cascade_tiers_hash() -> str:
    """级联升档判据的哈希锚点（写进 stage_upgraded 事件）。"""
    from quant_swarm.core.invariant.hash import compute_hash
    return compute_hash(FROZEN_CASCADE_TIERS)
