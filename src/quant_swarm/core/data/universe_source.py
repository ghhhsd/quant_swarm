"""
股票池 / 行业 / 股息 静态数据源（v6.23 M2/M3/M4）。

关键设计：
1. 三类「低频/静态」数据统一在此接入，复用 baostock 客户端与代码转换工具：
   - M3 幸存者偏差修正：query_stock_basic → 上市日(ipoDate)/退市日(outDate)/状态
   - M2 行业中性化：query_stock_industry → 申万一级行业
   - M4 股息率：query_dividend_data → 每股分红（PIT 用除权/公告日）
2. 所有联网调用通过 fetcher 注入替身，测试不依赖网络（与 baostock_source 一致）。
3. 行业是低频快照（季度刷新）；股息是年频点披露；股票基本资料是低频全量。

为什么独立成模块：
- 这三类数据都不属于「日频价量/财报」的时序序列，与 baostock_source 的
  load_history_series / load_fundamental_series 语义不同。
- 它们是「横截面元数据」，服务于回测的 stock universe 构建与中性化，
  而非因子值计算本身。
"""
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple
import datetime as _dt

import polars as pl

from quant_swarm.core.data.source import DataSource, DataSourceError
from quant_swarm.core.data.baostock_source import _to_bs_code, _to_asset, _parse_date
from quant_swarm.core.data.cninfo_source import build_st_mask
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import (
    UNIVERSE_FETCHED, INDUSTRY_FETCHED, DIVIDEND_FETCHED,
)


def _ensure_login() -> None:
    """幂等登录（复用 baostock 全局会话）。"""
    import baostock as bs
    global _LOGIN_READY
    if "_LOGIN_READY" not in globals():
        globals()["_LOGIN_READY"] = False
    if globals()["_LOGIN_READY"]:
        return
    result = bs.login()
    if result.error_code not in ("0", "-1005"):
        raise DataSourceError(
            f"baostock 登录失败: {result.error_code} {result.error_msg}"
        )
    globals()["_LOGIN_READY"] = True


@dataclass
class UniverseRecord:
    """股票基本资料记录（M3）。"""
    asset: str
    ipo_date: Optional[str]      # 上市日
    delist_date: Optional[str]   # 退市日（None=仍在市）
    is_st: bool                   # 是否 ST/*ST
    status: str                   # 1=上市 0=退市

    def to_dict(self):
        return {
            "asset": self.asset,
            "ipo_date": self.ipo_date,
            "delist_date": self.delist_date,
            "is_st": self.is_st,
            "status": self.status,
        }


class UniverseDataSource(DataSource):
    """
    M3：股票池元数据源（上市日 / 退市日 / ST 状态）。

    用法：
        src = UniverseDataSource()
        df = src.load_universe(["600519", "000001"])
        # df: (asset, ipo_date, delist_date, is_st, status)

    测试注入：
        src = UniverseDataSource(basic_fetcher=lambda code: {...})
    """

    def __init__(self,
                 event_log: Optional[EventLog] = None,
                 basic_fetcher: Optional[Callable] = None,
                 auto_login: bool = True):
        super().__init__(event_log=event_log)
        # basic_fetcher(code) -> dict{code, ipoDate, outDate, status, code_name}
        self.basic_fetcher = basic_fetcher
        if auto_login:
            _ensure_login()

    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        raise NotImplementedError("使用 load_universe / load_industry / "
                                  "load_dividend 专用方法")

    def get_version_hash(self, df: pl.DataFrame) -> str:
        import hashlib
        return hashlib.sha256(
            f"universe|{df.height}".encode()
        ).hexdigest()[:16]

    def source_id(self) -> str:
        return "baostock_universe"

    def load_universe(self, codes: List[str]) -> pl.DataFrame:
        """拉取股票基本资料，返回长表。"""
        import baostock as bs
        records: List[UniverseRecord] = []
        n_requests = 0
        for code in codes:
            bs_code = _to_bs_code(code)
            asset = _to_asset(code)
            if self.basic_fetcher is not None:
                info = self.basic_fetcher(bs_code)
            else:
                rs = bs.query_stock_basic(code=bs_code)
                rows = []
                while rs.next():
                    rows.append(rs.get_row_data())
                if not rows:
                    records.append(UniverseRecord(
                        asset=asset, ipo_date=None, delist_date=None,
                        is_st=False, status="1",
                    ))
                    continue
                row = rows[0]
                cols = rs.fields
                info = dict(zip(cols, row))
            n_requests += 1
            ipo = _parse_date(info.get("ipoDate"))
            out = _parse_date(info.get("outDate"))
            is_st = self._detect_st(info.get("code_name", ""))
            records.append(UniverseRecord(
                asset=asset,
                ipo_date=ipo.isoformat() if ipo else None,
                delist_date=out.isoformat() if out else None,
                is_st=is_st,
                status=str(info.get("status", "1")),
            ))

        df = pl.DataFrame([r.to_dict() for r in records])
        self.event_log.append(UNIVERSE_FETCHED, {
            "n_requests": n_requests,
            "n_assets": df.height if "asset" in df.columns else 0,
        })
        return df

    @staticmethod
    def _detect_st(code_name: str) -> bool:
        """从证券简称检测 ST。"""
        name = (code_name or "").upper()
        return "ST" in name


class IndustryDataSource(DataSource):
    """
    M2：行业分类源（申万一级行业）。

    用法：
        src = IndustryDataSource()
        df = src.load_industry(["600519", "000001"])
        # df: (asset, industry)

    测试注入：
        src = IndustryDataSource(industry_fetcher=lambda code: "食品饮料")
    """

    def __init__(self,
                 event_log: Optional[EventLog] = None,
                 industry_fetcher: Optional[Callable] = None,
                 auto_login: bool = True):
        super().__init__(event_log=event_log)
        self.industry_fetcher = industry_fetcher
        if auto_login:
            _ensure_login()

    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        raise NotImplementedError("使用 load_industry")

    def get_version_hash(self, df: pl.DataFrame) -> str:
        import hashlib
        return hashlib.sha256(
            f"industry|{df.height}".encode()
        ).hexdigest()[:16]

    def source_id(self) -> str:
        return "baostock_industry"

    def load_industry(self, codes: List[str]) -> pl.DataFrame:
        """拉取行业分类，返回 (asset, industry) 长表。"""
        import baostock as bs
        rows = []
        n_requests = 0
        for code in codes:
            bs_code = _to_bs_code(code)
            asset = _to_asset(code)
            if self.industry_fetcher is not None:
                industry = self.industry_fetcher(bs_code)
            else:
                rs = bs.query_stock_industry(code=bs_code)
                industry = None
                if rs.error_code == "0":
                    while rs.next():
                        row = rs.get_row_data()
                        # 字段顺序：updateDate, code, code_name, industry,
                        #          industryClassification
                        # industry 是申万一级行业
                        idx = rs.fields.index("industry") \
                            if "industry" in rs.fields else 3
                        if row and len(row) > idx:
                            industry = row[idx]
                            break
            n_requests += 1
            rows.append({"asset": asset, "industry": industry or ""})

        df = pl.DataFrame(rows)
        self.event_log.append(INDUSTRY_FETCHED, {
            "n_requests": n_requests,
            "n_assets": df.height,
        })
        return df


class DividendDataSource(DataSource):
    """
    M4：股息数据源（每股分红，PIT 用除权日）。

    用法：
        src = DividendDataSource()
        df = src.load_dividend(["600519"], years=6)
        # df: (asset, date, cash_div)  date=除权除息日

    测试注入：
        src = DividendDataSource(dividend_fetcher=lambda code, start, end: [...])
    """

    def __init__(self,
                 event_log: Optional[EventLog] = None,
                 dividend_fetcher: Optional[Callable] = None,
                 auto_login: bool = True):
        super().__init__(event_log=event_log)
        # dividend_fetcher(code, year) -> (fields, rows)
        self.dividend_fetcher = dividend_fetcher
        if auto_login:
            _ensure_login()

    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        raise NotImplementedError("使用 load_dividend")

    def get_version_hash(self, df: pl.DataFrame) -> str:
        import hashlib
        return hashlib.sha256(
            f"dividend|{df.height}".encode()
        ).hexdigest()[:16]

    def source_id(self) -> str:
        return "baostock_dividend"

    def load_dividend(self, codes: List[str], years: float = 6.0) -> pl.DataFrame:
        """
        拉取每股分红，返回 (asset, date, cash_div) 长表。

        date = 除权除息日（divList 里的 divType 对应现金分红）。
        PIT 安全：分红在除权除息日之前已公告，用除权日近似公告日。
        """
        import baostock as bs
        start_year = _dt.date.today().year - int(years)
        rows = []
        n_requests = 0
        for code in codes:
            bs_code = _to_bs_code(code)
            asset = _to_asset(code)
            for year in range(start_year, _dt.date.today().year + 1):
                if self.dividend_fetcher is not None:
                    fields, data = self.dividend_fetcher(bs_code, year)
                else:
                    rs = bs.query_dividend_data(code=bs_code, year=str(year),
                                                yearType="report")
                    fields = rs.fields
                    data = []
                    while rs.next():
                        data.append(rs.get_row_data())
                n_requests += 1
                if not fields or not data:
                    continue
                # 字段：code, dividPreNoticeDate, dividAgmPumDate,
                #      dividPlanAnnounceDate, dividPlanDate, dividRegistDate,
                #      dividOperateDate, dividPlayDate, dividCashPsBeforeTax,
                #      dividCashPsAfterTax, dividStocksPs, dividCashStock,
                #      dividReserveToStockPs
                idx = {name: i for i, name in enumerate(fields)}
                for row in data:
                    cash = _safe_float(row, idx.get("dividCashPsBeforeTax"))
                    if cash is None or cash <= 0:
                        continue
                    ex_date = _parse_date(
                        row[idx["dividOperateDate"]]
                        if "dividOperateDate" in idx
                        else row[idx["dividPlayDate"]]
                    )
                    if ex_date is None:
                        continue
                    rows.append({
                        "asset": asset,
                        "date": ex_date.isoformat(),
                        "cash_div": cash,
                    })

        if not rows:
            return pl.DataFrame(schema={
                "asset": pl.Utf8, "date": pl.Utf8, "cash_div": pl.Float64,
            })
        df = pl.DataFrame(rows).sort(["asset", "date"])
        self.event_log.append(DIVIDEND_FETCHED, {
            "n_requests": n_requests,
            "n_assets": df["asset"].n_unique(),
        })
        return df


def _safe_float(row: List[str], idx: Optional[int]) -> Optional[float]:
    if idx is None or idx >= len(row):
        return None
    try:
        text = str(row[idx]).strip()
        if not text or text.lower() == "none":
            return None
        return float(text)
    except (ValueError, TypeError):
        return None


def _qs_date_expr(name: str, dtype) -> pl.Expr:
    """把日期列归一为 pl.Date（兼容 Utf8 / Date / Datetime）。"""
    expr = pl.col(name)
    if dtype == pl.Date:
        return expr
    if isinstance(dtype, pl.Datetime):
        return expr.dt.date()
    # YYYY-MM-DD 及 "YYYY-MM-DD HH:MM:SS" 都能截出日期段
    return expr.cast(pl.Utf8).str.slice(0, 10).str.to_date("%Y-%m-%d", strict=False)


def _qs_universe_meta(universe: pl.DataFrame) -> pl.DataFrame:
    """universe → 临时元数据表（统一 Date 类型、唯一资产键）。"""
    cols = set(universe.columns)
    sel: list[pl.Expr] = [pl.col("asset").cast(pl.Utf8).alias("__qs_asset")]
    for src, dst in (("ipo_date", "__qs_ipo"), ("delist_date", "__qs_delist")):
        if src in cols:
            sel.append(
                pl.col(src).cast(pl.Utf8).str.slice(0, 10)
                .str.to_date("%Y-%m-%d", strict=False).alias(dst)
            )
        else:
            sel.append(pl.lit(None, dtype=pl.Date).alias(dst))
    sel.append(
        pl.col("is_st").fill_null(False).cast(pl.Boolean).alias("__qs_st")
        if "is_st" in cols else pl.lit(False).alias("__qs_st")
    )
    return universe.select(sel).unique(subset=["__qs_asset"], keep="last")


def filter_universe(
    df: pl.DataFrame,
    universe: pl.DataFrame,
    time_field: str = "date",
    asset_field: str = "asset",
    st_intervals: Optional[pl.DataFrame] = None,
    drop_st: bool = True,
) -> pl.DataFrame:
    """
    M3：按股票池元数据过滤 long-format DataFrame，消除幸存者偏差。

    规则（对每个 (date, asset) 行）：
    - asset 未在 universe 中出现 → 保留（universe 可能不全，保守策略不误删）
    - date < ipo_date → 剔除（未上市）
    - delist_date 非空 且 date > delist_date → 剔除（已退市）
    - ST 剔除：优先用 st_intervals 逐日判定；无区间表时退回 universe.is_st
      静态快照（会把该股全部历史删掉，仅用于兼容旧调用）

    参数：
    - df: long-format (date, asset, ...) 面板数据
    - universe: (asset, ipo_date, delist_date, is_st, status)
    - time_field / asset_field: 字段名
    - st_intervals: 巨潮 ST 区间表 (asset, start_date, end_date, flag)，
      由 cninfo_source.build_st_intervals 生成。传入后 is_st 静态列被忽略。
    - drop_st: False 则完全不做 ST 过滤（诊断用）

    返回：过滤后的 DataFrame，列名与顺序与输入一致。

    性能：全量 join + 表达式过滤，避免逐行 Python 循环
    （全市场日线千万行级，逐行循环要几十秒且内存线性增长）。
    """
    if df.height == 0:
        return df

    use_intervals = (
        drop_st and st_intervals is not None and st_intervals.height > 0
    )
    original_cols = list(df.columns)

    work = df.with_row_index("__qs_rid").with_columns(
        pl.col(asset_field).cast(pl.Utf8).alias("__qs_asset"),
        _qs_date_expr(time_field, df.schema[time_field]).alias("__qs_date"),
    )

    # 1) IPO / 退市元数据过滤（universe 为空或缺列时全部放行）
    if universe is not None and universe.height > 0 and "asset" in universe.columns:
        meta = _qs_universe_meta(universe)
        work = work.join(meta, on="__qs_asset", how="left")
        keep = (
            pl.col("__qs_ipo").is_null()
            | (pl.col("__qs_date") >= pl.col("__qs_ipo"))
        ) & (
            pl.col("__qs_delist").is_null()
            | (pl.col("__qs_date") <= pl.col("__qs_delist"))
        )
        # 静态 is_st 只在没有区间表时兜底；有区间表时以逐日区间为准
        if drop_st and not use_intervals:
            keep = keep & ~pl.col("__qs_st").fill_null(False)
        work = work.filter(keep)

    # 2) ST 逐日区间过滤：用 build_st_mask 在同一价格网格上打掩码后反连接
    if use_intervals:
        grid = work.select([
            pl.col("__qs_asset").alias("asset"),
            pl.col("__qs_date").alias("date"),
        ]).unique()
        mask = build_st_mask(grid, st_intervals)
        bad = (
            mask.filter(pl.col("is_st"))
            .select([
                pl.col("asset").alias("__qs_asset"),
                pl.col("date").alias("__qs_date"),
            ])
            .unique()
        )
        if bad.height:
            work = work.join(bad, on=["__qs_asset", "__qs_date"], how="anti")

    return (
        work.sort("__qs_rid")
        .select(original_cols)
    )
