"""复权因子推导（v6.24，向量化实现）。

背景：项目此前依赖智兔 `fr`（等比前复权）与腾讯 `qfq`，自身没有复权实现。
腾讯等差复权在高分红老股 2014~2018 出现过负价坑。本模块用「原始价 + 除权事件」
自行推导复权因子，口径可审计、可跨源对拍。

标准等比复权公式（每个除权除息事件 e）：

    ratio_e = (P_prev - D + P_allot * R_allot) / (P_prev * (1 + B + R_allot))

    P_prev   除权前一交易日收盘价（不复权）
    D        每股现金分红（税前）
    B        每股送股比例
    R_allot  每股配股比例
    P_allot  配股价

前复权 qfq（以最新为基准，历史价被压低）：
    factor[t] = ∏ { ratio_e : eff_date(e) >  date(t) } = total / cum_incl(t)
后复权 bqfq（以最早为基准，后续价被放大）：
    factor[t] = ∏ { 1 / ratio_e : eff_date(e) <= date(t) } = cum_inv(t)

**重要约束：10 年滚动窗口下只能用后复权。**
同花顺 dump 只给约 10 年，窗口起点之前的历史事件算不出 P_prev（前收盘价不在数据里）。
前复权需要「全部后续事件」，而后复权只需要「窗口内已发生事件」，因此在截断窗口下
后复权是唯一自洽的口径。两者对**收益率**等价，对价格绝对水平不等价。

除权日对齐：ex_date 可能落在非交易日（周末/节假日），除权实际发生于其后第一个
交易日，故用 join_asof(strategy="forward") 把事件映射到 >= ex_date 的首个交易日。

纪律：
    1. 只对价格列复权；volume / amount 保持真实成交值。
    2. P_prev 缺失或 ratio 越界 (0, 1] 的事件跳过并计入 skipped，不静默猜测。
    3. 不做跨股票的任何归一化，因子按 asset 独立推导。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import polars as pl

PRICE_COLS = ("open", "high", "low", "close")

EVENT_COLS = (
    "asset",
    "ex_date",
    "dividend_per_share",
    "per_share_bonus",
    "allotment_ratio",
    "allotment_price",
)

METHODS = ("qfq", "bqfq")


@dataclass
class AdjustStats:
    """复权推导统计，用于可观测与测试断言。"""

    assets: int = 0
    events_in: int = 0
    events_used: int = 0
    events_skipped: int = 0
    rows: int = 0


def _normalize_events(events: pl.DataFrame) -> pl.DataFrame:
    """补齐可选事件列，缺列按 0 处理（只给分红、不给送配是常态）。"""
    for req in ("asset", "ex_date"):
        if req not in events.columns:
            raise ValueError(f"事件表缺少必需列 {req!r}；实际列 {events.columns}")
    out = events
    for c in EVENT_COLS:
        if c not in out.columns:
            out = out.with_columns(pl.lit(0.0).alias(c))
    return out.select(list(EVENT_COLS))


def event_ratios(
    prices: pl.DataFrame,
    events: pl.DataFrame,
) -> tuple[pl.DataFrame, AdjustStats]:
    """把事件映射到生效交易日并算出等比调整比率。

    prices: asset / date / close（不复权）
    events: EVENT_COLS

    返回 (asset, ex_date, eff_date, ratio)，eff_date 为实际生效的交易日。
    """
    stats = AdjustStats(assets=prices["asset"].n_unique() if prices.height else 0)
    schema = {"asset": pl.String, "ex_date": pl.Date, "eff_date": pl.Date, "ratio": pl.Float64}
    if prices.height == 0 or events.height == 0:
        return pl.DataFrame(schema=schema), stats

    px = (
        prices.select(["asset", "date", "close"])
        .sort(["asset", "date"])
        .with_columns(pl.col("close").shift(1).over("asset").alias("p_prev"))
    )

    ev = _normalize_events(events)
    stats.events_in = ev.height

    # 事件 -> 首个 >= ex_date 的交易日（forward）
    mapped = ev.sort(["asset", "ex_date"]).join_asof(
        px.sort(["asset", "date"]),
        left_on="ex_date",
        right_on="date",
        by="asset",
        strategy="forward",
    )

    # 比率
    mapped = mapped.with_columns(
        pl.when(
            pl.col("p_prev").is_not_null()
            & (pl.col("p_prev") > 0)
            & pl.col("date").is_not_null()
        )
        .then(
            (pl.col("p_prev")
             - pl.col("dividend_per_share").fill_null(0.0)
             + pl.col("allotment_price").fill_null(0.0) * pl.col("allotment_ratio").fill_null(0.0))
            / (pl.col("p_prev")
               * (1.0
                  + pl.col("per_share_bonus").fill_null(0.0)
                  + pl.col("allotment_ratio").fill_null(0.0)))
        )
        .otherwise(None)
        .alias("ratio")
    )

    # 只保留合理比率；超出 (0, 1] 视为数据异常
    valid = mapped.filter(
        pl.col("ratio").is_not_null()
        & (pl.col("ratio") > 0.0)
        & (pl.col("ratio") <= 1.0 + 1e-9)
        & pl.col("date").is_not_null()
    )
    stats.events_used = valid.height
    stats.events_skipped = stats.events_in - stats.events_used

    out = valid.select([
        pl.col("asset"),
        pl.col("ex_date"),
        pl.col("date").alias("eff_date"),
        pl.col("ratio"),
    ])
    return out, stats


def build_factors(
    prices: pl.DataFrame,
    events: pl.DataFrame,
    method: Literal["qfq", "bqfq"] = "bqfq",
) -> tuple[pl.DataFrame, AdjustStats]:
    """生成逐日复权因子。factor 乘到原始价即得复权价。

    默认 bqfq（后复权）—— 10 年滚动窗口下唯一自洽的口径，见模块 docstring。
    """
    if method not in METHODS:
        raise ValueError(f"method 只支持 {METHODS}，收到 {method!r}")

    ratios, stats = event_ratios(prices, events)
    out_schema = {"asset": pl.String, "date": pl.Date, "factor": pl.Float64}

    if prices.height == 0:
        return pl.DataFrame(schema=out_schema), stats

    px = prices.select(["asset", "date"]).sort(["asset", "date"])

    if ratios.height == 0:
        stats.rows = px.height
        return px.with_columns(pl.lit(1.0).alias("factor")).select(["asset", "date", "factor"]), stats

    # 事件挂到生效日（同日多事件则复合）
    per_day = (
        ratios.group_by(["asset", "eff_date"])
        .agg(pl.col("ratio").product().alias("ratio"))
        .rename({"eff_date": "date"})
    )

    joined = (
        px.join(per_day, on=["asset", "date"], how="left")
        .sort(["asset", "date"])
        .with_columns(pl.col("ratio").fill_null(1.0))
    )

    if method == "bqfq":
        # 后复权：累乘 1/ratio（已发生的全部事件）
        joined = joined.with_columns(
            (pl.lit(1.0) / pl.col("ratio")).cum_prod().over("asset").alias("factor")
        )
    else:
        # 前复权：total / cum_incl
        joined = joined.with_columns([
            pl.col("ratio").cum_prod().over("asset").alias("cum_incl"),
            pl.col("ratio").cum_prod().over("asset").last().over("asset").alias("total"),
        ])
        joined = joined.with_columns((pl.col("total") / pl.col("cum_incl")).alias("factor"))

    stats.rows = joined.height
    return joined.select(["asset", "date", "factor"]), stats


def apply_adjust(
    prices: pl.DataFrame,
    factors: pl.DataFrame,
    price_cols: tuple[str, ...] = PRICE_COLS,
) -> pl.DataFrame:
    """把复权因子乘到价格列。volume / amount 原样保留。"""
    cols = [c for c in price_cols if c in prices.columns]
    if not cols:
        raise ValueError(f"prices 里没有可复权的价格列，实际列 {prices.columns}")
    j = prices.join(factors, on=["asset", "date"], how="left").with_columns(
        pl.col("factor").fill_null(1.0)
    )
    j = j.with_columns([(pl.col(c) * pl.col("factor")).alias(c) for c in cols])
    return j.drop("factor")
