"""
东方财富历史资金流数据源（v5.10）。

补齐契约里的 main_net_inflow（主力资金净流入，元）历史日序列。

实测接口（无需鉴权）：
    https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get
        ?lmt=1500&klt=101&secid=1.600519
        &fields1=f1,f2,f3,f7
        &fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65

字段顺序（已实测校验 f52=大单+超大单=主力净流入，f62=收盘价）：
    f51=日期  f52=主力净流入(元)  f53=小单  f54=中单  f55=大单  f56=超大单
    f57~f61=对应占比  f62=收盘价  f63=涨跌幅  f64/f65=保留

只落 main_net_inflow；northbound_net_flow 个股历史东财该接口不提供，
保持 NaN（不编造）。

请求节流 + 退避重试；fetcher 可注入，测试不联网。
"""
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional
import datetime as _dt
import hashlib
import json
import shutil
import subprocess
import time
import urllib.parse
import urllib.request

import polars as pl

from quant_swarm.core.data.contract import DataContract, DEFAULT_DATA_CONTRACT
from quant_swarm.core.data.source import DataSource, DataSourceError, _coerce_contract_dtypes
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import EASTMONEY_FLOW_FETCHED

_FLOW_HOST = "https://push2his.eastmoney.com"
_FLOW_PATH = "/api/qt/stock/fflow/daykline/get"
_FLOW_FIELDS2 = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65"

# f52 在 fields2 中的下标
_IDX_DATE, _IDX_MAIN_NET = 0, 1


def _to_secid(code: str) -> str:
    """600519 → 1.600519（沪）；000001 → 0.000001（深）。"""
    code = code.strip()
    if "." in code:
        base, market = code.split(".", 1)
        return f"{'1' if market.upper() == 'SH' else '0'}.{base}"
    digits = code.split(".")[0]
    if digits.startswith(("6", "9", "5")):
        return f"1.{digits}"
    if digits.startswith(("0", "1", "2", "3")):
        return f"0.{digits}"
    raise DataSourceError(f"无法推断东财 secid 的代码: {code}")


def _to_asset(code: str) -> str:
    code = code.strip()
    if "." in code:
        left, right = code.split(".", 1)
        if left.lower() in ("sh", "sz"):
            base, market = right, left
        else:
            base, market = left, right
        return f"{base}.{market.upper()}"
    digits = code.split(".")[0]
    if digits.startswith(("6", "9", "5")):
        return f"{digits}.SH"
    return f"{digits}.SZ"


def _f(value) -> Optional[float]:
    try:
        text = str(value).strip()
        if not text or text.lower() == "none":
            return None
        return float(text)
    except (ValueError, TypeError):
        return None


@dataclass
class FlowFetchStats:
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


class EastmoneyFlowDataSource(DataSource):
    """
    东财历史资金流数据源。

    用法：
        src = EastmoneyFlowDataSource()
        df = src.load_history(["600519", "000001"], years=6)

    测试：
        src = EastmoneyFlowDataSource(fetcher=lambda code, limit: [...])
    """

    def __init__(
        self,
        contract: Optional[DataContract] = None,
        event_log: Optional[EventLog] = None,
        fetcher: Optional[Callable] = None,
        request_interval: float = 0.6,
        max_retries: int = 2,
    ):
        super().__init__(contract, event_log)
        self.fetcher = fetcher
        self.request_interval = request_interval
        self.max_retries = max_retries
        self._last_request_at = 0.0
        self.last_stats: Optional[FlowFetchStats] = None

    def _throttle(self) -> None:
        if self.fetcher is not None:
            return
        elapsed = time.time() - self._last_request_at
        if elapsed < self.request_interval:
            time.sleep(self.request_interval - elapsed)
        self._last_request_at = time.time()

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    def _fetch_klines(self, code: str, limit: int) -> List[str]:
        """拉单只股票的资金流日线，返回 klines 字符串数组。"""
        if self.fetcher is not None:
            return self.fetcher(code, limit)

        secid = _to_secid(code)
        params = {
            "lmt": str(limit), "klt": "101", "secid": secid,
            "fields1": "f1,f2,f3,f7", "fields2": _FLOW_FIELDS2,
        }
        url = _FLOW_HOST + _FLOW_PATH + "?" + urllib.parse.urlencode(params)
        last_err = None
        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                time.sleep(3.0 * attempt)
            self._throttle()
            req = urllib.request.Request(url, headers={
                "Referer": "https://quote.eastmoney.com/",
                "User-Agent": "Mozilla/5.0",
            })
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                continue
            data = payload.get("data") or {}
            klines = data.get("klines")
            if isinstance(klines, list):
                return klines
            last_err = f"空 klines: {str(payload)[:120]}"

        # 传输层回退：部分环境下 urllib 的 TLS/代理特征会被上游直接断开
        # （RemoteDisconnected），而系统 curl 访问同一 URL 正常。仅在所有
        # urllib 重试都失败后启用，并显式告警；URL/参数/解析完全一致，
        # 不改变数据语义，也不影响注入 fetcher 的测试路径。
        curl = shutil.which("curl")
        if curl:
            try:
                proc = subprocess.run(
                    [curl, "-sS", "--max-time", "30", url,
                     "-H", "Referer: https://quote.eastmoney.com/",
                     "-H", "User-Agent: Mozilla/5.0"],
                    capture_output=True, text=True, timeout=40,
                )
                if proc.returncode == 0:
                    payload = json.loads(proc.stdout)
                    klines = (payload.get("data") or {}).get("klines")
                    if isinstance(klines, list):
                        print(f"[warn] 东财资金流 {code}: urllib 连接失败，"
                              f"已用 curl 回退获取 {len(klines)} 根")
                        return klines
                    last_err = f"curl 空 klines: {str(payload)[:120]}"
                else:
                    last_err = f"curl 失败: {(proc.stderr or '')[:120]}"
            except Exception as exc:
                last_err = f"curl 回退失败: {type(exc).__name__}: {exc}"

        raise DataSourceError(
            f"东财资金流拉取失败 {code}: {last_err}"
        )

    # ------------------------------------------------------------------
    # 归一化
    # ------------------------------------------------------------------
    def load_history(self, codes: List[str], years: float = 6.0,
                     limit: Optional[int] = None,
                     verbose: bool = False) -> pl.DataFrame:
        if limit is None:
            limit = int(years * 270) + 30  # A 股约 242 交易日/年，留余量
        frames: List[pl.DataFrame] = []
        n_requests = 0
        n_raw = 0
        for code in codes:
            klines = self._fetch_klines(code, limit)
            n_requests += 1
            n_raw += len(klines)
            df = self._normalize_klines(klines, code)
            if df.height:
                frames.append(df)
            if verbose:
                print(f"  {code}: {df.height} 行")
        if not frames:
            return self._empty_frame()

        df = pl.concat(frames, how="vertical").sort(
            [self.contract.time_index_field, self.contract.asset_id_field]
        ).unique(
            subset=[self.contract.time_index_field,
                    self.contract.asset_id_field],
            keep="last",
        )
        self.last_stats = FlowFetchStats(
            kind="capital_flow", n_requests=n_requests, n_rows_raw=n_raw,
            n_rows_final=df.height, n_assets=df["asset"].n_unique(),
            date_min=str(df["date"].min()), date_max=str(df["date"].max()),
        )
        self.event_log.append(EASTMONEY_FLOW_FETCHED,
                              self.last_stats.to_dict())
        return df

    def _normalize_klines(self, klines: List[str],
                          code: str) -> pl.DataFrame:
        if not klines:
            return pl.DataFrame()
        asset = _to_asset(code)
        records = []
        for line in klines:
            parts = str(line).split(",")
            if len(parts) <= _IDX_MAIN_NET:
                continue
            try:
                date_val = _dt.date.fromisoformat(parts[_IDX_DATE][:10])
            except ValueError:
                continue
            records.append({
                "date": date_val,
                "asset": asset,
                "main_net_inflow": _f(parts[_IDX_MAIN_NET]),
            })
        if not records:
            return pl.DataFrame()
        return _coerce_contract_dtypes(pl.DataFrame(records), self.contract)

    def _empty_frame(self) -> pl.DataFrame:
        return pl.DataFrame(schema={
            "date": pl.Date, "asset": pl.Utf8,
            "main_net_inflow": pl.Float64,
        })

    # ------------------------------------------------------------------
    # DataSource 抽象方法
    # ------------------------------------------------------------------
    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        df = self.load_history([])
        if as_of is None:
            return df
        return df.filter(pl.col("date") <= _dt.date.fromisoformat(as_of))

    def get_version_hash(self, df: pl.DataFrame) -> str:
        payload = (
            f"eastmoney_flow|{df.height}|"
            f"{df['date'].min() if df.height else ''}|"
            f"{df['date'].max() if df.height else ''}"
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def source_id(self) -> str:
        return "eastmoney_capital_flow"
