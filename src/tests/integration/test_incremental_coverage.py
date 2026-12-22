"""
路线 B 全市场日更覆盖率与 PIT 断言测试（2026-12-22）。

回归根因：多源日更若只拉到部分标的，append_partitioned 会把残缺结果写成
占位分区并永久阻塞后续回填；financials_full 按披露日精确 join 则使日频
面板 roe 全空。本文件为两条链路的**可失败断言**，含负向对照。
"""
import importlib.util
import sys
from datetime import date as _date
from pathlib import Path

import polars as pl
import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import fetch_incremental as fi  # noqa: E402
import fetch_ftshare_all as ffa  # noqa: E402


def _load(filename: str):
    spec = importlib.util.spec_from_file_location(
        Path(filename).stem, _SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bfa = _load("build_fused_all.py")

DAY = _date(2026, 12, 22)
OLD = _date(2026, 12, 21)


def _panel(d: _date, n: int, *, null_close: bool = False) -> pl.DataFrame:
    return pl.DataFrame({
        "date": [d] * n,
        "asset": [f"{i:06d}.SZ" for i in range(n)],
        "close": [None if null_close and i == 0 else float(i + 1) for i in range(n)],
        "volume": [100.0 + i for i in range(n)],
        "roe": [0.05 + i * 0.001 for i in range(n)],
    })


def _write_partition(root: Path, source: str, d: _date, df: pl.DataFrame):
    p = root / source / f"date={d.isoformat()}"
    p.mkdir(parents=True, exist_ok=True)
    df.write_parquet(p / "data.parquet")


def test_ftshare_coverage_rejects_sparse_partition(tmp_path):
    """负向对照：新分区宽度不足阈值必须拒写（证明断言可失败）。"""
    out = tmp_path / "ftshare_valuation_all"
    (out / "date=2026-12-21").mkdir(parents=True)
    with pytest.raises(ValueError, match="拒写残缺分区"):
        ffa.assert_new_partition_coverage(_panel(DAY, 100), out, 5000, 0.8)


def test_ftshare_coverage_accepts_full_and_skips_existing(tmp_path):
    """正例：新分区达标、既有分区跳过；返回仅新日期列表。"""
    out = tmp_path / "ftshare_valuation_all"
    p = out / "date=2026-12-21"
    p.mkdir(parents=True, exist_ok=True)
    _panel(OLD, 10).write_parquet(p / "data.parquet")
    df = pl.concat([_panel(OLD, 5000), _panel(DAY, 4200)], how="vertical")
    new = ffa.assert_new_partition_coverage(df, out, 5000, 0.8)
    assert new == [DAY]


def test_fused_quality_rejects_low_rows_and_null_close(tmp_path):
    """负向对照：低行数与关键列空值均须拒绝落盘。"""
    out = tmp_path / "fused_all"
    with pytest.raises(ValueError, match="全市场下限"):
        bfa.assert_new_partition_quality(_panel(DAY, 100), out, 5000)
    with pytest.raises(ValueError, match="含空值"):
        bfa.assert_new_partition_quality(_panel(DAY, 5000, null_close=True), out, 5000)


def test_verify_full_chain_positive_and_negative(tmp_path):
    """正例链通过；fused_all 停更或残缺时严格失败。"""
    for name in ("market_daily", "ftshare_valuation_all",
                 "ftshare_capital_flow_all", "valuation_full", "fused_all"):
        _write_partition(tmp_path, name, DAY, _panel(DAY, 5000))
    rep = fi.verify_full_chain(tmp_path, DAY, 5000)
    assert rep["fused_all_rows"] == 5000
    assert rep["roe_nonnull"] == 5000

    _write_partition(tmp_path, "fused_all", DAY, _panel(DAY, 100))
    with pytest.raises(RuntimeError, match="残缺分区"):
        fi.verify_full_chain(tmp_path, DAY, 5000)

    _write_partition(tmp_path, "fused_all", DAY,
                     _panel(DAY, 5000).with_columns(pl.lit(None).cast(pl.Float64).alias("roe")))
    with pytest.raises(RuntimeError, match="roe 全空"):
        fi.verify_full_chain(tmp_path, DAY, 5000)


def test_pit_financials_asof_no_lookahead():
    """PIT as-of：披露前不可见、披露日可见、旧期不被未来数据覆盖。"""
    chunk = pl.DataFrame({
        "date": [_date(2026, 1, 5), _date(2026, 1, 10), _date(2026, 4, 20)],
        "asset": ["600519.SH"] * 3,
        "roe": [None, None, None],
    })
    fin = pl.DataFrame({
        "date": [_date(2026, 1, 10), _date(2026, 4, 20)],
        "asset": ["600519.SH", "600519.SH"],
        "report_date": ["2025-09-30", "2025-12-31"],
        "announce_date": ["2026-01-10", "2026-04-20"],
        "roe": [0.10, 0.25],
        "gross_margin": [0.50, 0.55],
        "yoy_revenue_growth": [0.02, 0.03],
    })
    out = bfa.apply_financials_pit(chunk, fin)
    assert out["roe"].to_list() == [None, 0.10, 0.25]
    assert out["report_date"].to_list() == [None, "2025-09-30", "2025-12-31"]
    # 负向对照：把披露日推到 chunk 之后，披露前必须仍为 null
    future = fin.with_columns(pl.lit(_date(2027, 1, 1)).alias("date"))
    out2 = bfa.apply_financials_pit(chunk, future)
    assert out2["roe"].null_count() == 3


def test_load_financials_pit_reads_glob_partitions(tmp_path):
    """回归守卫：按 date=*/*.parquet 读取 financials_full，不得用 glob.parent.exists()。

    负向对照：(fin_dir / 'date=*/*.parquet').parent 是字面 'date=*' 目录，
    即使 fin_dir 存在也恒为 False，旧实现因此跳过全部 210,436 行财务事件。
    """
    fin_dir = tmp_path / "financials_full"
    _write_partition(tmp_path, "financials_full", _date(2026, 10, 30),
                     pl.DataFrame({
                         "date": [_date(2026, 10, 30)],
                         "asset": ["000002.SZ"],
                         "report_date": ["2026-09-30"],
                         "announce_date": ["2026-10-30"],
                         "roe": [-0.228],
                         "gross_margin": [0.21],
                         "yoy_revenue_growth": [-0.05],
                     }))
    assert fin_dir.exists()
    assert not (fin_dir / bfa.BASE_GLOB).parent.exists()  # 旧判据恒假

    layout = type("L", (), {"source_parquet_dir": lambda self, name: tmp_path / name})()
    fin = bfa.load_financials_pit(layout)
    assert fin.height == 1
    assert fin["roe"].to_list() == [-0.228]


def test_incremental_finalize_also_fetches(monkeypatch):
    """回归守卫：--incremental --finalize 必须「先续拉再追加」，不得短路漏拉。

    负向对照：旧版单独 --finalize 只落盘、不拉取（保持历史语义）。
    """
    calls = []
    monkeypatch.setattr(ffa, "load_codes", lambda *a, **k: ["000001.SZ"])
    monkeypatch.setattr(ffa, "fetch_phase", lambda *a, **k: calls.append("fetch") or 0)
    monkeypatch.setattr(ffa, "finalize_phase", lambda *a, **k: calls.append("finalize") or 0)
    monkeypatch.setattr(ffa, "DataLayout", lambda: type("L", (), {"ensure_dirs": lambda self: self, "events_dir": Path(".")})())
    monkeypatch.setattr(ffa, "SqliteEventLog", lambda *a, **k: None)

    monkeypatch.setattr(sys, "argv",
                        ["fetch_ftshare_all.py", "--kind", "valuation",
                         "--incremental", "--finalize"])
    assert ffa.main() == 0
    assert calls == ["fetch", "finalize"]

    calls.clear()
    monkeypatch.setattr(sys, "argv",
                        ["fetch_ftshare_all.py", "--kind", "valuation", "--finalize"])
    assert ffa.main() == 0
    assert calls == ["finalize"]


def test_full_market_steps_contain_no_30_only_scripts():
    """守卫：全量日更 4 步全部指向全量脚本，不再引用任何 30 只脚本。"""
    steps = fi._steps("20261222", 5000, skip_price=False)
    names = [n for n, _ in steps]
    assert names == ["price", "depth", "valuation", "fuse"]
    for _, cmd in steps:
        script = Path(cmd[1]).name
        assert "30" not in script
        assert script in {
            "run_ths_daily.py", "fetch_ftshare_all.py",
            "build_valuation_full.py", "build_fused_all.py",
        }
