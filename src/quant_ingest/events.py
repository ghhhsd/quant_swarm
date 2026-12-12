"""数据接入侧事件名真相源（阶段 2 起独立于主项目）。

纪律：本模块是生产侧事件名的**唯一**权威来源；`quant_swarm.core.events`
只登记研究/流程侧事件名，两者不得重复登记同一事件名
（`tests/architecture/test_quant_ingest_extraction.py` 断言无交集）。

新增事件名：先在此加常量，再用常量 `append(...)`——守护测试会静态扫描
`src/quant_ingest` 下所有 `append("字面量")` 并要求已登记。
"""

# L1 物化层读写留痕
DATA_LOADED = "data_loaded"
DATA_APPENDED = "data_appended"
DATA_BATCH_COMMITTED = "data_batch_committed"
DATA_EXTRA_FIELDS = "data_extra_fields"
DATA_SOURCE_REGISTERED = "data_source_registered"
APPEND_NOOP = "append_noop"
INGEST_COMPLETED = "ingest_completed"
INDEX_STANDARDIZED = "index_standardized"
MULTI_SOURCE_ALIGNED = "multi_source_aligned"
# 历史数据侧事件名（写入方已随研究侧桥接层删除，保留登记以便回放可解释）
MULTI_SOURCE_PANEL_LOADED = "multi_source_panel_loaded"
REAL_PANEL_LOADED = "real_panel_loaded"

# 各数据源抓取留痕
BAOSTOCK_DAILY_FETCHED = "baostock_daily_fetched"
BAOSTOCK_FUNDAMENTAL_FETCHED = "baostock_fundamental_fetched"
UNIVERSE_FETCHED = "universe_fetched"
INDUSTRY_FETCHED = "industry_fetched"
DIVIDEND_FETCHED = "dividend_fetched"
EASTMONEY_FLOW_FETCHED = "eastmoney_flow_fetched"
FTSHARE_FETCHED = "ftshare_fetched"
TENCENT_HISTORY_FETCHED = "tencent_history_fetched"
ZHITU_HISTORY_FETCHED = "zhitu_history_fetched"
WUDAO_PARTIAL_FETCH = "wudao_partial_fetch"
WUDAO_QUOTA_EXHAUSTED = "wudao_quota_exhausted"

# 两阶段提交（落盘原子性）
TWO_PHASE_COMMIT_COMPLETED = "two_phase_commit_completed"
TWO_PHASE_COMMIT_FAILED = "two_phase_commit_failed"

# 数据产物边界：生产侧写入 / 研究侧打开（解耦边界可审计）
ARTIFACT_WRITTEN = "artifact_written"
ARTIFACT_OPENED = "artifact_opened"
# 产物回收（探索态保留策略；已发布产物永不进自动回收计划）
ARTIFACT_RETIRED = "artifact_retired"

# 口径视图切换（v2 §3 分歧 3）：切换激活口径是显式事件，非隐式环境状态。
# 切口径 → data_version 变 → experiment_id 变 → 评分切段。
CALIBER_VIEW_ACTIVATED = "caliber_view_activated"

# 全量事件名集合：收集模块内所有大写字符串常量（即事件名本身），去重后排序。
ALL_EVENTS = tuple(sorted({
    globals()[name]
    for name in dir()
    if name.isupper()
    and name != "ALL_EVENTS"
    and isinstance(globals()[name], str)
}))

__all__ = [name for name in dir() if name.isupper()]
