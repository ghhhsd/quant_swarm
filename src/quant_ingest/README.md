# quant-ingest

数据接入侧（生产侧）独立包：把「数据从哪来、怎么对齐、怎么落盘」全部收在生产侧，
研究侧只消费 `quant_panel` 的只读 `Panel` / `PanelReader` 抽象。

设计稿：`docs/data_research_decoupling_design.md`（阶段 2 = §10）。

## 依赖方向

```
quant_ingest → quant_panel        （中立契约包）
quant_swarm  → quant_panel        （研究侧）
quant_ingest ✗ quant_swarm        （零依赖，架构断言 B1/B2 固化）
```

同时接触两侧的只有组合根（`scripts/` 与测试 fixture），它负责构造事件日志实现
并显式注入。

## 内容

| 模块 | 职责 |
|---|---|
| `layout.py` / `ingest.py` | 落盘布局（raw / parquet / events 三层）与离线导入管线 |
| `parquet_source.py` / `atomic_replace.py` | L1 分区写入（两阶段提交，原子替换） |
| `manifest.py` | 数据版本清单与内容级哈希（含流式分块实现） |
| `fused_panel.py` | fused 窗口只读薄适配：窗口内 `_SUCCESS` checksum 指纹、重放校验、ST/股票池过滤 |
| `source.py` / `registry.py` / `version.py` / `dtype_contract.py` | 数据源契约、注册表、版本、dtype 强制 |
| `aligner.py` / `index_manager.py` | 多源 left join 与 (date, asset) 网格补全 |
| `universe_source.py` / `st_intervals.py` / `cninfo_source.py` | 股票池 / 行业 / 股息、ST 区间与状态机 |
| `*_source.py`（tencent / wudao / baostock / ftshare / zhitu / eastmoney） | 外部数据源抓取 |
| `synthetic.py` | 合成数据 producer（生产侧的一种数据来源） |
| `panel_builder.py` | long→wide pivot（产物层已随 A′ 删除，面板由 `fused_panel.py` 直读） |
| `adjust.py` | 自研等比复权 |
| `events.py` | 数据侧事件名真相源（`ALL_EVENTS`） |
| `event_sink.py` | `EventSink` 协议：组合根注入事件日志的唯一接口 |

## 纪律

- fused 分区 append-only、不可改写；重放身份是声明窗口内 `_SUCCESS` checksum 的单值指纹；
- 历史不变则重算复现，历史变了抛 `DataChangedError`，不做产物快照、不发数据变更事件；
- 事件日志必须显式注入：无默认实现、无全局单例、无 `NullSink`，缺注入即 `TypeError`；
- 事件名先在 `events.py` 登记，再用常量 `append(...)`（守护测试静态扫描字面量）。

## 独立发包

```bash
pip wheel ./src/quant_ingest
```
