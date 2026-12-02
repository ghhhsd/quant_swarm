"""历史市值构造脚本的可失败断言测试（v5.14）。

覆盖：
- PIT 股本取「报告期 ≤ 目标日」最近一期，不用未来数据；
- 面值/口径系数标定正向 + 非法输入负向对照；
- 构造表市值 = PIT股本 × 不复权价 × 系数，稀疏字段留 NaN；
- 无 PIT 股本 / 无价格时输出空表（不编造）；
- 代码后缀按交易所映射。

全部离线（fetcher 注入），不依赖联网或真实数据目录。
"""
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from build_market_cap import (  # noqa: E402
    asset_id,
    build_market_cap_for_asset,
    calibrate_coefficient,
    pit_shares,
)


SHARES = [("20231231", 1000.0), ("20240331", 1200.0), ("20240630", 1200.0)]


def test_pit_shares_strictly_past():
    """PIT：只取报告期 ≤ 目标日的最近一期，绝不取未来报告期。"""
    assert pit_shares(SHARES, "2024-01-01")[1] == 1000.0
    assert pit_shares(SHARES, "2024-02-01")[1] == 1000.0
    assert pit_shares(SHARES, "2024-05-01")[1] == 1200.0
    assert pit_shares(SHARES, "2024-06-30")[1] == 1200.0
    assert pit_shares(SHARES, "2020-01-01") is None


def test_pit_shares_negative_future_only():
    """负向对照：目标日早于所有报告期时返回 None，不返回首期。"""
    assert pit_shares([("20240630", 100.0)], "2024-01-01") is None


def test_calibrate_coefficient_positive():
    """系数 = FTShare市值 ÷ (股本 × 不复权价)，1 元面值股票应为 1。"""
    assert calibrate_coefficient(1200.0, 100.0, 12.0) == 1.0
    assert calibrate_coefficient(12000.0, 100.0, 12.0) == 10.0


@pytest.mark.parametrize("args", [
    (0.0, 100.0, 12.0),
    (-1.0, 100.0, 12.0),
    (float("nan"), 100.0, 12.0),
    (float("inf"), 100.0, 12.0),
    (1200.0, 0.0, 12.0),
    (1200.0, 100.0, 0.0),
    (1200.0, -100.0, 12.0),
])
def test_calibrate_coefficient_negative(args):
    """负向对照：非法输入（≤0 / NaN / inf）一律不产出系数。"""
    assert calibrate_coefficient(*args) is None


def test_build_market_cap_positive():
    """构造：市值 = PIT股本 × 不复权价 × 系数；稀疏字段保持 NaN。"""
    def fetch(code, start, end):
        return {"2024-01-02": 10.0, "2024-01-03": 11.0}

    df = build_market_cap_for_asset(
        "600519", SHARES, fetch, 1.0, ["2024-01-02", "2024-01-03"]
    )
    assert df.height == 2
    # 两个日期都早于 20240331 报告期，PIT 只能取 20231231 的 1000 股
    assert df["market_cap"][0] == 10000.0   # 1000 × 10
    assert df["market_cap"][1] == 11000.0   # 1000 × 11（非 1200 × 11）
    assert df["asset"][0] == "600519.SH"
    assert df["pe_ratio"][0] is None
    assert df["pb_ratio"][0] is None
    assert df["ps_ratio"][0] is None


def test_build_market_cap_with_coefficient():
    """面值非 1 元：系数必须乘进市值（601899 的 10 倍口径）。"""
    def fetch(code, start, end):
        return {"2024-01-02": 10.0}

    df = build_market_cap_for_asset(
        "601899", [("20231231", 100.0)], fetch, 10.0, ["2024-01-02"]
    )
    assert df.height == 1
    assert df["market_cap"][0] == 10000.0


def test_build_market_cap_no_shares():
    """负向对照：无可用 PIT 股本 → 空表，不编造市值。"""
    def fetch(code, start, end):
        return {"2024-01-02": 10.0}

    df = build_market_cap_for_asset("600519", [], fetch, 1.0, ["2024-01-02"])
    assert df.height == 0


def test_build_market_cap_no_price():
    """负向对照：区间内无不复权价格 → 空表。"""
    def no_fetch(code, start, end):
        return {}

    df = build_market_cap_for_asset(
        "600519", SHARES, no_fetch, 1.0, ["2024-01-02"]
    )
    assert df.height == 0


def test_build_market_cap_empty_dates():
    """负向对照：空交易日列表 → 空表。"""
    def fetch(code, start, end):
        return {"2024-01-02": 10.0}

    df = build_market_cap_for_asset("600519", SHARES, fetch, 1.0, [])
    assert df.height == 0


def test_asset_id_suffix():
    """代码后缀按交易所映射：沪 6/9 → SH，深 0/3 → SZ，北 8/92 → BJ。"""
    assert asset_id("600519") == "600519.SH"
    assert asset_id("000001") == "000001.SZ"
    assert asset_id("300750") == "300750.SZ"
    assert asset_id("688981") == "688981.SH"
