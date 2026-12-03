#!/usr/bin/env python3
"""
标定容量曲线参数。

用法：
    python scripts/calibrate_capacity.py --min-sharpe 0.3

给定最小 Sharpe 阈值，反推容量曲线参数（capacity_half_life / decay_exponent）。
真实部署应接入实盘成交数据，本脚本用合成数据演示。
"""
import argparse
import sys
from pathlib import Path

import numpy as np

_SRC = Path(__file__).resolve().parent.parent / "src"
if _SRC.exists() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


def calibrate_from_synthetic(base_sharpe: float,
                              min_sharpe_threshold: float,
                              aum_levels: list) -> dict:
    """
    用合成数据标定容量曲线。

    对每个 AUM 档位，模拟"Sharpe 随 AUM 衰减"，
    反推 capacity_half_life 和 decay_exponent。
    """
    # 合成：Sharpe 随 AUM 平方根衰减
    # sharpe(aum) = base_sharpe / (1 + (aum / half_life)^0.5)
    aum_arr = np.array(aum_levels)
    # 模拟观测（加噪声）
    rng = np.random.default_rng(42)
    observed = base_sharpe / (1 + np.sqrt(aum_arr / 5e7))
    observed = observed + rng.normal(0, 0.02, len(observed))

    # 反推 half_life：用最小二乘拟合
    from scipy.optimize import curve_fit

    def model(aum, half_life, exp):
        return base_sharpe / (1 + (aum / half_life) ** exp)

    try:
        popt, _ = curve_fit(
            model, aum_arr, observed,
            p0=[5e7, 0.5], maxfev=5000,
        )
        half_life, exp = popt
    except Exception as e:
        print(f"[WARN] 拟合失败: {e}，用默认值")
        half_life, exp = 5e7, 0.5

    return {
        "base_sharpe": base_sharpe,
        "min_sharpe_threshold": min_sharpe_threshold,
        "capacity_half_life": float(half_life),
        "decay_exponent": float(exp),
        "aum_levels": aum_levels,
        "observed_sharpes": observed.tolist(),
        "fitted_sharpes": model(aum_arr, half_life, exp).tolist(),
    }


def main():
    parser = argparse.ArgumentParser(description="标定容量曲线参数")
    parser.add_argument("--base-sharpe", type=float, default=0.8,
                        help="小资金下的 Sharpe（默认 0.8）")
    parser.add_argument("--min-sharpe", type=float, default=0.3,
                        help="最小 Sharpe 阈值（默认 0.3）")
    parser.add_argument("--output", default=None,
                        help="输出 JSON 文件路径")
    args = parser.parse_args()

    # AUM 档位：1000万 / 5000万 / 1亿 / 2亿 / 5亿 / 10亿
    aum_levels = [1e7, 5e7, 1e8, 2e8, 5e8, 1e9]

    print(f"标定容量曲线:")
    print(f"  base_sharpe = {args.base_sharpe}")
    print(f"  min_sharpe_threshold = {args.min_sharpe}")
    print(f"  AUM 档位: {aum_levels}")

    result = calibrate_from_synthetic(
        args.base_sharpe, args.min_sharpe, aum_levels)

    print(f"\n拟合结果:")
    print(f"  capacity_half_life = {result['capacity_half_life']:.2e}")
    print(f"  decay_exponent = {result['decay_exponent']:.4f}")

    # 用拟合参数估计各档位 Sharpe
    from quant_swarm.core.cost import CapacityEstimator
    est = CapacityEstimator(min_sharpe_threshold=args.min_sharpe)
    report = est.estimate(
        base_sharpe=result["base_sharpe"],
        capacity_half_life=result["capacity_half_life"],
        decay_exponent=result["decay_exponent"],
    )
    print(f"\n容量档位: {report.tier.value}")
    print(f"  理由: {report.reason}")
    print(f"  各档位 Sharpe: {report.sharpe_at_boundaries}")

    # 输出 JSON
    if args.output:
        import json
        output = Path(args.output)
        output.write_text(json.dumps(result, indent=2, ensure_ascii=False),
                          encoding="utf-8")
        print(f"\n[OK] 结果已导出: {output}")


if __name__ == "__main__":
    main()