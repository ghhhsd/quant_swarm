"""
每日增量拉取 + 融合追加（v5.13，定时任务 4.1）。

每天拉各数据源最近 N 个交易日的增量数据，融合成 fused 表并**追加式**
写入（只写 fused 表尚不存在的新交易日分区，旧分区不动）。

设计：
- 增量范围：最近 10 个交易日（覆盖周末/节假日导致的少拉），足够补齐
  每日新增的 1~5 个交易日。
- 融合前先读回 fused 表已有的日期集合，只对"新日期"做增量融合，避免
  重复处理旧数据（也避免分区冲突）。
- 各源额度/限制：腾讯（640 根/次，无日额度）、baostock（无硬额度）、
  FTShare（分页）、东财资金流（120 天上限）——增量 10 天远小于所有上限。

用法：
    python scripts/fetch_incremental.py              # 拉最近 10 交易日增量
    python scripts/fetch_incremental.py --days 5     # 只拉最近 5 个交易日
    python scripts/fetch_incremental.py --dry-run    # 只拉不落盘
"""
import argparse
import sys
from datetime import datetime, timedelta

import polars as pl

from quant_swarm.core.data import DataLayout, IngestPipeline
from quant_swarm.core.data.aligner import MultiSourceAligner
from quant_swarm.core.data.tencent_source import TencentDataSource
from quant_swarm.core.data.baostock_source import BaostockDataSource
from quant_swarm.core.data.ftshare_source import FTShareDataSource
from quant_swarm.core.data.eastmoney_flow_source import EastmoneyFlowDataSource
from quant_swarm.core.data.parquet_source import ParquetDataSource
from quant_swarm.core.event_log import SqliteEventLog

FUSED_SOURCE_ID = "fused"

# v6.4 续（2026-12-01）：增量融合必须保持 fused 的 21 列契约。
# 财报是季频 PIT，增量窗口内通常无新披露，但不能传"无 schema 的空表"——
# aligner 按 aux_df.columns 决定 join 哪些列，空表会让 5 个财报列整列丢失，
# 追加进 fused 后与主表 schema 不一致（load_parquet 直接 ColumnNotFound）。
# 用带 schema 的空表：列在、值为空，符合"稀疏不 ffill"纪律。
_FUNDAMENTAL_SCHEMA = {
    "date": pl.Date,
    "asset": pl.String,
    "announce_date": pl.Date,
    "report_date": pl.Date,
    "roe": pl.Float64,
    "gross_margin": pl.Float64,
    "yoy_revenue_growth": pl.Float64,
}


def _empty_fundamental() -> pl.DataFrame:
    """带完整 schema 的空财报表（财报季频，增量窗口无新披露时用）。"""
    return pl.DataFrame(schema=_FUNDAMENTAL_SCHEMA)


DEFAULT_CODES = [
    "300308", "300502", "688825", "688256", "300750", "300394",
    "688981", "002384", "300476", "601138", "002463", "603986",
    "300059", "601899", "688012", "600183", "688347", "000725",
    "688041", "688008", "688498", "002475", "002242", "002371",
    "600036", "300604", "603259", "600487", "600519", "600410",
]

# v6.5 修复（2026-12-02）：腾讯多日区间查询在收盘后可能只对少数标的返回
# 最新交易日行情（12-01 实测 3/30，12-02 实测 11/30），直接落盘会形成
# 残缺分区；append_partitioned 只写不存在分区，残缺分区会锁死回填。
# 新交易日一律用单日精确区间重拉，并在落盘前做覆盖率断言。
MIN_NEW_DAY_COVERAGE = 0.9


def refetch_new_days(price_df: pl.DataFrame, existing_dates: set,
                     codes: list, source_factory) -> pl.DataFrame:
    """新交易日逐日精确重拉腾讯价量；覆盖率不足则拒绝返回。"""
    if price_df.height == 0:
        return price_df
    new_dates = [d for d in price_df["date"].unique().to_list()
                 if d not in existing_dates]
    if not new_dates:
        return price_df

    frames = []
    for d in new_dates:
        day = d.isoformat() if hasattr(d, "isoformat") else str(d)[:10]
        precise = source_factory().load_history(
            codes, start=day, end=day, adjust="qfq"
        )
        multi = price_df.filter(pl.col("date") == d)
        if precise.height >= multi.height:
            frames.append(precise)
        else:
            print(f"[warn] {day} 单日精确拉取 {precise.height} 行 < 多日区间 "
                  f"{multi.height} 行，回退多日结果")
            frames.append(multi)

    old = price_df.filter(pl.col("date").is_in(existing_dates))
    merged = pl.concat([old, *frames], how="vertical") if frames else old

    min_rows = max(1, int(len(codes) * MIN_NEW_DAY_COVERAGE))
    for d in new_dates:
        day = d.isoformat() if hasattr(d, "isoformat") else str(d)[:10]
        n = merged.filter(pl.col("date") == d).height
        if n < min_rows:
            raise RuntimeError(
                f"{day} 价量覆盖率不足：{n}/{len(codes)} 行 < 阈值 {min_rows}，"
                f"拒绝落盘（防止残缺分区锁死回填）"
            )
        print(f"覆盖率校验：{day} {n}/{len(codes)} 行")
    return merged.sort(["date", "asset"])


def _days_ago_str(days: int) -> str:
    return (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def fetch_incremental(days: int = 10, dry_run: bool = False,
                      *, event_log) -> int:
    layout = DataLayout().ensure_dirs()
    pipeline = IngestPipeline(layout, event_log=event_log)
    start = _days_ago_str(days + 3)  # 多留 3 天缓冲，覆盖停牌/节假日
    end = _today_str()

    print(f"增量区间：{start} ~ {end}（最近 {days} 交易日）")

    # 1) 拉取各源增量
    print("[1/4] 拉腾讯价量增量...")
    tencent = TencentDataSource(request_interval=0.8, max_retries=2,
                               event_log=event_log)
    price_df = tencent.load_history(DEFAULT_CODES, start=start,
                                    end=end, adjust="qfq")

    print("[2/4] 拉 baostock 估值增量...")
    baostock = BaostockDataSource(event_log=event_log)
    val_df = baostock.load_history_series(DEFAULT_CODES, start=start, end=end)

    print("[3/4] 拉 FTShare 估值/资金流增量...")
    ftshare = FTShareDataSource(request_interval=0.4,
                               event_log=event_log)
    ft_val = ftshare.load_history(DEFAULT_CODES, kind="valuation",
                                  start=start.replace("-", ""),
                                  end=end.replace("-", ""))
    ft_flow = ftshare.load_history(DEFAULT_CODES, kind="flow",
                                   start=start.replace("-", ""),
                                   end=end.replace("-", ""))

    print("[4/4] 拉东财资金流增量（120 天上限；非 fused 融合输入）...")
    em = EastmoneyFlowDataSource(request_interval=0.6,
                                 event_log=event_log)
    try:
        em_flow = em.load_history(DEFAULT_CODES, years=0.4)
    except Exception as exc:
        # 东财资金流在本脚本中拉取后不参与融合（融合只用 ftshare 资金流），
        # 因此其不可用不应阻塞其余源的新交易日追加；显式告警留痕。
        em_flow = pl.DataFrame()
        print(f"[warn] 东财资金流拉取失败，已跳过（不影响 fused 融合）: {exc}")

    # 2) 各源数据取"新日期"（fused 表已覆盖的日期跳过）
    fused_dir = layout.source_parquet_dir(FUSED_SOURCE_ID)
    existing_dates = set()
    if fused_dir.exists():
        try:
            existing_dates = set(
                pl.read_parquet(str(fused_dir / "*/data.parquet"))["date"]
                .unique().to_list()
            )
        except Exception:
            existing_dates = set()

    # v6.5：新交易日单日精确重拉 + 覆盖率断言（在多日区间结果上替换）
    price_df = refetch_new_days(
        price_df, existing_dates, DEFAULT_CODES,
        lambda: TencentDataSource(request_interval=0.8, max_retries=2,
                                 event_log=event_log),
    )

    def _filter_new(df: pl.DataFrame) -> pl.DataFrame:
        if df.height == 0:
            return df
        return df.filter(~pl.col("date").is_in(existing_dates))

    price_df = _filter_new(price_df)
    val_df = _filter_new(val_df)
    ft_val = _filter_new(ft_val)
    ft_flow = _filter_new(ft_flow)
    em_flow = _filter_new(em_flow)

    print(f"新日期增量：价量 {price_df.height} 行 / baostock估值 {val_df.height}"
          f" / ft估值 {ft_val.height} / ft资金流 {ft_flow.height}"
          f" / 东财资金流 {em_flow.height}")

    if price_df.height == 0:
        print("无新交易日数据，跳过融合（可能今天非交易日或已是最新）")
        return 0

    # 3) 融合（以价量为基准，其余 left join）
    aligner = MultiSourceAligner(event_log=event_log)
    fused_new = aligner.align(price_df, {
        "baostock_valuation": val_df,
        "ftshare_valuation": ft_val,
        # 财报季频，增量窗口无新披露时给"带 schema 的空表"，
        # 保证 5 个财报列不丢（v6.4 续修复，见 _FUNDAMENTAL_SCHEMA）。
        "baostock_fundamental_pit": _empty_fundamental(),
        "ftshare_capital_flow": ft_flow,
    }).df

    # 4) 追加式落盘
    if dry_run:
        print(f"[dry-run] 将追加 {fused_new.height} 行（{fused_new['date'].n_unique()} 新日期）")
        return 0

    source = ParquetDataSource(str(fused_dir), event_log=event_log)
    source.append_partitioned(fused_new, batch_id="fused_daily_incr")
    print(f"增量追加完成：{fused_new.height} 行，"
          f"{fused_new['date'].n_unique()} 个新交易日")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=10)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fetch_incremental_events.db"))
    return fetch_incremental(args.days, args.dry_run, event_log=event_log)


if __name__ == "__main__":
    sys.exit(main())
