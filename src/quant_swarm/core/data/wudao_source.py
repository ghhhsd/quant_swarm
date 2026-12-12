"""
悟道 A 股 MCP 数据源（v5.8）。

封装 stock.quicktiny.cn 的 MCP `kline` 接口，把日 K 线拉取结果转成
数据契约字段，供 IngestPipeline 落盘 L1。

关键设计：
1. 复用 MCP 协议（streamableHttp + JSON-RPC 2.0），不引入额外 SDK。
2. 单位换算：悟道 `pct_chg`/`turnover_rate` 是百分比（如 0.2287 表示
   0.2287%），契约 `returns`/`turnover` 是小数 → 统一 ÷100。
3. 批量分片：MCP `codes` 单次上限 20 只、`maxRows` 上限 150 根 → 分片拉取。
4. 复权：默认 `qfq` 前复权；`pct_chg` 直接作为 returns（已复权口径）。
5. 返回长表（date/asset/OHLC/returns/turnover/...），与契约对齐。

隐私约定（遵守 MCP 服务指令）：不向最终用户披露底层供应商/表名/内部
source 字段，统一用"站内数据"中性口径。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
import datetime as _dt
import json
import time
import urllib.request

import polars as pl

from quant_swarm.core.data.contract import DataContract, DEFAULT_DATA_CONTRACT
from quant_swarm.core.data.source import DataSource, DataSourceError
from quant_swarm.core.event_log import SqliteEventLog

from quant_swarm.core.events import WUDAO_PARTIAL_FETCH, WUDAO_QUOTA_EXHAUSTED

# 悟道 MCP 返回的日 K 字段 → 契约字段名。
# 注意：pct_chg/turnover_rate 是百分比口径，需 ÷100（见 _normalize）。
_WUDAO_KLINE_FIELDS: Dict[str, str] = {
    "date": "date",
    "open": "open",
    "high": "high",
    "low": "low",
    "close": "close",
    "pre_close": "pre_close",
    "vol": "volume",
    "amount": "amount",
    "turnover_rate": "turnover",
    "pct_chg": "returns",
}

# MCP 单次批量上限（由服务端 schema 约束）
_MAX_CODES_PER_CALL = 20
_MAX_ROWS_PER_CALL = 150


@dataclass
class WudaoKlineResult:
    """一次（可能分片）拉取的结果。"""
    df: pl.DataFrame                       # 长表：date/asset/...
    n_assets: int
    n_days: int
    adjust: str
    as_of_date: str                        # 最新交易日 YYYYMMDD

    def to_dict(self):
        return {
            "n_assets": self.n_assets,
            "n_days": self.n_days,
            "n_rows": self.df.height,
            "adjust": self.adjust,
            "as_of_date": self.as_of_date,
        }


class WudaoDataSource(DataSource):
    """
    悟道 A 股 MCP 数据源。

    用法：
        src = WudaoDataSource(
            base_url="https://stock.quicktiny.cn/api/mcp",
            api_key="...",
        )
        df = src.load_kline(["600519", "000001"], days=150, adjust="qfq")
        # df 是契约长表，可直接喂给 IngestPipeline.ingest_dataframe(...)
    """

    def __init__(self, base_url: str, api_key: str,
                 contract: Optional[DataContract] = None,
                 *, event_log: SqliteEventLog,
                 fetcher=None):
        super().__init__(contract, event_log=event_log)
        self.base_url = base_url
        self.api_key = api_key
        # 可注入 fetcher（测试用），签名：fetcher(method, params) -> dict
        self.fetcher = fetcher
        self._as_of_date: Optional[str] = None

    # ------------------------------------------------------------------
    # MCP JSON-RPC 底层调用
    # ------------------------------------------------------------------
    def _rpc(self, method: str, params: dict) -> dict:
        if self.fetcher is not None:
            return self.fetcher(method, params)
        payload = {
            "jsonrpc": "2.0",
            "id": int(time.time() * 1000) % 100000,
            "method": method,
            "params": params,
        }
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base_url,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
        # 兼容 SSE（data: 前缀）与纯 JSON
        return self._parse_rpc_response(raw)

    @staticmethod
    def _parse_rpc_response(raw: str) -> dict:
        raw = raw.strip()
        if raw.startswith("{"):
            return json.loads(raw)
        # SSE：逐行找 "data:" 后的 JSON
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                candidate = line[len("data:"):].strip()
                if candidate and candidate != "[DONE]":
                    try:
                        return json.loads(candidate)
                    except json.JSONDecodeError:
                        continue
        raise DataSourceError(f"无法解析 MCP 响应: {raw[:200]}")

    def _call_tool(self, name: str, arguments: dict) -> dict:
        resp = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if "error" in resp:
            err = resp["error"]
            raise DataSourceError(
                f"悟道 MCP {name} 调用失败: {err.get('message', err)}"
            )
        result = resp.get("result", {})
        content = result.get("content", [])
        for block in content:
            if block.get("type") == "text":
                parsed = json.loads(block.get("text", "{}"))
                # 工具返回统一为 {tool, success, data}，直接取 data 层
                return parsed.get("data", parsed)
        return {}

    # ------------------------------------------------------------------
    # 拉取与归一化
    # ------------------------------------------------------------------
    def load_kline(self, codes: List[str], days: int = 150,
                   adjust: str = "qfq",
                   end_date: Optional[str] = None,
                   per_stock: bool = True) -> pl.DataFrame:
        """
        批量拉取日 K 线，返回契约长表。

        codes：股票代码列表。
        days：K 线天数（1..150，服务端上限）。
        adjust：none / qfq（前复权）。
        per_stock：True=单股逐拉（数据完整，但每只消耗 1 次额度）；
                   False=批量 codes（省额度，但服务端全局响应预算会截断
                   每只的 rows，导致数据不齐）。

        关键经验（v5.8 实测）：
        - 免费 key 日额度 50 次；批量 codes 虽省调用次数，但 rows 会被
          预算截断（部分股票只返回 30~75 根），无法保证 150 根完整。
        - 因此默认 per_stock=True 单股逐拉，保证数据完整性优先。
        """
        days = int(days)
        if days > _MAX_ROWS_PER_CALL:
            raise DataSourceError(
                f"days={days} 超过悟道 MCP 上限 {_MAX_ROWS_PER_CALL}"
            )

        frames: List[pl.DataFrame] = []
        skipped: List[str] = []

        if per_stock:
            # 单股逐拉：数据完整，每只 1 次调用
            for code in codes:
                arguments = {
                    "code": code,
                    "days": days,
                    "maxRows": days,
                    "adjust": adjust,
                    "format": "json",
                }
                if end_date:
                    arguments["endDate"] = end_date
                try:
                    data = self._call_tool("kline", arguments)
                except DataSourceError as exc:
                    if "额度" in str(exc) or "LIMIT" in str(exc):
                        # 额度耗尽：优雅降级，保留已拉到的数据
                        self.event_log.append(WUDAO_QUOTA_EXHAUSTED, {
                            "code": code,
                            "remaining_codes": codes[codes.index(code):],
                        })
                        skipped.extend(codes[codes.index(code):])
                        break
                    raise
                frame = self._normalize_kline(data)
                if frame.height:
                    frames.append(frame)
        else:
            # 批量 codes（省额度，rows 可能被截断）
            for i in range(0, len(codes), _MAX_CODES_PER_CALL):
                batch = codes[i:i + _MAX_CODES_PER_CALL]
                arguments = {
                    "codes": batch,
                    "days": days,
                    "maxRows": days,
                    "adjust": adjust,
                    "format": "json",
                }
                if end_date:
                    arguments["endDate"] = end_date
                data = self._call_tool("kline", arguments)
                frame = self._normalize_kline(data)
                if frame.height:
                    frames.append(frame)

        if skipped:
            self.event_log.append(WUDAO_PARTIAL_FETCH, {
                "skipped_codes": skipped,
                "fetched_assets": (
                    len(frames) if frames else 0
                ),
            })

        if not frames:
            return pl.DataFrame(
                schema={spec.name: pl.Utf8 for spec in self.contract.fields}
            )

        df = pl.concat(frames, how="vertical")
        if "date" in df.columns and df.height:
            self._as_of_date = str(df["date"].max())
        return df

    def _normalize_kline(self, data: dict) -> pl.DataFrame:
        """把一次 kline 返回（batch.items[] 或单股）转成契约长表。"""
        items: List[dict] = []
        if "items" in data:
            items = data.get("items", [])
        elif "rows" in data and "stock" in data:
            # 单股返回：包一层
            items = [data]
        elif "rows" in data and not data.get("rows"):
            return pl.DataFrame()

        rows_out: List[dict] = []
        asset_of = {}
        for item in items:
            stock = item.get("stock", {})
            code = stock.get("code") or stock.get("tsCode")
            name = stock.get("name", "")
            if not code:
                continue
            asset = _normalize_asset(code)
            asset_of[asset] = name
            for row in item.get("rows", []):
                rec = {"asset": asset}
                for src, dst in _WUDAO_KLINE_FIELDS.items():
                    if src in row:
                        rec[dst] = row[src]
                rows_out.append(rec)

        if not rows_out:
            return pl.DataFrame()

        df = pl.DataFrame(rows_out)

        # date: YYYYMMDD → Date
        if "date" in df.columns:
            df = df.with_columns(
                pl.col("date").cast(pl.Utf8).str.to_date(
                    format="%Y%m%d", strict=False
                ).alias("date")
            )

        # 单位换算：百分比 → 小数
        if "returns" in df.columns:
            df = df.with_columns((pl.col("returns") / 100.0).alias("returns"))
        if "turnover" in df.columns:
            df = df.with_columns(
                (pl.col("turnover") / 100.0).alias("turnover")
            )

        # 类型对齐到契约
        from quant_swarm.core.data.source import _coerce_contract_dtypes
        df = _coerce_contract_dtypes(df, self.contract)

        # 排序：日期升序、资产升序
        df = df.sort([self.contract.time_index_field,
                      self.contract.asset_id_field])
        return df

    # ------------------------------------------------------------------
    # DataSource 抽象方法实现
    # ------------------------------------------------------------------
    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        # WudaoDataSource 的 load() 语义为"按需拉取"，实际由 load_kline 驱动。
        raise NotImplementedError(
            "请使用 load_kline(codes, days, adjust) 显式拉取"
        )

    def get_version_hash(self, df: pl.DataFrame) -> str:
        import hashlib
        date_min = str(df["date"].min()) if df.height else ""
        date_max = str(df["date"].max()) if df.height else ""
        n_assets = df["asset"].n_unique() if df.height else 0
        payload = (
            f"wudao|{self._as_of_date or ''}|{date_min}|{date_max}|"
            f"{n_assets}|{df.height}"
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def source_id(self) -> str:
        return "wudao_stock"


def _normalize_asset(code: str) -> str:
    """把代码规范化为带交易所后缀的资产标识（600519 → 600519.SH）。"""
    code = code.strip()
    if "." in code:
        return code.upper()
    if code.startswith(("6", "9", "5")):
        return f"{code}.SH"
    if code.startswith(("0", "1", "2", "3")):
        return f"{code}.SZ"
    return code


def fetch_kline_to_long(
    base_url: str, api_key: str, codes: List[str],
    days: int = 150, adjust: str = "qfq",
    contract: Optional[DataContract] = None,
    *, event_log: SqliteEventLog,
) -> Tuple[pl.DataFrame, WudaoDataSource]:
    """便捷入口：拉取并返回 (长表, 数据源实例)。"""
    src = WudaoDataSource(base_url, api_key, contract=contract,
                          event_log=event_log)
    df = src.load_kline(codes, days=days, adjust=adjust)
    return df, src
