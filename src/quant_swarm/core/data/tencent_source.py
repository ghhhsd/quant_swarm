"""
腾讯历史日线数据源（v5.9）。

参考 a-stock-data (V3.10.4, Apache-2.0) 的腾讯 K 线端点，突破悟道 MCP
的 150 根深度 + 50 次/天额度限制，拉 6 年历史日线落盘 L1。

关键实测结论（勿改，见 docs/factor_mining_implementation_plan.md §22）：
1. 单次上限 640 根 → 必须分段拉取，每段 ≤700 自然日。
2. 字段顺序是 [date, open, close, high, low, volume] —— O,C,H,L！
3. qfq 基准全局固定（以最新交易日定基），分段拼接无跳变。
4. 科创板 688/689 成交量是"股"，其余是"手"（×100 才是股）。
5. 腾讯前复权是等差口径，极端高分红老股早年可能负价 → 负价断言。
6. 腾讯日线无成交额/换手率 → amount、turnover 均置 null（真实值由智兔/baostock 提供）。

只支持沪深（腾讯对北交所只返回最新 1 根）。零鉴权，需 Referer 头。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
import datetime as _dt
import hashlib
import json
import time
import urllib.parse
import urllib.request

import polars as pl

from quant_swarm.core.data.contract import DataContract, DEFAULT_DATA_CONTRACT
from quant_swarm.core.data.source import DataSource, DataSourceError
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import TENCENT_HISTORY_FETCHED

# 三个入口是同一后端，限流各自独立；某入口失败冷却后换下一个。
# 实测 web.ifzq.gtimg.cn 密集请求后易触发 WAF 501 封禁（>1 分钟），
# 因此把两个备胎排前面（同样的数据、限流独立），主域名作为兜底。
TENCENT_KLINE_HOSTS = [
    "https://proxy.finance.qq.com/ifzqgtimg",
    "https://ifzq.gtimg.cn",
    "https://web.ifzq.gtimg.cn",
]
_KLINE_PATH = "/appstock/app/fqkline/get"
_HOST_COOLDOWN_SEC = 120

# 每段最大自然日（SKILL.md _TENCENT_SPAN_DAYS["day"]=700，保证 <640 根）
_SPAN_DAYS = 700
_MAX_ROWS_PER_SEGMENT = 640

# 实测字段顺序：O, C, H, L（不是 OHLC！）
_IDX_DATE, _IDX_OPEN, _IDX_CLOSE, _IDX_HIGH, _IDX_LOW, _IDX_VOL = range(6)

_host_down_until: Dict[str, float] = {}


@dataclass
class FetchStats:
    """拉取统计。"""
    n_segments: int
    n_rows_raw: int
    n_rows_final: int
    n_assets: int
    date_min: str
    date_max: str

    def to_dict(self):
        return {
            "n_segments": self.n_segments,
            "n_rows_raw": self.n_rows_raw,
            "n_rows_final": self.n_rows_final,
            "n_assets": self.n_assets,
            "date_min": self.date_min,
            "date_max": self.date_max,
        }


class TencentDataSource(DataSource):
    """
    腾讯历史日线数据源。

    用法：
        src = TencentDataSource()
        df = src.load_history(["600519", "000001"], years=6, adjust="qfq")
        # df 是契约长表（date/asset/OHLC/returns/volume/amount/...）
    """

    def __init__(self, contract: Optional[DataContract] = None,
                 event_log: Optional[EventLog] = None,
                 fetcher=None,
                 request_interval: float = 0.35,
                 max_retries: int = 2):
        super().__init__(contract, event_log)
        # fetcher(code, start, end, adjust) -> list[list]（测试用，避免联网）
        self.fetcher = fetcher
        self.last_stats: Optional[FetchStats] = None
        # 限流防护：请求间隔 + 失败退避重试（实测短时空响应 5s 内恢复）
        self.request_interval = request_interval
        self.max_retries = max_retries
        self._last_request_at = 0.0

    # ------------------------------------------------------------------
    # HTTP 底层
    # ------------------------------------------------------------------
    def _throttle(self) -> None:
        """请求节流：保证相邻请求间隔 ≥request_interval。"""
        if self.fetcher is not None:
            return
        elapsed = time.time() - self._last_request_at
        if elapsed < self.request_interval:
            time.sleep(self.request_interval - elapsed)
        self._last_request_at = time.time()

    def _fetch_rows(self, code: str, start: str, end: str,
                    adjust: str) -> List[list]:
        """拉单段 K 线，返回原始 rows 数组。三入口轮换 + 退避重试。"""
        if self.fetcher is not None:
            return self.fetcher(code, start, end, adjust)

        symbol = _to_symbol(code)
        adj = adjust or ""  # 不复权传空串
        param = f"{symbol},day,{start},{end},{_MAX_ROWS_PER_SEGMENT},{adj}"

        last_errors = []
        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                # 退避：5s, 10s, 15s...（实测短时空响应 5s 内恢复）
                backoff = 5.0 * attempt
                time.sleep(backoff)
                # 冷却的入口在退避后重新可用
                _host_down_until.clear()

            errors = []
            for host in TENCENT_KLINE_HOSTS:
                if _host_down_until.get(host, 0) > time.time():
                    continue
                self._throttle()
                url = host + _KLINE_PATH + "?" + urllib.parse.urlencode(
                    {"param": param}
                )
                req = urllib.request.Request(url, headers={
                    "Referer": "https://gu.qq.com/",
                })
                try:
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        payload = json.loads(resp.read().decode("utf-8"))
                except Exception as exc:
                    errors.append(f"{host}: {type(exc).__name__}: {exc}")
                    _host_down_until[host] = time.time() + _HOST_COOLDOWN_SEC
                    continue

                if payload.get("msg") == "param error":
                    raise DataSourceError(
                        f"腾讯 K 线参数错误（区间过长或代码不存在）: {param}"
                    )
                node = (payload.get("data") or {}).get(symbol) or {}
                # qfq 返回 qfqday；hfq 返回 hfqday；不复权返回 day
                key = f"{adj}day" if adj else "day"
                rows = node.get(key)
                if isinstance(rows, list) and rows:
                    return rows
                # 兜底：尝试任何 *day 键
                for k, v in node.items():
                    if k.endswith("day") and isinstance(v, list) and v:
                        return v
                errors.append(f"{host}: 空响应")
                # 注意：不在空响应时标记入口冷却——空数据可能是该股票本身
                # 无覆盖（如次新股），不应误判为入口被封。

            last_errors = errors
            # 只要有一个入口返回 HTTP 200 空响应，说明请求成功但该股票
            # 无数据覆盖（如次新股 688825）→ 返回空让上层跳过。
            # 只有全部入口都是网络错误/501（无任何空响应）才算风控/不可用。
            if any("空响应" in e for e in errors):
                return []

        raise DataSourceError(
            f"腾讯 K 线三入口均不可用（已重试 {self.max_retries} 次）: "
            f"{'; '.join(last_errors)}"
        )

    # ------------------------------------------------------------------
    # 分段拉取 + 归一化
    # ------------------------------------------------------------------
    def load_history(self, codes: List[str], years: float = 6.0,
                     adjust: str = "qfq",
                     start: Optional[str] = None,
                     end: Optional[str] = None,
                     verbose: bool = False) -> pl.DataFrame:
        """
        拉多年历史日线，返回契约长表。

        years：回看年数（默认 6，≈1500 交易日，与项目合成数据默认一致）。
        start/end：显式指定区间（YYYY-MM-DD），优先于 years。
        """
        if start is None:
            end_dt = (_dt.date.fromisoformat(end) if end
                      else _dt.date.today())
            start_dt = end_dt - _dt.timedelta(days=int(years * 365.25))
            start, end = start_dt.isoformat(), end_dt.isoformat()

        segments = _make_segments(start, end)
        frames: List[pl.DataFrame] = []
        n_raw = 0
        for code in codes:
            code_frames = []
            for seg_start, seg_end in segments:
                rows = self._fetch_rows(code, seg_start, seg_end, adjust)
                n_raw += len(rows)
                df = self._normalize_kline(rows, code, adjust)
                if df.height:
                    code_frames.append(df)
                if verbose:
                    print(f"  {code} {seg_start}~{seg_end}: {len(rows)} 根")
            if code_frames:
                # 同一股票分段拼接：按日期去重（保留最后一段，边界日一致）
                merged = pl.concat(code_frames, how="vertical")
                merged = merged.unique(
                    subset=[self.contract.time_index_field,
                            self.contract.asset_id_field],
                    keep="last",
                ).sort([self.contract.time_index_field,
                        self.contract.asset_id_field])
                frames.append(merged)

        if not frames:
            return pl.DataFrame(
                schema={spec.name: pl.Utf8 for spec in self.contract.fields}
            )

        df = pl.concat(frames, how="vertical").sort(
            [self.contract.time_index_field, self.contract.asset_id_field]
        )
        self.last_stats = FetchStats(
            n_segments=len(segments),
            n_rows_raw=n_raw,
            n_rows_final=df.height,
            n_assets=df["asset"].n_unique(),
            date_min=str(df["date"].min()),
            date_max=str(df["date"].max()),
        )
        self.event_log.append(TENCENT_HISTORY_FETCHED,
                              self.last_stats.to_dict())
        return df

    def _normalize_kline(self, rows: List[list], code: str,
                         adjust: str) -> pl.DataFrame:
        """把腾讯原始 rows 转成契约长表。字段顺序 O,C,H,L！"""
        if not rows:
            return pl.DataFrame()

        asset = _to_asset(code)
        is_star = code.startswith(("688", "689"))
        records = []
        for row in rows:
            if len(row) < 6:
                continue
            try:
                date_s = str(row[_IDX_DATE])
                # YYYY-MM-DD → date
                date_val = _dt.date.fromisoformat(date_s[:10])
                rec = {
                    "date": date_val,
                    "asset": asset,
                    "open": _f(row[_IDX_OPEN]),
                    "close": _f(row[_IDX_CLOSE]),
                    "high": _f(row[_IDX_HIGH]),
                    "low": _f(row[_IDX_LOW]),
                }
                vol = _f(row[_IDX_VOL])
                # 科创板是股，其余是手 → 统一到股
                rec["volume"] = vol if is_star else (
                    vol * 100.0 if vol is not None else None
                )
                records.append(rec)
            except (ValueError, TypeError, IndexError):
                continue

        if not records:
            return pl.DataFrame()

        df = pl.DataFrame(records)

        # qfq 负价断言（等差口径，极端高分红老股早年可能负价）
        for col in ("open", "high", "low", "close"):
            if col in df.columns:
                min_val = df[col].min()
                if min_val is not None and min_val <= 0:
                    raise DataSourceError(
                        f"腾讯 {adjust} 复权价出现非正值（{col} 最小 {min_val}）："
                        f"{asset} 高分红导致等差复权失真，请改用 adjust='' "
                        f"再用比例因子复权"
                    )

        # returns：用复权 close 日环比（小数）
        df = df.sort("date").with_columns(
            (pl.col("close") / pl.col("close").shift(1) - 1.0).alias("returns")
        )
        # 腾讯日线无成交额 → 置 null（不编造近似值）。
        # 之前的 volume/100 × 均价近似有单位错误：volume 已 ×100 成「股」又 ÷100
        # 退回「手」，且乘的是复权价，结果比真实成交额小约 14.5 倍。
        # 真实成交额由智兔(a)/baostock(amount) 提供（对拍一致）。
        df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias("amount"))
        # 腾讯日线无换手率 → 置 NaN（后续可接 baostock 估值历史补）
        df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias("turnover"))

        # 类型对齐契约
        from quant_swarm.core.data.source import _coerce_contract_dtypes
        return _coerce_contract_dtypes(df, self.contract)

    # ------------------------------------------------------------------
    # DataSource 抽象方法
    # ------------------------------------------------------------------
    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        raise NotImplementedError(
            "请使用 load_history(codes, years, adjust) 显式拉取"
        )

    def get_version_hash(self, df: pl.DataFrame) -> str:
        date_min = str(df["date"].min()) if df.height else ""
        date_max = str(df["date"].max()) if df.height else ""
        n_assets = df["asset"].n_unique() if df.height else 0
        payload = f"tencent|{date_min}|{date_max}|{n_assets}|{df.height}"
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def source_id(self) -> str:
        return "tencent_price"


# ----------------------------------------------------------------------
# 工具函数
# ----------------------------------------------------------------------

def _f(value) -> Optional[float]:
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _to_symbol(code: str) -> str:
    """6 位代码 → 腾讯前缀式 symbol（sh600519 / sz000001）。"""
    code = code.strip()
    if code.startswith(("sh", "sz")):
        return code.lower()
    digits = code.split(".")[0]
    if digits.startswith(("6", "9", "5")):
        return f"sh{digits}"
    if digits.startswith(("0", "1", "2", "3")):
        return f"sz{digits}"
    raise DataSourceError(f"无法推断腾讯市场前缀的代码: {code}")


def _to_asset(code: str) -> str:
    """6 位代码 → 契约资产标识（600519.SH / 000001.SZ）。"""
    code = code.strip()
    if "." in code:
        return code.upper()
    digits = code.split(".")[0]
    if digits.startswith(("6", "9", "5")):
        return f"{digits}.SH"
    return f"{digits}.SZ"


def _make_segments(start: str, end: str) -> List[tuple]:
    """把 [start, end] 切成 ≤_SPAN_DAYS 自然日的段。"""
    start_dt = _dt.date.fromisoformat(start)
    end_dt = _dt.date.fromisoformat(end)
    if start_dt > end_dt:
        raise DataSourceError(f"起始日期 {start} 晚于结束日期 {end}")
    segments = []
    cur = start_dt
    while cur <= end_dt:
        seg_end = min(cur + _dt.timedelta(days=_SPAN_DAYS - 1), end_dt)
        segments.append((cur.isoformat(), seg_end.isoformat()))
        cur = seg_end + _dt.timedelta(days=1)
    return segments


def fetch_history_to_long(
    codes: List[str], years: float = 6.0, adjust: str = "qfq",
    contract: Optional[DataContract] = None,
    event_log: Optional[EventLog] = None,
    verbose: bool = False,
) -> tuple:
    """便捷入口：返回 (长表, 数据源实例)。"""
    src = TencentDataSource(contract=contract, event_log=event_log)
    df = src.load_history(codes, years=years, adjust=adjust, verbose=verbose)
    return df, src
