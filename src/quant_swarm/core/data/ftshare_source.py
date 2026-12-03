"""
FTShare MCP 数据源（v5.11）。

封装 market.ft.tech/gateway/mcp 的两个只读取数工具：
  - ft_v1_eastmoney_stock_valuation：个股日估值（含 total_market_cap 市值）
  - ft_v1_eastmoney_stock_flow：个股日资金流（main_net 主力净流入）

关键设计：
1. MCP streamable HTTP：initialize → 取 Mcp-Session-Id → notifications/initialized
   → tools/call（带会话 ID + MCP-Protocol-Version + FTSHARE_API_KEY）。
2. 分页：估值 page_size≤200、资金流 page_size≤500，按 metadata.pagination.pages
   自动翻页；实测 600519 估值 1454 行(8页)、资金流 703 行(2页)。
3. 单位：total_market_cap / main_net 均为元，直接落契约字段，不做换算。
4. fetcher 可注入（签名 fetcher(tool_name, arguments) -> dict），测试不联网。
5. 输出已是契约长表（date/asset + 扩展字段），IngestPipeline 直接透传。

纪律：FTShare 是"随用随查"代理，只能用于一次性导入落 L1，不得在
Orchestrator 运行时直连（见 docs/factor_mining_implementation_plan.md §24）。
"""
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional
import hashlib
import json
import time
import urllib.error
import urllib.request

import polars as pl

from quant_swarm.core.data.contract import DataContract, DEFAULT_DATA_CONTRACT
from quant_swarm.core.data.source import DataSource, DataSourceError, _coerce_contract_dtypes
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import FTSHARE_FETCHED

DEFAULT_FTSHARE_URL = "https://market.ft.tech/gateway/mcp"
_MCP_VERSION = "2025-06-18"

# kind → (工具名, 单页上限)
TOOL_SPECS: Dict[str, tuple] = {
    "valuation": ("ft_v1_eastmoney_stock_valuation", 200),
    "flow": ("ft_v1_eastmoney_stock_flow", 500),
}

# 工具原始字段 → 契约字段（大小写敏感，按实测返回）
_VALUATION_FIELDS: Dict[str, str] = {
    "trade_date": "date",
    "stock_code": "asset",
    "total_market_cap": "market_cap",
    "pe_ttm": "pe_ratio",
    "pb_mrq": "pb_ratio",
    "ps_ttm": "ps_ratio",
}
_FLOW_FIELDS: Dict[str, str] = {
    "trade_date": "date",
    "code": "asset",
    "main_net": "main_net_inflow",
}
_FIELD_MAP: Dict[str, Dict[str, str]] = {
    "valuation": _VALUATION_FIELDS,
    "flow": _FLOW_FIELDS,
}


@dataclass
class FTShareFetchStats:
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


def _to_asset(code: str) -> str:
    """6 位裸码 → 600519.SH / 000001.SZ。"""
    code = str(code).strip()
    if "." in code:
        base, market = code.split(".", 1)
        return f"{base}.{market.upper()}"
    digits = code.split(".")[0]
    if digits.startswith(("6", "9", "5")):
        return f"{digits}.SH"
    if digits.startswith(("0", "1", "2", "3")):
        return f"{digits}.SZ"
    return code


def load_api_key(config_path: Optional[str] = None) -> str:
    """从 ~/.workbuddy/mcp.json 读取 FTSHARE_API_KEY（不明文落代码）。"""
    import os
    path = config_path or os.path.join(
        os.path.expanduser("~"), ".workbuddy", "mcp.json"
    )
    with open(path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    try:
        return cfg["mcpServers"]["ftshare"]["headers"]["FTSHARE_API_KEY"]
    except KeyError as exc:
        raise DataSourceError(f"mcp.json 缺少 FTSHARE_API_KEY 配置: {exc}")


class FTShareDataSource(DataSource):
    """
    FTShare MCP 数据源。

    用法：
        src = FTShareDataSource()
        df = src.load_history(["600519"], kind="valuation", years=6)

    测试：
        src = FTShareDataSource(fetcher=lambda tool, args: {...})
    """

    def __init__(
        self,
        base_url: str = DEFAULT_FTSHARE_URL,
        api_key: Optional[str] = None,
        contract: Optional[DataContract] = None,
        event_log: Optional[EventLog] = None,
        fetcher: Optional[Callable] = None,
        request_interval: float = 0.4,
        max_retries: int = 3,
    ):
        super().__init__(contract, event_log)
        self.base_url = base_url
        self.api_key = api_key or load_api_key()
        self.fetcher = fetcher
        self.request_interval = request_interval
        self.max_retries = max_retries
        self._session_id: Optional[str] = None
        self._version = _MCP_VERSION
        self._last_request_at = 0.0
        self.last_stats: Optional[FTShareFetchStats] = None

    # ------------------------------------------------------------------
    # MCP 会话
    # ------------------------------------------------------------------
    def _rpc(self, payload: dict, need_session: bool = True) -> tuple:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "FTSHARE_API_KEY": self.api_key,
        }
        if need_session and self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
            headers["MCP-Protocol-Version"] = self._version

        req = urllib.request.Request(
            self.base_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=90) as resp:
            session = resp.headers.get("Mcp-Session-Id")
            raw = resp.read().decode("utf-8", "replace")
        # notifications/initialized 等通知类请求可能返回 202/204 空 body，
        # 这不是错误，直接返回空 dict。
        if not raw.strip():
            return session, {}
        return session, self._parse_rpc_response(raw)

    @staticmethod
    def _parse_rpc_response(raw: str) -> dict:
        raw = raw.strip()
        if raw.startswith("{"):
            return json.loads(raw)
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                candidate = line[len("data:"):].strip()
                if candidate and candidate != "[DONE]":
                    try:
                        return json.loads(candidate)
                    except json.JSONDecodeError:
                        continue
        raise DataSourceError(f"无法解析 FTShare MCP 响应: {raw[:200]}")

    def _ensure_session(self) -> None:
        if self._session_id or self.fetcher is not None:
            return
        session, resp = self._rpc(
            {
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {
                    "protocolVersion": _MCP_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "quant-swarm-ingest", "version": "1.0"},
                },
            },
            need_session=False,
        )
        if "error" in resp:
            raise DataSourceError(f"FTShare initialize 失败: {resp['error']}")
        self._session_id = session
        self._version = resp.get("result", {}).get("protocolVersion", _MCP_VERSION)
        self._rpc(
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        )

    def _throttle(self) -> None:
        if self.fetcher is not None:
            return
        elapsed = time.time() - self._last_request_at
        if elapsed < self.request_interval:
            time.sleep(self.request_interval - elapsed)
        self._last_request_at = time.time()

    # ------------------------------------------------------------------
    # 工具调用与分页
    # ------------------------------------------------------------------
    def _call_tool_page(self, tool: str, arguments: dict) -> dict:
        """单页调用，含退避重试（503/429 等瞬时错误）。"""
        if self.fetcher is not None:
            return self.fetcher(tool, arguments)
        self._ensure_session()
        last = None
        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                time.sleep(2 ** attempt)
            self._throttle()
            try:
                _, resp = self._rpc(
                    {
                        "jsonrpc": "2.0", "id": int(time.time() * 1000) % 100000,
                        "method": "tools/call",
                        "params": {"name": tool, "arguments": arguments},
                    },
                )
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504):
                    raise DataSourceError(f"FTShare {tool} HTTP {exc.code}")
                last = f"HTTP {exc.code}"
                continue
            if "error" in resp:
                err = resp["error"]
                code = err.get("code", "")
                if code == "UPSTREAM_PERMISSION_DENIED":
                    raise DataSourceError(
                        f"FTShare {tool} 套餐无权限: {err.get('message', '')}"
                    )
                raise DataSourceError(f"FTShare {tool} 调用失败: {err}")
            result = resp.get("result", {})
            if result.get("isError"):
                block = result.get("content", [{}])[0]
                raise DataSourceError(
                    f"FTShare {tool} 返回错误: {block.get('text', '?')[:200]}"
                )
            for block in result.get("content", []):
                if block.get("type") == "text":
                    return json.loads(block.get("text", "{}"))
            return {}
        raise DataSourceError(f"FTShare {tool} 重试耗尽: {last}")

    def _fetch_one(self, code: str, kind: str, start: str, end: str) -> List[dict]:
        """拉单只股票全部分页，返回原始行 dict 列表。"""
        tool, page_size = TOOL_SPECS[kind]
        arguments = {
            "start_date": start, "end_date": end,
            "page": 1, "page_size": page_size,
        }
        if kind == "valuation":
            arguments["symbol"] = code
        else:
            arguments["symbol"] = code

        rows: List[dict] = []
        pages = None
        for page in range(1, 100):  # 防御性上限
            arguments["page"] = page
            payload = self._call_tool_page(tool, arguments)
            data = payload.get("data", [])
            if not isinstance(data, list):
                data = []
            rows.extend(data)
            meta = payload.get("metadata", {}) or {}
            pagination = meta.get("pagination", {}) or {}
            if pages is None:
                pages = pagination.get("pages")
            if pages is None:
                # fetcher 注入场景可能无 metadata：按是否满页判断
                if len(data) < page_size:
                    break
            elif page >= pages:
                break
            if not data:
                break
        return rows

    # ------------------------------------------------------------------
    # 归一化与对外接口
    # ------------------------------------------------------------------
    def load_history(self, codes: List[str], kind: str,
                     years: float = 6.0,
                     start: Optional[str] = None,
                     end: Optional[str] = None) -> pl.DataFrame:
        if kind not in TOOL_SPECS:
            raise DataSourceError(f"未知 kind: {kind}，允许: {list(TOOL_SPECS)}")
        end = end or time.strftime("%Y%m%d")
        if start is None:
            start = f"{int(end[:4]) - max(1, int(years))}0101"

        field_map = _FIELD_MAP[kind]
        frames: List[pl.DataFrame] = []
        n_requests = 0
        n_raw = 0
        for code in codes:
            rows = self._fetch_one(code, kind, start, end)
            n_requests += 1
            n_raw += len(rows)
            if not rows:
                continue
            records = []
            for row in rows:
                rec = {}
                for src, dst in field_map.items():
                    if src in row:
                        rec[dst] = row[src]
                if "asset" in rec:
                    rec["asset"] = _to_asset(rec["asset"])
                if rec.get("date"):
                    records.append(rec)
            if not records:
                continue
            frame = _coerce_contract_dtypes(pl.DataFrame(records), self.contract)
            frames.append(frame)

        if not frames:
            return self._empty_frame(kind)

        df = (
            pl.concat(frames, how="vertical")
            .sort([self.contract.time_index_field, self.contract.asset_id_field])
            .unique(subset=[self.contract.time_index_field,
                            self.contract.asset_id_field], keep="last")
        )
        self.last_stats = FTShareFetchStats(
            kind=kind, n_requests=n_requests, n_rows_raw=n_raw,
            n_rows_final=df.height, n_assets=df["asset"].n_unique(),
            date_min=str(df["date"].min()), date_max=str(df["date"].max()),
        )
        self.event_log.append(FTSHARE_FETCHED, self.last_stats.to_dict())
        return df

    @staticmethod
    def _empty_frame(kind: str) -> pl.DataFrame:
        schema = {"date": pl.Date, "asset": pl.Utf8}
        if kind == "valuation":
            schema.update({
                "market_cap": pl.Float64, "pe_ratio": pl.Float64,
                "pb_ratio": pl.Float64, "ps_ratio": pl.Float64,
            })
        else:
            schema["main_net_inflow"] = pl.Float64
        return pl.DataFrame(schema=schema)

    # ------------------------------------------------------------------
    # DataSource 抽象方法
    # ------------------------------------------------------------------
    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        raise NotImplementedError("请使用 load_history(codes, kind, ...) 显式拉取")

    def get_version_hash(self, df: pl.DataFrame) -> str:
        payload = (
            f"ftshare|{df.height}|"
            f"{df['date'].min() if df.height else ''}|"
            f"{df['date'].max() if df.height else ''}"
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def source_id(self) -> str:
        return "ftshare"
