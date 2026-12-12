"""
v5.8 悟道 A 股 MCP 数据源测试。

覆盖：
- 单股返回归一化（stock 在顶层 + rows）
- 批量返回归一化（items[]）
- 单位换算：pct_chg(%)/turnover_rate(%) → returns/turnover(小数) ÷100
- 资产代码规范化（600519 → 600519.SH）
- 契约字段对齐（含 open/high/low/pre_close/amount 扩展）
- 单股逐拉（per_stock）与批量模式（per_stock=False）
- 额度耗尽优雅降级（保留已拉到的数据）
- 负向对照：days 超上限报错、非契约字段不进入输出

全部用 mock fetcher，不依赖真实 MCP（避免额度消耗 + 可离线跑）。
"""
import datetime as dt
import polars as pl
import pytest

from quant_swarm.core.data.wudao_source import (
    WudaoDataSource, _normalize_asset,
)
from quant_swarm.core.data.source import DataSourceError


# ---------------------------------------------------------------------------
# mock 数据构造
# ---------------------------------------------------------------------------

def _mock_single_row(date, code, close=10.0, pct_chg=1.0, turnover=2.0):
    return {
        "date": date, "open": close - 0.1, "high": close + 0.2,
        "low": close - 0.3, "close": close, "pre_close": close - 0.05,
        "vol": 1000.0, "amount": 100000.0,
        "turnover_rate": turnover, "pct_chg": pct_chg,
    }


def _make_single_kline(code, n_days=150):
    """构造单股 kline 返回（单股 code 路径：stock 在顶层）。"""
    rows = [
        _mock_single_row(
            (dt.date(2026, 1, 1) + dt.timedelta(days=i)).strftime("%Y%m%d"),
            code,
        )
        for i in range(n_days)
    ]
    return {
        "tool": "kline", "success": True,
        "data": {
            "stock": {"code": code, "name": f"股票{code}",
                       "tsCode": _normalize_asset(code)},
            "total": n_days, "returnedRows": n_days, "rows": rows,
        },
    }


def _make_batch_kline(codes, n_days=5):
    """构造批量 kline 返回（codes 路径：items[]）。"""
    items = []
    for code in codes:
        rows = [
            _mock_single_row(
                (dt.date(2026, 1, 1) + dt.timedelta(days=i)).strftime("%Y%m%d"),
                code,
            )
            for i in range(n_days)
        ]
        items.append({
            "stock": {"code": code, "name": f"股票{code}",
                       "tsCode": _normalize_asset(code)},
            "total": n_days, "returnedRows": n_days, "rows": rows,
        })
    return {
        "tool": "kline", "success": True,
        "data": {"batch": True, "total": len(codes),
                 "successCount": len(codes), "items": items},
    }


def _make_fetcher(handler):
    """构造 fetcher：fetcher(method, params) -> 完整 _rpc 返回 dict。"""
    def fetcher(method, params):
        arguments = params.get("arguments", {})
        return {"jsonrpc": "2.0", "id": 1, "result": {
            "content": [{"type": "text",
                         "text": __import__("json").dumps(handler(arguments))}],
        }}
    return fetcher


def _mk_src(handler, *, event_log):
    return WudaoDataSource(event_log=event_log, 
        base_url="http://mock", api_key="k",
        fetcher=_make_fetcher(handler),
    )


# ---------------------------------------------------------------------------
# 测试
# ---------------------------------------------------------------------------

def test_normalize_asset():
    assert _normalize_asset("600519") == "600519.SH"
    assert _normalize_asset("000001") == "000001.SZ"
    assert _normalize_asset("300750") == "300750.SZ"
    assert _normalize_asset("688256") == "688256.SH"
    assert _normalize_asset("600519.SH") == "600519.SH"
    assert _normalize_asset("000001.SZ") == "000001.SZ"


def test_single_stock_normalize_and_unit_scale(tmp_event_log, ):
    src = _mk_src(lambda args: _make_single_kline("600519", n_days=10), event_log=tmp_event_log)
    df = src.load_kline(["600519"], days=10, adjust="qfq", per_stock=True)

    assert df.height == 10
    assert df["asset"].n_unique() == 1
    assert df["asset"][0] == "600519.SH"
    # 字段齐全（含扩展的 OHLC）
    expected = {"date", "asset", "open", "high", "low", "close",
                "pre_close", "volume", "amount", "turnover", "returns"}
    assert expected.issubset(set(df.columns))
    # 单位换算：pct_chg=1.0(%) → returns=0.01；turnover_rate=2.0(%) → 0.02
    assert abs(df["returns"][0] - 0.01) < 1e-9
    assert abs(df["turnover"][0] - 0.02) < 1e-9
    # date 是 Date 类型
    assert df["date"].dtype == pl.Date


def test_batch_normalize(tmp_event_log, ):
    src = _mk_src(lambda args: _make_batch_kline(
        args.get("codes", []), n_days=5), event_log=tmp_event_log)
    df = src.load_kline(["600519", "000001"], days=5, per_stock=False)

    assert df["asset"].n_unique() == 2
    assert df.height == 10  # 2 只 × 5 天
    assert set(df["asset"].unique()) == {"600519.SH", "000001.SZ"}


def test_per_stock_uses_code_parameter(tmp_event_log, ):
    """单股逐拉模式必须用 code 参数（而非 codes），避免预算截断。"""
    seen = []
    def handler(args):
        seen.append(args)
        return _make_single_kline(args.get("code", ""), n_days=3)
    src = _mk_src(handler, event_log=tmp_event_log)
    src.load_kline(["600519", "000001"], days=3, per_stock=True)

    assert len(seen) == 2
    assert all("code" in a and "codes" not in a for a in seen)
    assert seen[0]["code"] == "600519"
    assert seen[1]["code"] == "000001"


def test_days_over_limit_raises(tmp_event_log, ):
    src = _mk_src(lambda args: _make_single_kline("600519", n_days=1), event_log=tmp_event_log)
    with pytest.raises(DataSourceError):
        src.load_kline(["600519"], days=151, per_stock=True)


def test_quota_exhausted_graceful_degrade(tmp_event_log, ):
    """额度耗尽时保留已拉到的数据，不抛异常。"""
    call_count = {"n": 0}
    def handler(args):
        call_count["n"] += 1
        code = args.get("code", "")
        if code == "000002":  # 第二只触发额度耗尽
            # 返回顶层 error 结构（真实 MCP 的额度耗尽形态）
            return {"__error__": "当前 API Key 的今日免费额度已用完（50 次/天）"}
        return _make_single_kline(code, n_days=5)

    # 定制 fetcher：handler 返回 {"__error__": ...} 时，转成 MCP error 响应
    def fetcher(method, params):
        import json
        arguments = params.get("arguments", {})
        result = handler(arguments)
        if isinstance(result, dict) and "__error__" in result:
            return {"jsonrpc": "2.0", "id": 1,
                    "error": {"code": -1, "message": result["__error__"]}}
        return {"jsonrpc": "2.0", "id": 1, "result": {
            "content": [{"type": "text", "text": json.dumps(result)}],
        }}

    src = WudaoDataSource(event_log=tmp_event_log, base_url="http://mock", api_key="k",
                          fetcher=fetcher)
    df = src.load_kline(["600519", "000002", "000003"],
                        days=5, per_stock=True)
    # 应保留第一只（5 行），额度耗尽后停止，后续跳过
    assert df.height == 5
    assert df["asset"].n_unique() == 1
    assert df["asset"][0] == "600519.SH"


def test_non_contract_fields_excluded(tmp_event_log, ):
    """非契约字段（如 volumeRatio）不进入输出。"""
    def handler(args):
        data = _make_single_kline("600519", n_days=3)
        # 注入一个非契约字段
        for r in data["data"]["rows"]:
            r["volume_ratio"] = 1.5
        return data
    src = _mk_src(handler, event_log=tmp_event_log)
    df = src.load_kline(["600519"], days=3, per_stock=True)
    assert "volume_ratio" not in df.columns
    assert "volume_ratio" not in df.columns


def test_version_hash_stable(tmp_event_log, ):
    src = _mk_src(lambda args: _make_single_kline("600519", n_days=5), event_log=tmp_event_log)
    df = src.load_kline(["600519"], days=5, per_stock=True)
    h1 = src.get_version_hash(df)
    h2 = src.get_version_hash(df)
    assert h1 == h2
    assert len(h1) == 16


def test_contract_has_extended_ohlc_fields():
    """契约必须包含 open/high/low/pre_close/amount（v5.8 扩展）。"""
    from quant_swarm.core.data import DEFAULT_DATA_CONTRACT
    names = set(DEFAULT_DATA_CONTRACT.get_field_names())
    for f in ("open", "high", "low", "pre_close", "amount"):
        assert f in names, f"契约缺字段 {f}"
