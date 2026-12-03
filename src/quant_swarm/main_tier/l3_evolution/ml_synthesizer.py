"""
LightGBM 非线性合成（v3.6 P2：候选层）。

借鉴经典量化流水线的 ML 因子挖掘：
1. 用 LightGBM 回归模型，把多个基础因子非线性合成为一个新因子。
2. 提供的是"特征空间"的非线性组合——能发现 LLM 可能想不到的交互项。

为什么是候选层（C7）：
- LightGBM 是黑盒，可解释性弱，与"叙事预承诺"原则冲突。
- 必须经消融验证。如果它在组合 PnL 上无显著增益，按纪律应停留在候选层。
- 不能替代 LLM 生成，只能作为"演化算子"的一种补充。

关键约束：
1. 训练/测试分割必须严格（防数据泄露）。
2. 必须有最小样本量（否则 LightGBM 过拟合）。
3. 必须有特征重要性输出（供审计）。
"""
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any, Tuple
import numpy as np

from quant_swarm.main_tier.l3_evolution.factor import Factor
from quant_swarm.core.backtest import PanelData, FactorEvaluator
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import ML_SYNTHESIS_COMPLETED

@dataclass
class MLSynthesisResult:
    """ML 合成结果。"""
    ok: bool
    factor: Optional[Factor] = None
    feature_importance: Dict[str, float] = field(default_factory=dict)
    train_score: float = 0.0
    test_score: float = 0.0
    n_train_samples: int = 0
    n_test_samples: int = 0
    reason: Optional[str] = None


class MLSynthesizer:
    """
    LightGBM 非线性合成器。

    流程：
    1. 输入 N 个精英因子 + 未来收益
    2. 构造特征矩阵（N 个因子的面板值）
    3. 时间序列分割（前 80% 训练，后 20% 测试）
    4. 训练 LightGBM 回归
    5. 用模型预测得到合成因子值
    6. 把合成因子包装成 Factor（code 用 "ml_synthesis(...)" 标记）
    """

    def __init__(self,
                 n_estimators: int = 100,
                 max_depth: int = 5,
                 learning_rate: float = 0.05,
                 min_samples_train: int = 500,
                 event_log: Optional[EventLog] = None):
        self.n_estimators = n_estimators
        self.max_depth = max_depth
        self.learning_rate = learning_rate
        self.min_samples_train = min_samples_train
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def synthesize(self, factors: List[Factor],
                   panel: PanelData,
                   forward_returns: np.ndarray,
                   new_fid: str = "ml_synth_001") -> MLSynthesisResult:
        """
        合成非线性因子。

        factors：N 个精英因子（至少 3 个）
        panel：面板数据（用于求值因子）
        forward_returns：(T, A) 未来收益
        """
        # 1. 先校验调用方输入，再检查可选依赖（避免用缺依赖掩盖输入错误）
        if len(factors) < 3:
            return MLSynthesisResult(
                ok=False, reason=f"因子数 {len(factors)} < 3，无法合成",
            )
        try:
            import lightgbm as lgb
        except ImportError:
            return MLSynthesisResult(
                ok=False, reason="lightgbm 未安装（pip install lightgbm）",
            )

        # 2. 求值所有因子，构造特征矩阵
        evaluator = FactorEvaluator(panel)
        try:
            feature_arrays = [evaluator.evaluate(f.code) for f in factors]
        except Exception as e:
            return MLSynthesisResult(
                ok=False, reason=f"因子求值失败: {e}",
            )

        # 3. 展平为样本（去掉 NaN 行）
        T, A = feature_arrays[0].shape
        X = np.stack([arr.flatten() for arr in feature_arrays], axis=1)
        y = forward_returns.flatten()
        valid_mask = ~np.isnan(X).any(axis=1) & ~np.isnan(y)
        X = X[valid_mask]
        y = y[valid_mask]

        if len(X) < self.min_samples_train:
            return MLSynthesisResult(
                ok=False,
                reason=f"样本数 {len(X)} < {self.min_samples_train}",
            )

        # 4. 时间序列分割（前 80% 训练，后 20% 测试）
        n_train = int(len(X) * 0.8)
        X_train, X_test = X[:n_train], X[n_train:]
        y_train, y_test = y[:n_train], y[n_train:]

        # 5. 训练 LightGBM
        train_data = lgb.Dataset(X_train, label=y_train)
        params = {
            "objective": "regression",
            "metric": "rmse",
            "n_estimators": self.n_estimators,
            "max_depth": self.max_depth,
            "learning_rate": self.learning_rate,
            "verbose": -1,
        }
        try:
            model = lgb.train(params, train_data)
        except Exception as e:
            return MLSynthesisResult(
                ok=False, reason=f"LightGBM 训练失败: {e}",
            )

        # 6. 评估
        train_pred = model.predict(X_train)
        test_pred = model.predict(X_test)
        train_score = float(np.corrcoef(train_pred, y_train)[0, 1])
        test_score = float(np.corrcoef(test_pred, y_test)[0, 1])

        # 7. 过拟合检查
        if train_score - test_score > 0.3:
            return MLSynthesisResult(
                ok=False,
                reason=f"过拟合：train {train_score:.3f} - test "
                       f"{test_score:.3f} > 0.3",
                train_score=train_score, test_score=test_score,
            )

        # 8. 特征重要性
        importance = model.feature_importance(importance_type="gain")
        feature_importance = {
            f.fid: float(importance[i] / (importance.sum() + 1e-9))
            for i, f in enumerate(factors)
        }

        # 9. 用模型预测全样本，得到合成因子值
        X_full = np.stack([arr.flatten() for arr in feature_arrays], axis=1)
        valid_full = ~np.isnan(X_full).any(axis=1)
        predictions = np.full(len(X_full), np.nan)
        predictions[valid_full] = model.predict(X_full[valid_full])
        synthesized = predictions.reshape(T, A)

        # 10. 包装成 Factor
        code = (
            f"ml_synthesis({','.join(f.fid for f in factors)})"
        )
        factor = Factor(
            fid=new_fid,
            family="ml_synthesis",
            code=code,
            ast_depth=1,  # 合成因子的 AST 深度视为 1（它引用了 N 个因子）
            parent_fids=tuple(f.fid for f in factors),
        )

        self.event_log.append(ML_SYNTHESIS_COMPLETED, {
            "new_fid": new_fid,
            "parent_fids": [f.fid for f in factors],
            "n_train": n_train,
            "n_test": len(X) - n_train,
            "train_score": train_score,
            "test_score": test_score,
            "feature_importance": feature_importance,
        })

        return MLSynthesisResult(
            ok=True,
            factor=factor,
            feature_importance=feature_importance,
            train_score=train_score,
            test_score=test_score,
            n_train_samples=n_train,
            n_test_samples=len(X) - n_train,
        )