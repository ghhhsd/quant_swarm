"""v5.11 FTShare MCP 数据源：分页、字段映射、PIT 与 asset 规范化。"""
import datetime as _dt

import pytest

import polars as pl

from quant_swarm.core.data import FTShareDataSource, FTShareFetchStats
from quant_swarm.core.data.ftshare_source import _to_asset, load_api_key, _FIELD_MAP
from quant_swarm.core.event_log import SqliteEventLog


def _fake_pages(kind, norm_count=2):
    """构造可注入 fetcher：按 page 返回模拟数据，含 metadata.pagination。"""
    tool_page_size = 200 if kind == "valuation" else 500
    total = 2 * tool_page_size + 5

    def fetcher(tool, args):
        page = args["page"]
        size = args["page_size"]
        start = (page - 1) * size
        if start >= total:
            rows = []
        else:
            rows = []
            base = _dt.date(2020, 1, 2)
            for i in range(start, min(start + size, total)):
                # 同资产不同日期，避免 (date, asset) 去重折叠
                trade_date = (base + _dt.timedelta(days=i)).isoformat()
                code = "600519" if i % 2 == 0 else "000001"
                if kind == "valuation":
                    rows.append({
                        "trade_date": trade_date, "stock_code": code,
                        "total_market_cap": str(1.8e12 + i),
                        "pe_ttm": "22.4", "pb_mrq": "7.36", "ps_ttm": "10.55",
                    })
                else:
                    rows.append({
                        "trade_date": trade_date, "code": code,
                        "main_net": str(1e8 + i),
                    })
        return {
            "data": rows,
            "metadata": {"pagination": {
                "page": page, "page_size": size,
                "pages": (total + size - 1) // size,
                "total": total, "has_more": start + size < total,
            }},
        }

    return fetcher


def test_to_asset_formats():
    assert _to_asset("600519") == "600519.SH"
    assert _to_asset("000001") == "000001.SZ"
    assert _to_asset("688981.SH") == "688981.SH"
    assert _to_asset("300750.XSHE") == "300750.XSHE"  # 长后缀保留


def test_field_map_has_required_fields():
    assert _FIELD_MAP["valuation"]["total_market_cap"] == "market_cap"
    assert _FIELD_MAP["flow"]["main_net"] == "main_net_inflow"


@pytest.mark.parametrize("kind,expected_col", [
    ("valuation", "market_cap"),
    ("flow", "main_net_inflow"),
])
def test_load_history_pagination_and_fields(tmp_path, kind, expected_col):
    elog = SqliteEventLog(str(tmp_path / "events.jsonl"))
    src = FTShareDataSource(fetcher=_fake_pages(kind), event_log=elog)
    df = src.load_history(["600519", "000001"], kind=kind,
                          start="20201130", end="20261127")
    # fake fetcher 每次分页返回体混入两只代码，去重后行数取决于代码分布；
    # 这里只验证分页确实拉满 + 两只资产齐全 + 字段非空
    assert df.height >= 405
    assert df["asset"].n_unique() == 2
    assert set(df["asset"].to_list()) <= {"600519.SH", "000001.SZ"}
    assert expected_col in df.columns
    assert df[expected_col].null_count() == 0
    assert df.schema["date"] == pl.Date
    assert src.last_stats.kind == kind
    assert src.last_stats.n_rows_final == df.height


def test_load_history_unknown_kind_raises(tmp_path):
    elog = SqliteEventLog(str(tmp_path / "events.jsonl"))
    src = FTShareDataSource(fetcher=_fake_pages("valuation"), event_log=elog)
    with pytest.raises(Exception, match="未知 kind"):
        src.load_history(["600519"], kind="bad")


def test_load_api_key_from_mcp_config():
    """真实 mcp.json 必须能读到 key（不打印明文）。"""
    key = load_api_key()
    assert isinstance(key, str) and len(key) > 10


def test_rpc_tolerates_empty_notification_body(monkeypatch, tmp_path):
    """notifications/initialized 返回 202/204 空 body 不应报错（实测坑）。"""
    import io

    class _FakeResp:
        headers = {"Mcp-Session-Id": "sess-1"}

        def read(self):
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    elog = SqliteEventLog(str(tmp_path / "events.jsonl"))
    src = FTShareDataSource(api_key="dummy", event_log=elog)
    monkeypatch.setattr(
        "quant_swarm.core.data.ftshare_source.urllib.request.urlopen",
        lambda req, timeout: _FakeResp(),
    )
    session, payload = src._rpc(
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        need_session=False,
    )
    assert session == "sess-1"
    assert payload == {}
