"""
Baostock 历史序列数据源（v5.10）。

补齐腾讯日线缺失的历史序列：
1. 日线扩展：pre_close / amount（精确成交额）/ turnover（换手率）/ 估值
   （peTTM / pbMRQ / psTTM）。这些字段按交易日快照，当日可见，PIT 安全。
2. 财报序列：roe / gross_margin / yoy_revenue_growth，按真实披露日 pubDate
   做 PIT 对齐（date = announce_date = pubDate），杜绝报告期前视。

关键实测结论（勿改）：
- query_history_k_data_plus 的 turn 是**百分比**（0.34 = 0.34%），契约 turnover
  是小数，必须 ÷100。
- 财报 query_profit_data / query_growth_data 返回 pubDate（真实披露日）与
  statDate（报告期）。PIT 必须用 pubDate，不用 statDate。
- query_profit_data 的 roeAvg / gpMargin / MBRevenue 是**累计口径**（年初至今），
  yoy_revenue_growth 用同期 MBRevenue 同比计算。
- baostock 需全局 login/logout；重复 login 返回 -1005 但可继续用，本类只
  登录一次（模块级缓存）。

所有联网调用可通过 fetcher 注入替身，测试不依赖网络。
"""
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple
import datetime as _dt
import hashlib

import polars as pl

from quant_swarm.core.data.contract import DataContract, DEFAULT_DATA_CONTRACT
from quant_swarm.core.data.source import DataSource, DataSourceError, _coerce_contract_dtypes
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import BAOSTOCK_DAILY_FETCHED, BAOSTOCK_FUNDAMENTAL_FETCHED

# 日线扩展字段（baostock 原生名 → 契约字段）
_DAILY_FIELDS = (
    "date", "code", "preclose", "amount", "turn",
    "peTTM", "pbMRQ", "psTTM", "pcfNcfTTM",
)
_BS_TO_CONTRACT = {
    "preclose": "pre_close",
    "amount": "amount",
    "turn": "turnover",
    "peTTM": "pe_ratio",
    "pbMRQ": "pb_ratio",
    "psTTM": "ps_ratio",
}

# 财报季度（报告期）
_QUARTERS = (1, 2, 3, 4)

# baostock 全局会话，无 is_login 查询接口 → 模块级状态缓存
_LOGIN_READY = False


def _to_bs_code(code: str) -> str:
    """600519 → sh.600519；000001 → sz.000001。"""
    code = code.strip()
    if "." in code:
        base, market = code.split(".", 1)
        return f"{market.lower()}.{base}"
    digits = code.split(".")[0]
    if digits.startswith(("6", "9", "5")):
        return f"sh.{digits}"
    if digits.startswith(("0", "1", "2", "3")):
        return f"sz.{digits}"
    raise DataSourceError(f"无法推断 baostock 市场前缀的代码: {code}")


def _to_asset(code: str) -> str:
    """6 位代码 / sh.600519 / 600519.SH → 600519.SH。"""
    code = code.strip()
    if "." in code:
        left, right = code.split(".", 1)
        if left.lower() in ("sh", "sz"):
            base, market = right, left      # baostock: sh.600519
        else:
            base, market = left, right      # 契约: 600519.SH
        return f"{base}.{market.upper()}"
    digits = code.split(".")[0]
    if digits.startswith(("6", "9", "5")):
        return f"{digits}.SH"
    return f"{digits}.SZ"


def _parse_date(value) -> Optional[_dt.date]:
    """baostock 返回 YYYY-MM-DD 或带时间的字符串。"""
    if value is None:
        return None
    text = str(value).strip()[:10]
    if not text:
        return None
    try:
        return _dt.date.fromisoformat(text)
    except ValueError:
        return None


def _f(value) -> Optional[float]:
    try:
        text = str(value).strip()
        if not text or text.lower() == "none":
            return None
        return float(text)
    except (ValueError, TypeError):
        return None


@dataclass
class BaostockFetchStats:
    """拉取统计。"""
    kind: str
    n_requests: int
    n_rows_raw: int
    n_rows_final: int
    n_assets: int
    date_min: str
    date_max: str

    def to_dict(self):
        return {
            "kind": self.kind,
            "n_requests": self.n_requests,
            "n_rows_raw": self.n_rows_raw,
            "n_rows_final": self.n_rows_final,
            "n_assets": self.n_assets,
            "date_min": self.date_min,
            "date_max": self.date_max,
        }


class BaostockDataSource(DataSource):
    """
    Baostock 历史序列数据源。

    用法：
        src = BaostockDataSource()
        daily = src.load_history_series(["600519", "000001"], years=6)
        fund  = src.load_fundamental_series(["600519"], years=6)

    测试注入：
        src = BaostockDataSource(
            daily_fetcher=lambda code, start, end: [...],
            profit_fetcher=lambda code, year, quarter: {...},
        )
    """

    def __init__(
        self,
        contract: Optional[DataContract] = None,
        event_log: Optional[EventLog] = None,
        daily_fetcher: Optional[Callable] = None,
        profit_fetcher: Optional[Callable] = None,
        auto_login: bool = True,
    ):
        super().__init__(contract, event_log)
        # fetcher 签名：
        #   daily_fetcher(code, start, end) -> (fields, rows)
        #   profit_fetcher(code, year, quarter) -> (fields, rows)  财报主表
        #   growth_fetcher 未注入时 yoy 置 None（测试中可只给 profit）
        self.daily_fetcher = daily_fetcher
        self.profit_fetcher = profit_fetcher
        self.last_stats: Optional[BaostockFetchStats] = None
        if auto_login:
            self._ensure_login()

    # ------------------------------------------------------------------
    # baostock 会话
    # ------------------------------------------------------------------
    @staticmethod
    def _ensure_login() -> None:
        """幂等登录（baostock 无 is_login，用模块级状态缓存）。"""
        global _LOGIN_READY
        if _LOGIN_READY:
            return
        import baostock as bs
        result = bs.login()
        # -1005 = 已登录（其他模块登录过），视为成功
        if result.error_code not in ("0", "-1005"):
            raise DataSourceError(
                f"baostock 登录失败: {result.error_code} {result.error_msg}"
            )
        _LOGIN_READY = True

    def _empty_frame(self) -> pl.DataFrame:
        """无数据时返回契约字段全集空表（避免下游 schema 漂移）。"""
        cols = ["date", "asset", "pre_close", "amount", "turnover",
                "pe_ratio", "pb_ratio", "ps_ratio", "announce_date",
                "report_date", "roe", "gross_margin",
                "yoy_revenue_growth"]
        schema = {}
        for name in cols:
            spec = self.contract.get_field(name)
            if spec is None:
                continue
            dtype = (pl.Date if spec.dtype == "date"
                     else pl.Utf8 if spec.dtype == "string"
                     else pl.Float64)
            schema[name] = dtype
        return pl.DataFrame(schema=schema)

    # ------------------------------------------------------------------
    # 日线扩展序列
    # ------------------------------------------------------------------
    def load_history_series(
        self,
        codes: List[str],
        years: float = 6.0,
        start: Optional[str] = None,
        end: Optional[str] = None,
        verbose: bool = False,
    ) -> pl.DataFrame:
        """
        拉日线扩展序列，返回契约长表（只含辅助字段，不含 OHLC/returns）。

        date 是交易日（当日收盘后可见），PIT 安全。
        """
        if start is None:
            end_dt = (_dt.date.fromisoformat(end) if end
                      else _dt.date.today())
            start_dt = end_dt - _dt.timedelta(days=int(years * 365.25))
            start, end = start_dt.isoformat(), end_dt.isoformat()

        frames: List[pl.DataFrame] = []
        n_requests = 0
        n_raw = 0
        for code in codes:
            fields, rows = self._fetch_daily(code, start, end)
            n_requests += 1
            n_raw += len(rows)
            df = self._normalize_daily(fields, rows, code)
            if df.height:
                frames.append(df)
            if verbose:
                print(f"  {code}: {df.height} 行")

        if not frames:
            return self._empty_frame()

        df = pl.concat(frames, how="vertical").sort(
            [self.contract.time_index_field, self.contract.asset_id_field]
        )
        self.last_stats = BaostockFetchStats(
            kind="daily", n_requests=n_requests, n_rows_raw=n_raw,
            n_rows_final=df.height, n_assets=df["asset"].n_unique(),
            date_min=str(df["date"].min()), date_max=str(df["date"].max()),
        )
        self.event_log.append(BAOSTOCK_DAILY_FETCHED,
                              self.last_stats.to_dict())
        return df

    def _fetch_daily(self, code: str, start: str,
                     end: str) -> Tuple[List[str], List[list]]:
        bs_code = _to_bs_code(code)
        if self.daily_fetcher is not None:
            return self.daily_fetcher(code, start, end)

        import baostock as bs
        rs = bs.query_history_k_data_plus(
            bs_code, ",".join(_DAILY_FIELDS),
            start_date=start, end_date=end,
            frequency="d", adjustflag="3",  # 不复权：估值口径是当日真实值
        )
        if rs.error_code != "0":
            raise DataSourceError(
                f"baostock 日线查询失败 {bs_code}: "
                f"{rs.error_code} {rs.error_msg}"
            )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        return list(rs.fields), rows

    def _normalize_daily(self, fields: List[str], rows: List[list],
                         code: str) -> pl.DataFrame:
        """字段映射 + 百分比换手率转小数 + 类型对齐。"""
        if not rows:
            return pl.DataFrame()
        idx = {name: i for i, name in enumerate(fields or list(_DAILY_FIELDS))}
        missing = [f for f in ("date", "turn") if f not in idx]
        if missing:
            raise DataSourceError(
                f"baostock 日线返回字段缺 {missing}: {fields}"
            )
        asset = _to_asset(code)
        records = []
        for row in rows:
            date_val = _parse_date(_get(row, idx, "date"))
            if date_val is None:
                continue
            rec = {"date": date_val, "asset": asset}
            for src, dst in _BS_TO_CONTRACT.items():
                if src == "preclose" and src not in idx:
                    continue
                rec[dst] = _f(_get(row, idx, src))
            turn = rec.get("turnover")
            # turn 是百分比：0.3415 → 0.003415（契约 turnover 为小数）
            rec["turnover"] = turn / 100.0 if turn is not None else None
            records.append(rec)
        if not records:
            return pl.DataFrame()
        return _coerce_contract_dtypes(pl.DataFrame(records), self.contract)

    # ------------------------------------------------------------------
    # 财报序列（pubDate PIT）
    # ------------------------------------------------------------------
    def load_fundamental_series(
        self,
        codes: List[str],
        years: float = 6.0,
        end_year: Optional[int] = None,
        verbose: bool = False,
    ) -> pl.DataFrame:
        """
        拉财报历史序列。

        date = announce_date = pubDate（真实披露日），PIT 安全。
        yoy_revenue_growth 由同期 MBRevenue（主营收入）同比计算；缺上一年
        同期时置 None（不拿报告期近似）。
        """
        end_year = end_year or _dt.date.today().year
        start_year = end_year - int(years)
        frames: List[pl.DataFrame] = []
        n_requests = 0
        n_raw = 0
        for code in codes:
            profit_records: Dict[str, dict] = {}
            for year in range(start_year, end_year + 1):
                for quarter in _QUARTERS:
                    fields, rows = self._fetch_profit(code, year, quarter)
                    n_requests += 1
                    n_raw += len(rows)
                    for rec in self._normalize_profit(fields, rows, code):
                        # 同一 (报告期, 披露日) 只保留最新拉取结果
                        key = f"{rec['report_date']}|{rec['announce_date']}"
                        profit_records[key] = rec
            if not profit_records:
                continue
            records = list(profit_records.values())
            self._fill_yoy_revenue(records)
            df = pl.DataFrame(records).select([
                "date", "asset", "announce_date", "report_date",
                "roe", "gross_margin", "yoy_revenue_growth",
            ])
            df = _coerce_contract_dtypes(df, self.contract).sort("date")
            frames.append(df)
            if verbose:
                print(f"  {code}: {df.height} 条财报")

        if not frames:
            return self._empty_frame()

        df = pl.concat(frames, how="vertical").sort(
            [self.contract.time_index_field, self.contract.asset_id_field]
        )
        self.last_stats = BaostockFetchStats(
            kind="fundamental", n_requests=n_requests, n_rows_raw=n_raw,
            n_rows_final=df.height, n_assets=df["asset"].n_unique(),
            date_min=str(df["date"].min()), date_max=str(df["date"].max()),
        )
        self.event_log.append(BAOSTOCK_FUNDAMENTAL_FETCHED,
                              self.last_stats.to_dict())
        return df

    def _fetch_profit(self, code: str, year: int,
                      quarter: int) -> Tuple[List[str], List[list]]:
        bs_code = _to_bs_code(code)
        if self.profit_fetcher is not None:
            return self.profit_fetcher(code, year, quarter)
        import baostock as bs
        rs = bs.query_profit_data(code=bs_code, year=year, quarter=quarter)
        if rs.error_code != "0":
            raise DataSourceError(
                f"baostock 财报查询失败 {bs_code} {year}Q{quarter}: "
                f"{rs.error_code} {rs.error_msg}"
            )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        return list(rs.fields), rows

    def _normalize_profit(self, fields: List[str], rows: List[list],
                          code: str) -> List[dict]:
        if not rows:
            return []
        idx = {name: i for i, name in enumerate(fields)}
        for required in ("pubDate", "statDate", "roeAvg", "gpMargin",
                         "MBRevenue"):
            if required not in idx:
                raise DataSourceError(
                    f"baostock 财报返回字段缺 {required}: {fields}"
                )
        asset = _to_asset(code)
        out = []
        for row in rows:
            pub = _parse_date(_get(row, idx, "pubDate"))
            stat = _parse_date(_get(row, idx, "statDate"))
            if pub is None or stat is None:
                continue
            out.append({
                "date": pub,
                "asset": asset,
                "announce_date": pub,   # PIT：真实披露日
                "report_date": stat,    # 报告期（只留痕，不参与对齐）
                "roe": _f(_get(row, idx, "roeAvg")),
                "gross_margin": _f(_get(row, idx, "gpMargin")),
                "_mbrevenue": _f(_get(row, idx, "MBRevenue")),
                "yoy_revenue_growth": None,
            })
        return out

    @staticmethod
    def _fill_yoy_revenue(records: List[dict]) -> None:
        """同期 MBRevenue 同比；缺上一年同期 → None（不近似）。"""
        revenue_by_period: Dict[Tuple[str, int, int], float] = {}
        for rec in records:
            stat = rec["report_date"]
            rev = rec.get("_mbrevenue")
            if rev is not None:
                revenue_by_period[(rec["asset"], stat.year, stat.month)] = rev
        for rec in records:
            stat = rec["report_date"]
            curr = rec.get("_mbrevenue")
            prev = revenue_by_period.get(
                (rec["asset"], stat.year - 1, stat.month)
            )
            if curr is not None and prev not in (None, 0.0):
                rec["yoy_revenue_growth"] = curr / prev - 1.0

    # ------------------------------------------------------------------
    # DataSource 抽象方法
    # ------------------------------------------------------------------
    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        df = pl.concat([
            self.load_history_series([]),
            self.load_fundamental_series([]),
        ], how="diagonal_relaxed")
        if as_of is None:
            return df
        cutoff = _dt.date.fromisoformat(as_of)
        if "announce_date" in df.columns:
            return df.filter(
                pl.col("announce_date").is_null()
                | (pl.col("announce_date") <= cutoff)
            )
        return df.filter(pl.col("date") <= cutoff)

    def get_version_hash(self, df: pl.DataFrame) -> str:
        payload = (
            f"baostock|{df.height}|"
            f"{df['date'].min() if df.height else ''}|"
            f"{df['date'].max() if df.height else ''}"
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def source_id(self) -> str:
        return "baostock"


def _get(row: list, idx: Dict[str, int], name: str):
    i = idx.get(name)
    return row[i] if i is not None and i < len(row) else None
