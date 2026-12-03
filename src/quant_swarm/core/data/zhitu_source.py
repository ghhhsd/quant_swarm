"""
智兔数服数据源（v6.2，12 年 PIT 基本面最优单源）。

为什么接入（见 docs/factor_mining_implementation_plan.md §31、调研报告
`E:\\work Buddy\\zhitu_research\\zhitu_api_fit_report.md`）：
1. 全历史价量：600519 6126 条，2001-08-27 起，一次请求拿全历史；
   支持 n(不复权)/fr(等比前复权)/br(等比后复权) 等 5 种口径，
   fr 等比复权无负价，彻底绕开腾讯 qfq 等差复权在高分红老股 2014~2018 的负价坑。
2. 股本表带变动日(bdrq)/披露日(plrq)，可按 PIT 构造总市值与换手率；
   构造值 / 官方 zsz = 1.000000（对拍），无需 build_market_cap.py 的标定系数。
3. 财务指标带真实披露日(plrq)，mlv/jqjzcsyl/zyyrsrzz 与东财
   XSMLL/ROEJQ/TOTALOPERATEREVETZ 逐项一致，是东财口径的完整历史镜像。

字段口径（实测，勿改）：
- K 线 `/hs/history/{code}/d/{adj}`：t=日期 o/h/l/c=价 v=成交量(手) a=成交额(元)
  pc=前收 sf=停牌(1)。价格 fr/br 为等比复权；构造市值必须用 n(不复权)收盘价。
- 股本 `/hs/fin/capital/{code}`：zgb=总股本 ysltag=流通股本(早期字段也叫此为流通)
  bdrq=变动日(YYYYMMDD) plrq=披露日(YYYY-MM-DD)。PIT：披露日<=交易日才生效。
- 财务 `/hs/fin/ratios/{code}`：jzrq=报告期 plrq=披露日 mlv=毛利率(%)
  jqjzcsyl=加权ROE(%) zyyrsrzz=营收同比(%)。契约要求小数，故全部 /100。

鉴权：?token=<证书UUID>，免费版 200 次/日。错误码 429=频率超限、401=额度用尽、
402=证书无效 —— 这些是额度/证书错误，必须抛错，不得静默降级（与 provider 纪律一致）。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Callable
import datetime as _dt
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import polars as pl

from quant_swarm.core.data.contract import DataContract, DEFAULT_DATA_CONTRACT
from quant_swarm.core.data.source import DataSource, DataSourceError, _coerce_contract_dtypes
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import ZHITU_HISTORY_FETCHED
DEFAULT_BASE_URL = "https://api.zhituapi.com"
# 免费证书默认值；实际部署用构造参数或 ZHITU_TOKEN 环境变量覆盖
DEFAULT_TOKEN = "A218331D-A41F-423E-B42C-D3382EA511E9"

# 额度/证书错误码：绝不重试成空数据（静默降级会让 fused 悄悄少字段）
_QUOTA_ERRORS = {401: "当日额度用尽", 402: "证书无效", 429: "请求频率超限"}


@dataclass
class ZhituFetchStats:
    n_assets: int
    n_rows: int
    date_min: str
    date_max: str
    n_equity_calls: int

    def to_dict(self):
        return {
            "n_assets": self.n_assets,
            "n_rows": self.n_rows,
            "date_min": self.date_min,
            "date_max": self.date_max,
            "n_equity_calls": self.n_equity_calls,
        }


class ZhituDataSource(DataSource):
    """
    智兔数服数据源。

    用法：
        src = ZhituDataSource(token="...")           # 真实联网
        df = src.load_history(["600519"], years=12, adjust="fr")
        pit = src.load_fundamental_series(["600519"], years=12)

        src = ZhituDataSource(fetcher=fake)          # 离线测试（fake(path, params)->list）
    """

    def __init__(self, token: str = DEFAULT_TOKEN,
                 base_url: str = DEFAULT_BASE_URL,
                 contract: Optional[DataContract] = None,
                 event_log: Optional[EventLog] = None,
                 fetcher: Optional[Callable[[str, dict], list]] = None,
                 request_interval: float = 0.2,
                 max_retries: int = 2):
        super().__init__(contract, event_log)
        self.token = token
        self.base_url = base_url.rstrip("/")
        # fetcher(path, params) -> list[dict]；测试注入，签名与 _get 一致
        self.fetcher = fetcher
        self.request_interval = request_interval
        self.max_retries = max_retries
        self._last_request_at = 0.0
        self.last_stats: Optional[ZhituFetchStats] = None
        self.n_equity_calls = 0

    # ------------------------------------------------------------------
    # HTTP 底层
    # ------------------------------------------------------------------
    def _throttle(self) -> None:
        if self.fetcher is not None:
            return
        elapsed = time.time() - self._last_request_at
        if elapsed < self.request_interval:
            time.sleep(self.request_interval - elapsed)
        self._last_request_at = time.time()

    def _get(self, path: str, params: Optional[dict] = None) -> list:
        """GET JSON 数组。额度/证书错误直接抛；网络错误有限退避。"""
        if self.fetcher is not None:
            return self.fetcher(path, params or {})
        params = dict(params or {})
        params["token"] = self.token
        url = f"{self.base_url}{path}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://www.zhituapi.com/",
        })
        last_exc = None
        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    payload = json.loads(
                        resp.read().decode("utf-8", "ignore")
                    )
                self.n_equity_calls += 1
                if isinstance(payload, dict):
                    # 服务端可能返回 {"error": ...}
                    if "HTTP_ERROR" in payload:
                        raise DataSourceError(
                            f"智兔 API 错误 {payload['HTTP_ERROR']}: "
                            f"{payload.get('body', '')[:100]}"
                        )
                    raise DataSourceError(
                        f"智兔 API 返回非数组: {str(payload)[:120]}"
                    )
                return payload or []
            except urllib.error.HTTPError as exc:
                reason = _QUOTA_ERRORS.get(exc.code)
                if reason:
                    raise DataSourceError(
                        f"智兔证书/额度错误 {exc.code}（{reason}）："
                        f"停止拉取，不得静默降级"
                    ) from exc
                last_exc = exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
            if attempt < self.max_retries:
                time.sleep(2.0 * (attempt + 1))
        raise DataSourceError(
            f"智兔 API 请求失败（重试 {self.max_retries} 次）: "
            f"{path} {type(last_exc).__name__}: {last_exc}"
        )

    # ------------------------------------------------------------------
    # 代码 / 日期工具
    # ------------------------------------------------------------------
    @staticmethod
    def _symbol(code: str) -> str:
        """600519 -> 600519.SH；000001 -> 000001.SZ。"""
        code = code.strip()
        if "." in code:
            parts = code.split(".")
            return f"{parts[0]}.{parts[1].upper()}"
        digits = code.split(".")[0]
        if digits.startswith(("6", "9", "5")):
            return f"{digits}.SH"
        if digits.startswith(("0", "1", "2", "3")):
            return f"{digits}.SZ"
        raise DataSourceError(f"无法推断智兔市场后缀的代码: {code}")

    @staticmethod
    def _asset(code: str) -> str:
        return ZhituDataSource._symbol(code)

    @staticmethod
    def _date(value) -> Optional[_dt.date]:
        """兼容 YYYY-MM-DD / YYYYMMDD / datetime。"""
        if value is None or value == "":
            return None
        if isinstance(value, _dt.datetime):
            return value.date()
        if isinstance(value, _dt.date):
            return value
        s = str(value).strip()
        for fmt in ("%Y-%m-%d", "%Y%m%d"):
            try:
                return _dt.datetime.strptime(s, fmt).date()
            except ValueError:
                continue
        return None

    @staticmethod
    def _f(value) -> Optional[float]:
        """'-' 与空串视为缺失；非法值不静默归零。"""
        if value is None or value == "" or value == "-":
            return None
        try:
            return float(value)
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _window(years: Optional[float], start: Optional[str],
                end: Optional[str]) -> tuple:
        if start is None:
            end_dt = (_dt.date.fromisoformat(end) if end
                      else _dt.date.today())
            years = years if years is not None else 12.0
            start_dt = end_dt - _dt.timedelta(days=int(years * 365.25))
            start = start_dt.isoformat()
        end = end or _dt.date.today().isoformat()
        s = ZhituDataSource._date(start)
        e = ZhituDataSource._date(end)
        if s is None or e is None or s > e:
            raise DataSourceError(f"非法日期区间: {start} ~ {end}")
        return s.strftime("%Y%m%d"), e.strftime("%Y%m%d")

    # ------------------------------------------------------------------
    # 股本 PIT
    # ------------------------------------------------------------------
    @staticmethod
    def _pit_shares(capital_rows: list, day: _dt.date,
                    field: str = "zgb") -> Optional[float]:
        """
        取交易当日已披露的股本（PIT）。

        规则：bdrq（变动日）<= day 且 plrq（披露日）<= day，
        取其中 bdrq 最大的一条；无满足条件的记录返回 None。
        """
        candidates = []
        for row in capital_rows:
            bdrq = ZhituDataSource._date(row.get("bdrq"))
            plrq = ZhituDataSource._date(row.get("plrq"))
            if bdrq is None or bdrq > day:
                continue
            if plrq is not None and plrq > day:
                continue
            v = ZhituDataSource._f(row.get(field))
            if v is not None and v > 0:
                candidates.append((bdrq, v))
        if not candidates:
            return None
        return max(candidates, key=lambda x: x[0])[1]

    # ------------------------------------------------------------------
    # 主入口：价量 + 市值 + 换手率
    # ------------------------------------------------------------------
    def load_history(self, codes: List[str], years: Optional[float] = None,
                     start: Optional[str] = None, end: Optional[str] = None,
                     adjust: str = "fr", verbose: bool = False) -> pl.DataFrame:
        """
        拉近 N 年价量长表（契约字段）。

        adjust: 'fr'(等比前复权,默认) / 'br'(等比后复权) / 'n'(不复权)。
        构造市值/换手率时内部另取不复权收盘价，不受 adjust 影响。
        """
        if adjust not in ("n", "fr", "br", "b", "f"):
            raise DataSourceError(
                f"不支持的复权口径 {adjust!r}；用 fr/br/n"
            )
        st, et = self._window(years, start, end)
        frames: List[pl.DataFrame] = []
        for code in codes:
            symbol = self._symbol(code)
            # 1) 复权 K 线（一次拿全历史，后续按 st/et 截断）
            kline = self._get(
                f"/hs/history/{symbol}/d/{adjust}",
                {"st": st, "et": et},
            )
            if not kline:
                if verbose:
                    print(f"  {code}: 无 K 线，跳过")
                continue
            # 2) 不复权 K 线（市值/换手率必须用真实价）
            raw = (kline if adjust == "n" else self._get(
                f"/hs/history/{symbol}/d/n", {"st": st, "et": et},
            ))
            # 3) 股本历史（PIT）
            capital = self._get(f"/hs/fin/capital/{symbol}")
            df = self._normalize_kline(kline, raw, capital, symbol)
            if df.height:
                frames.append(df)
                if verbose:
                    print(f"  {code}: {df.height} 行 "
                          f"{df['date'].min()}~{df['date'].max()}")

        if not frames:
            return pl.DataFrame(schema={
                "date": pl.Date, "asset": pl.Utf8,
                "returns": pl.Float64, "close": pl.Float64,
            })
        df = pl.concat(frames, how="vertical").sort(["date", "asset"])
        self.last_stats = ZhituFetchStats(
            n_assets=df["asset"].n_unique(),
            n_rows=df.height,
            date_min=str(df["date"].min()),
            date_max=str(df["date"].max()),
            n_equity_calls=self.n_equity_calls,
        )
        self.event_log.append(ZHITU_HISTORY_FETCHED,
                              self.last_stats.to_dict())
        return _coerce_contract_dtypes(df, self.contract)

    def _normalize_kline(self, kline: list, raw: list, capital: list,
                         symbol: str) -> pl.DataFrame:
        """K 线 + 不复权价 + PIT 股本 -> 契约长表。"""
        asset = self._asset(symbol)
        # 不复权收盘价按日期建索引（用于市值/换手率）
        raw_close: Dict[_dt.date, float] = {}
        for row in raw:
            d = self._date(row.get("t"))
            c = self._f(row.get("c"))
            if d is not None and c is not None:
                raw_close[d] = c

        records = []
        down_limit = _dt.date(1990, 1, 1)
        for row in kline:
            d = self._date(row.get("t"))
            if d is None or d < down_limit:
                continue
            rec = {
                "date": d,
                "asset": asset,
                "open": self._f(row.get("o")),
                "high": self._f(row.get("h")),
                "low": self._f(row.get("l")),
                "close": self._f(row.get("c")),
                "pre_close": self._f(row.get("pc")),
                # v=手 -> 股（×100）
                "volume": (lambda v: v * 100.0 if v is not None else None)(
                    self._f(row.get("v"))
                ),
                "amount": self._f(row.get("a")),
                "is_suspended": row.get("sf") in (1, "1", 1.0, "1.0"),
            }
            # PIT 股本：总市值 = 不复权收盘 × 总股本；换手率 = 成交量 / 流通股本
            shares = self._pit_shares(capital, d, "zgb")
            float_shares = self._pit_shares(capital, d, "ysltag")
            close_raw = raw_close.get(d)
            rec["market_cap"] = (
                close_raw * shares
                if close_raw is not None and shares is not None else None
            )
            rec["turnover"] = (
                rec["volume"] / float_shares
                if rec["volume"] is not None and float_shares is not None
                and float_shares > 0 else None
            )
            records.append(rec)

        if not records:
            return pl.DataFrame()

        df = pl.DataFrame(records, strict=False)
        # fr/br 等比复权也应全为正；出现非正说明源数据异常，硬失败而非静默接受
        for col in ("open", "high", "low", "close"):
            min_val = df[col].min()
            if min_val is not None and min_val <= 0:
                raise DataSourceError(
                    f"智兔复权价出现非正值（{col} 最小 {min_val}）：{asset}"
                )
        df = df.sort("date").with_columns(
            (pl.col("close") / pl.col("close").shift(1) - 1.0).alias("returns")
        )
        return df

    # ------------------------------------------------------------------
    # 财报 PIT：带真实披露日
    # ------------------------------------------------------------------
    def load_fundamental_series(self, codes: List[str],
                                years: Optional[float] = None,
                                start: Optional[str] = None,
                                end: Optional[str] = None,
                                verbose: bool = False) -> pl.DataFrame:
        """
        返回财报 PIT 长表：date=披露日(plrq)、announce_date=披露日，
        roe/gross_margin/yoy_revenue_growth 为小数。
        """
        st, et = self._window(years, start, end)
        frames = []
        for code in codes:
            symbol = self._symbol(code)
            rows = self._get(f"/hs/fin/ratios/{symbol}")
            if not rows:
                continue
            recs = []
            for row in rows:
                announce = self._date(row.get("plrq"))
                if announce is None:
                    continue
                if not (st <= announce.strftime("%Y%m%d") <= et):
                    continue
                recs.append({
                    "date": announce,
                    "asset": self._asset(symbol),
                    "announce_date": announce,
                    "roe": (lambda v: v / 100.0 if v is not None else None)(
                        self._f(row.get("jqjzcsyl"))
                    ),
                    "gross_margin": (lambda v: v / 100.0 if v is not None else None)(
                        self._f(row.get("mlv"))
                    ),
                    "yoy_revenue_growth": (
                        lambda v: v / 100.0 if v is not None else None
                    )(self._f(row.get("zyyrsrzz"))),
                })
            if recs:
                # 显式 schema：strict=False 在混合 None 时可能把 date 推断成 Utf8
                frames.append(pl.DataFrame(recs, schema={
                    "date": pl.Date, "asset": pl.Utf8,
                    "announce_date": pl.Date, "roe": pl.Float64,
                    "gross_margin": pl.Float64,
                    "yoy_revenue_growth": pl.Float64,
                }))
                if verbose:
                    print(f"  {code}: 财报 {len(recs)} 期")
        empty_schema = {
            "date": pl.Date, "asset": pl.Utf8,
            "announce_date": pl.Date, "roe": pl.Float64,
            "gross_margin": pl.Float64, "yoy_revenue_growth": pl.Float64,
        }
        if not frames:
            return pl.DataFrame(schema=empty_schema)
        df = _coerce_contract_dtypes(
            pl.concat(frames, how="vertical"), self.contract
        )
        # 同一披露日可能同时披露多期（如年报+一季报）。rows 按报告期升序，
        # keep="last" 取最新报告期；maintain_order 防止 unique 打乱顺序，
        # 否则 left join 到日频价量会行膨胀且 date 顺序错乱（破坏 PIT 唯一性）。
        df = df.unique(subset=["date", "asset"], keep="last",
                       maintain_order=True).sort(["date", "asset"])
        return df

    # ------------------------------------------------------------------
    # DataSource 抽象方法
    # ------------------------------------------------------------------
    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        raise NotImplementedError(
            "请使用 load_history(codes, years/start/end, adjust) 显式拉取"
        )

    def get_version_hash(self, df: pl.DataFrame) -> str:
        date_min = str(df["date"].min()) if df.height else ""
        date_max = str(df["date"].max()) if df.height else ""
        n_assets = df["asset"].n_unique() if df.height else 0
        payload = (
            f"zhitu|{self.base_url}|{date_min}|{date_max}|"
            f"{n_assets}|{df.height}|{sorted(df.columns)}"
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def source_id(self) -> str:
        return "zhitu_price"
