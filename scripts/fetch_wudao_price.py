"""
悟道 A 股 MCP 真实数据拉取 + 落盘脚本（v5.8）。

用法（免费 key 日额度 50 次，单只逐拉保证数据完整）：
    python -m scripts.fetch_wudao_price [--codes 600519,000001,...] [--days 150]

默认股票池为成交额榜前 30 只（覆盖沪深主板/创业板/科创板，流动性最好）。
拉取后走 IngestPipeline 落盘到 D:\\quant_data\\parquet\\wudao_price。

关键约束（实测结论，勿改）：
1. 免费 key 日额度 50 次/天；批量 codes 会被全局响应预算截断 rows（部分
   股票只返回 30~75 根），因此必须 per_stock=True 单只逐拉。
2. days 上限 150（服务端 maxRows 上限）；次新股（如 688825）上市时间短，
   可用 K 线不足 150 根属正常数据事实，非错误。
3. adjust=qfq 前复权；pct_chg/turnover_rate 为百分比，WudaoDataSource
   内部已 ÷100 转小数。
4. 北京时间 09:15-10:30 免费 key 暂停服务（FREE_TIER_MARKET_OPEN_RESTRICTED）。

运行前请确认环境变量或直接改 API_KEY：
    WUDAO_API_KEY=lb_xxx python -m scripts.fetch_wudao_price
"""
import os
import sys
from pathlib import Path

# 独立脚本自包含引导：把仓库 src 提到 sys.path 最前，避开 .venv/core 影子包
_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC in sys.path:
    sys.path.remove(_SRC)
sys.path.insert(0, _SRC)

from quant_swarm.core.data import (
    WudaoDataSource, DataLayout, IngestPipeline,
)
from quant_swarm.core.event_log import SqliteEventLog

BASE_URL = "https://stock.quicktiny.cn/api/mcp"
API_KEY = os.environ.get(
    "WUDAO_API_KEY",
    "lb_642bf388b7801c849a0a1cb3ba695f30c73d17ee15efdf05eb8aef7eb81de6ba",
)

# 成交额榜前 30 只（2026-11-27 拉取时的榜单，可自行替换）
DEFAULT_CODES = [
    "300308", "300502", "688825", "688256", "300750", "300394",
    "688981", "002384", "300476", "601138", "002463", "603986",
    "300059", "601899", "688012", "600183", "688347", "000725",
    "688041", "688008", "688498", "002475", "002242", "002371",
    "600036", "300604", "603259", "600487", "600519", "600410",
]


def main():
    codes = DEFAULT_CODES
    days = 150
    source_id = "wudao_price_v2"
    if "--codes" in sys.argv:
        i = sys.argv.index("--codes")
        codes = sys.argv[i + 1].split(",")
    if "--days" in sys.argv:
        i = sys.argv.index("--days")
        days = int(sys.argv[i + 1])
    if "--source-id" in sys.argv:
        i = sys.argv.index("--source-id")
        source_id = sys.argv[i + 1]

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fetch_wudao_price_events.db"))
    src = WudaoDataSource(BASE_URL, API_KEY, event_log=event_log)
    print(f"开始拉取 {len(codes)} 只股票 × {days} 天（单只逐拉）...")
    df = src.load_kline(codes, days=days, adjust="qfq", per_stock=True)

    if df.height == 0:
        print("未拉到任何数据（可能额度已耗尽，明日重试）")
        return 1

    n_assets = df["asset"].n_unique()
    print(f"拉取完成：{df.height} 行，{n_assets} 只，"
          f"{df['date'].n_unique()} 天，"
          f"日期 {df['date'].min()} -> {df['date'].max()}")

    pipeline = IngestPipeline(layout, event_log=event_log)
    result = pipeline.ingest_dataframe(
        df, source_id=source_id, batch_id=f"wudao_{days}d",
    )
    print("落盘完成：", result.to_dict())
    return 0


if __name__ == "__main__":
    sys.exit(main())
