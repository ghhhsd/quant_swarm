"""回归测试：build_fused_all.load_deep 必须以覆盖最广的源为主表。

2026-12-04 事故：初版以 fused（30 只 / 68K 行）作 join 主表，把
FTShare 全市场估值（9.7M 行）当"新列"左连，导致 fused_deep 里
market_cap 只覆盖 0.4%。本测试用极小样本锁死主表选择逻辑。
"""
import importlib.util
import sys
from pathlib import Path

import polars as pl
import pytest

_ROOT = Path(__file__).resolve().parents[4]
_SCRIPTS = _ROOT / "scripts" / "build_fused_all.py"
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from quant_swarm.core.data import DataLayout  # noqa: E402


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("build_fused_all", _SCRIPTS)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _write_partitioned(root: Path, source_id: str, df: pl.DataFrame) -> None:
    d = root / "parquet" / source_id
    d.mkdir(parents=True, exist_ok=True)
    for date, grp in df.group_by("date", maintain_order=True):
        grp.write_parquet(d / f"date={date}" / "part.parquet")


def test_ftshare_all_uses_widest_source_as_base(tmp_path, mod):
    """估值源有 3 只 × 2 天，fused 只有 1 只 → deep 必须保留 3 只。"""
    layout = DataLayout(str(tmp_path))
    dates = [__import__("datetime").date(2024, 1, 1),
             __import__("datetime").date(2024, 1, 2)]

    # 全市场估值：3 只 × 2 天（每天 3 行，共 6 行）
    import datetime as dt
    val = pl.DataFrame({
        "date": [d for d in dates for _ in range(3)],
        "asset": ["000001.SZ", "000002.SZ", "600000.SH"] * 2,
        "market_cap": [1e11, 2e11, 3e11] * 2,
        "pe_ratio": [10.0, 11.0, 12.0] * 2,
        "pb_ratio": [1.0, 1.1, 1.2] * 2,
        "ps_ratio": [2.0, 2.1, 2.2] * 2,
    })
    # 资金流：只有 2 只 × 2 天
    flow = pl.DataFrame({
        "date": [d for d in dates for _ in range(2)],
        "asset": ["000001.SZ", "000002.SZ"] * 2,
        "main_net_inflow": [1e6, 2e6, 3e6, 4e6],
    })
    # fused：仅 1 只 × 2 天，且带独有字段 roe
    fused = pl.DataFrame({
        "date": dates,
        "asset": ["000001.SZ"] * 2,
        "market_cap": [9e10] * 2,   # 旧值，应被 FTShare 覆盖
        "pe_ratio": [9.0] * 2,
        "pb_ratio": [0.9] * 2,
        "ps_ratio": [1.9] * 2,
        "roe": [0.15] * 2,
        "gross_margin": [0.4] * 2,
        "turnover": [0.03] * 2,
    })

    for sid, df in (("ftshare_valuation_all", val),
                    ("ftshare_capital_flow_all", flow),
                    ("fused", fused)):
        for date, grp in df.group_by("date", maintain_order=True):
            p = layout.source_parquet_dir(sid) / f"date={date}"
            p.mkdir(parents=True, exist_ok=True)
            grp.write_parquet(p / "part.parquet")

    deep = mod.load_deep(layout, "ftshare_all")

    # 主表必须是 3 只 × 2 天 = 6 行，而不是 fused 的 2 行
    assert deep.height == 6, f"deep 行数应为 6，实际 {deep.height}"
    assert deep["asset"].n_unique() == 3
    # 新源估值必须覆盖全部 6 行，旧值不能反客为主
    assert deep["market_cap"].null_count() == 0
    assert set(deep["market_cap"].to_list()) == {1e11, 2e11, 3e11}
    assert set(deep["pe_ratio"].to_list()) == {10.0, 11.0, 12.0}
    # 资金流部分标的缺失 → 允许 null，但存在的行数值正确
    assert deep.filter(pl.col("asset") == "600000.SH")["main_net_inflow"].null_count() == 2
    # fused 独有列只落到那 1 只上
    assert deep.filter(pl.col("asset") == "000001.SZ")["roe"].to_list() == [0.15, 0.15]
    assert deep.filter(pl.col("asset") != "000001.SZ")["roe"].null_count() == 4


def test_fused_source_keeps_old_behavior(tmp_path, mod):
    """deep_source='fused' 仍只返回原 30 只（旧行为不破坏）。"""
    layout = DataLayout(str(tmp_path))
    d = __import__("datetime").date(2024, 1, 1)
    fused = pl.DataFrame({
        "date": [d, d], "asset": ["000001.SZ", "000002.SZ"],
        "market_cap": [1e11, 2e11], "pe_ratio": [10.0, 11.0],
        "pb_ratio": [1.0, 1.1], "ps_ratio": [2.0, 2.1],
    })
    p = layout.source_parquet_dir("fused") / f"date={d}"
    p.mkdir(parents=True, exist_ok=True)
    fused.write_parquet(p / "part.parquet")

    deep = mod.load_deep(layout, "fused")
    assert deep.height == 2
    assert "market_cap" in deep.columns
