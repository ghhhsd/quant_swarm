# 存储层协议（v5.2）

> **最新章节**：`§8 设计增量：持久化收敛 + Parquet(L1) + DuckDB(L2)（v5.3 待实现）`——盘点现状后确认：三层骨架与原子提交纪律正确无需重做，但存在 (a) 两套事件流实现并存且哈希算法不一致、(b) DuckDB 只在设计里写了从未实现、(c) 两个 P0 会在真实数据量下咬人（`compute_version_hash` 的 `write_json` OOM、`RetentionManager` 按 mtime 真删除）。见文末 §8。

## 1. 三层职责

| 层 | 内容 | 可变性 | 唯一写入者 | 重建来源 | 失败语义 |
|---|---|---|---|---|---|
| **L0 事实层** | `events_dir/segment_*.jsonl` + `_chain_head.json` | 只追加，不可改 | 提交器（单写者） | **不可重建** | 断链=事故，停止主链 |
| **L1 物化层** | `data/date=*/data.parquet` + `_SUCCESS` | 分区级不可变 | 各模块经提交器 | 可从 L0 重放 | 缺失=可重算 |
| **L2 派生层** | DuckDB 索引、投影视图 | 随时可删可重建 | 投影任务 | 从 L0/L1 重建 | 损坏=重建，零风险 |

## 2. 写入协议：原子文件替换（不叫 2PC）

**重要声明（v5.2）**：

`AtomicFileCommitter`（位于 `core/storage/atomic_replace.py`）实现的是
**POSIX `rename(2)` 的原子文件替换**，不是两阶段提交（2PC）。

- 2PC 是跨多个独立资源管理器的分布式提交协议，需要协调者 + 参与者 + 准备/提交两阶段。
- 本机制是单写者 + staging 目录 + 原子 rename，不需要协调者，不需要两阶段。
- **不要在实现中引入"两个资源管理器找协调者"的 2PC 结构**——那是另一种机制。

**流程**：

1. 写 `staging/<run_id>/<partition>.parquet`（未提交，读路径忽略 staging）
2. 全部写完并回读校验（行数、schema、校验和）
3. 写 `_SUCCESS` 提交标记（含文件清单 + 校验和 + manifest 哈希）
4. 原子 `os.rename` 到正式分区目录

**判定分区存在的唯一标准**：`_SUCCESS` 提交标记，不是文件存在。

**崩溃恢复**：重启后只需清 staging，不动已提交数据。

## 3. 可观测性：OTel 只引用不持有

**重要声明（v5.2）**：

- `OpenTelemetry` span 是 **sampled、ephemeral、observability-tier** 的。
- **科研语义的权威记录住 `event_log`（append-only）**，tracer 只携带指向该事件的关联 ID（`event_log_ref`），绝不作为权威存储。
- 任何"这因子凭什么被 FDR 拒"的审计问题，答案必须在 `event_log`，不在 trace 里。
- span 上的科研语义标签（`gate_decision` / `rejection_reason` / `narrative_hash`）只是**关联锚点**，用于从 trace 跳到 event_log，不是权威记录。
- **只读观测页（Q129）**：`scripts/observability_page.py` 从 SQLite/JSONL 事件流投影 OTel 语义的
  Trace（`run_id`）/ Span（`run` / `agent_hop:<hid>` / `llm:<role>` / `stage:*`）/ Metrics / Logs，
  输出自包含 `index.html` 与 `otel_export.json`。每个 span 必带 `event_log_refs` 指向真实事件
  （seq + event_type + content_hash 前缀），耗时、计数、属性全部取自真实事件字段；无 run scope
  的事件仅在 `trace_id`/`hid` 唯一命中某 run 时标注 `attribution=trace_id_link` 后关联，绝不
  按时间猜测归属。脚本对事实源严格只读，并在页面显式标注「OTel 只引用不持有」。
- **本地 HTTP 服务 / 跑期实时刷新（Q130）**：同一脚本加 `--serve` 即进入只读服务模式，仅绑定
  loopback（默认 `127.0.0.1:8765`，拒绝非 loopback）。`/` 返回带 `EventSource` 的实时页，
  `/api/model` 返回当前投影，`/api/health` 健康检查，`/stream` 以 SSE 推送新事件后的完整投影；
  页面保留当前 Trace 选择、日志过滤与展开行，支持暂停/继续。服务按 `(COUNT(*), MAX(id), -wal 元信息)`
  指纹检测新提交，**仅指纹变化时**才从权威事件流重建投影，span/metrics 始终是派生的可丢弃视图。
  SQLite 全程 `mode=ro` + `PRAGMA query_only=ON`，服务期持有唯一只读连接（锁串行化）：
  既能实时读到 WAL 中新提交，也避免反复开关连接触发 SQLite「最后一个连接关闭」的 WAL
  checkpoint 改写事实源主库字节；不实例化 `SqliteEventLog`、不执行任何写 SQL。
- **失败分类与预算剪枝解耦（Q132）**：`classify_codegen_failure` 按 `defensive_parser.py` 真实异常文本把「未找到 JSON 块 / JSON 解析失败 / SchemaViolation」归入 `schema_validation`（不再误标 `provider_transport`）；观测页仅把 `codegen_failed` 且 `failure_category="budget_exceeded"` 的 hop span 标 `OK` + `outcome="budget_pruned"`，真失败仍 `ERROR`，混合 hop 标 `error_and_budget_pruned`。`qs.codegen.failures` 指标按 `by_category` 展示细分；原始事件与 `event_log_refs` 完整保留，span 语义始终可回退到权威事件流。

## 4. 事件流分段 + 链头

- 按 run 或时间窗切段文件：`segment_{start_seq:08d}_{end_seq:08d}.jsonl`
- 链头 `_chain_head.json`：`max_committed_seq` / `latest_segment` / `latest_event_hash`
- 验链默认只验"链头连续性 + 各段内部自洽"，全量深验降为定期任务
- 跨段事件顺序由 `max_committed_seq` 保证

## 5. 保留策略

| 层 | 策略 | 保留期 |
|---|---|---|
| L0 事实层 | 归档 | 365 天后冷段压缩归档 |
| L1 物化层 | 删除 | 180 天后删除（可重算） |
| L2 派生层 | 删除 | 7 天后删除（可重建） |

**删除权限与写入权限分离**：本地 `chmod 444`，云上对象存储保留策略。

## 6. Holdout 物理隔离

- holdout 数据放独立目录/独立存储桶，权限上对主链进程不可读
- 每次读取都写 `holdout_access` 事件（谁、何时、读了哪个分区）
- 防合谋与防泄漏在存储层的落点

## 7. 备份与恢复

- RPO（最多丢 5 分钟事件）/ RTO（30 分钟内恢复）
- 段文件提交即触发增量备份
- 恢复演练覆盖"备份本身损坏"和"链头丢失"两种情况

---

## 8. 设计增量：持久化收敛 + Parquet(L1) + DuckDB(L2)（v5.3 待实现）

> 本节是"现状盘点 → 待办增量"，不改变上文 §1–§7 已生效的协议。目标是把
> "设计里写了、代码里还没兑现"的 L2 派生层补上，并把两套事实源实现收敛为一套。

### 8.1 现状盘点（代码级证据）

| # | 现象 | 证据 | 性质 |
|---|---|---|---|
| A | 两套事件流实现并存，未收敛 | 主链路用 `EventLog`（单文件 `events.jsonl`，哈希覆盖 `{event_type,payload,timestamp,prev_hash}`）；`SegmentLog`（分段 + 链头）只在 `backup.py`/`observability.py` 引用。**哈希算法已于 v5.3 P1-3 统一**（`segment_log.py:121-134` 复用 `ChainVerifier.compute_hash`），但落盘格式、查询、验链、分段、检查点仍是两套——哈希一致不等于实现收敛 | 架构裂缝 |
| B | DuckDB 写了设计、零实现 | `tier_contract.py:54` 与本文档 L2 行写 "DuckDB 索引"，但代码 `import duckdb` 零次、`pyproject.toml` 无依赖 | 承诺欠账 |
| C | L1→L0 脱钩 | `ParquetDataSource` 走提交器写 Parquet，但提交事件不引用原始数据版本/契约/运行时指纹，L0 无法重建 L1 | 与 §1 的"可从 L0 重放"不符 |
| D | 版本哈希内存炸弹 | `manifest.py:160-164`、`manifest_v2.py:165-168` 用 `df.write_json()` 全量序列化后哈希，真实数据量下 OOM | P0 bug |
| E | 保留策略按 mtime 真删除 | `retention.py:85-95` 用 `item.stat().st_mtime` 判过期并 `shutil.rmtree`/`unlink`，绕过提交器、不留事件、不区分"历史数据"与"过期数据" | P0 bug |
| F | 批量提交非原子 | `atomic_replace.py:238-247` 逐分区 `os.rename`，中途失败留下部分提交、`_SUCCESS` 与分区不同步 | P1 bug |

#### 8.1.1 现象 A 定责记录（为什么会两套并存，2026-12-12）

> 本条是收敛前的成因记录，非结论。动机是防止后续维护者看到「哈希已统一」后误判为「已收敛」，也避免收敛时无据可依。

两套事件流并存不是一次设计分叉，而是**两条线在时间上先后、职责上重叠、从未交汇**的结果，三个成因（均由 git 历史佐证）：

1. **时间错位 + 职责重叠。** `EventLog`（`core/event_log/event_log.py`）自 `5b2b71a first commit` 起就在主链路，`GLOBAL_EVENT_LOG` 被 orchestrator/ablation/candidate_tier/main_tier 等数十个生产模块引用。`SegmentLog`（`core/storage/segment_log.py`）首次出现于 `890127e v5.0`，为「分段 + 链头 + 深验」的长期存储需求而生。二者解决同一问题（事件溯源），但一个从「进程内要快」出发，一个从「长期要可切段可归档」出发，从未汇合。

2. **收敛被排到了优先级之后，且从未进待办。** §8.1 把「两套并存」列为现象 A，§8.3 给了方案甲/乙，但 §8.4 待办表只排了 P0/P1（OOM、误删、原子提交、L1→L0 绑定、哈希统一），**收敛本身没有对应的待办项**，成了「大家都认可该做、却不在任何一批里」的悬空项。

3. **哈希统一只做了一半，制造了虚假安全感。** `f63d8fc fix(v5.3)` 让 `SegmentLog` 复用 `ChainVerifier.compute_hash`（P1-3），两套写出的 `content_hash` 因此一致、可互相验。但这只统一了哈希这一个点——落盘格式、查询、验链、分段、检查点仍是两套。裂缝从「显眼的算法不一致」变成了「隐蔽的实现分叉」。

**为什么长期未暴露**：当前只有 `EventLog` 真正在生产写数据；`SegmentLog` 仅被 `backup.py`/`observability.py` 引用（且作为「读取/备份」工具使用），生产链路从未往 `segment_*.jsonl` append。两条线从未在同一份数据上真正碰撞，故日常测试全绿。这也直接解释了 `backup.py` 的备份器按分段格式读取，而生产实际是单文件——备份器面对的是「空目录」。

### 8.2 目标态（增量完成后）

1. **一套事实源**：主链路事件流唯一，`EventLog` 与 `SegmentLog` 收敛（见 8.3 决策），哈希算法统一。
2. **L2 派生层落地**：Parquet(L1) 之上挂 DuckDB(L2) 做索引/投影/即席查询，**只引用、不持有权威语义**。
3. **L1 可重放**：Parquet 提交事件携带"原始数据版本哈希 + 契约哈希 + 运行时指纹"引用，兑现"可从 L0 重放"。

### 8.3 关键决策

**决策 1：事件流收敛方向。** 二选一，不得长期两套并存：
- 方案甲（推荐）：`EventLog` 保留为对外唯一接口，内部吸收 `SegmentLog` 的分段 + 链头能力；`SegmentLog` 降级为内部实现或被删除。
- 方案乙：`SegmentLog` 补上检查点（复用 `checkpoint.py`）+ 文件锁（复用 `concurrency.FileLock`）后完全替代 `EventLog`。
- 无论哪条，**必须先统一 `content_hash` 计算**：让两套都走 `ChainVerifier.compute_hash`，消除"互相验不了"。

> **收敛方向裁定（2026-12-12，`event_log_convergence_plan.md`）**：采用方案甲，且进一步明确
> **seq 作为派生量、不落盘**（方案 B 于该文档 §4）。依据：`test_segment_log.py:91-113` 已验证
> seq 不参与 content_hash，即 seq 是「位置」而非「事实」；让它保持派生量，与「检查点/快照是
> 可丢弃加速结构」纪律自洽，且不动 `Event.to_json()` 格式、主链路 100+ 调用方零回归。完整差异
> 清单、调用方分布、实施边界见 `docs/event_log_convergence_plan.md`。

**决策 2：DuckDB 的定位与边界（不可越界）。**
- 只做 L2 派生层：索引、投影视图、报表、即席 SQL 交叉查询。
- 遵循 §3 "只引用、不持有"纪律：DuckDB 里**不得**出现任何"结论/权威语义"，权威答案永远在事件流；DuckDB 文件 `rm` 后可从 L0/L1 全量重建，零风险。
- 作为**可选依赖**进 `[project.optional-dependencies]`（如 `l2 = ["duckdb>=0.9"]`），不塞进运行时必须依赖，避免最小内核膨胀与测试基线回归。

**决策 3：DuckDB 引入的触发条件（避免为用而用）。**
- 若仅需"读分区 Parquet 算因子"，Polars 的 `scan_parquet` 已足够，**不引入 DuckDB**。
- 当出现以下任一需求时再引入：跨事件流与面板的即席 SQL join、持久化索引（建一次查多次）、内存外查询（数据 > 内存）、交互式探索 REPL。

**决策 4：P2-1 事件索引用内存倒排索引，不用 DuckDB（2026-12-12 定案）。**
- P2-1 的验收诉求是"按类型查询不随总量线性变慢"，而 `EventLog.query` 的 100+ 调用方几乎全是 `query(event_type)` 单参数按类型查询（`orchestrator.py`、`l7_agent_evolution/*`、`post_hoc.py` 等）。这是「单键等值过滤」问题，一个内存 `event_type -> List[Event]` 倒排索引即可把查询从 O(总事件数) 降到 O(该类型事件数)，无需进程内再挂一个 DuckDB 引擎。
- 索引是 L2 派生层：不落盘、不进 content_hash、损坏即重建，唯一写入点是 append（与事件流同源），不存在"索引落后于事实源"的中间态。`drop_type_index()` 后查询退化为线性扫描、结果逐条一致，验证索引是纯加速结构。
- 留待 DuckDB（P2-2）的真正触发条件仍按决策 3：只有出现「跨事件流与面板的即席 SQL join」「持久化索引（建一次、查多次、跨进程共享）」「内存外查询（数据 > 内存）」时才引入——当前项目事件流仍在进程内存内（`EventLog` 全量 `self.events`），单一键等值过滤用倒排索引即可，不满足决策 3 任一条件。

### 8.4 待办（按优先级）

> **实现状态（2026-11-28）**：P0-1、P0-2、P1-1、P1-2、P1-3 已完成并提交；
> P2-0（事件流收敛）、P2-1（事件流索引）已完成（2026-12-12）；
> P2-2（DuckDB L2 落地）仍待后续批次。已完成项在下方标注 ✅。

| 优先级 | 待办 | 验收断言（可失败） | 状态 |
|---|---|---|---|
| P0-1 | `compute_version_hash` 改为分块/流式哈希，去掉 `df.write_json()` | 大 DataFrame 哈希时峰值内存显著低于全量 JSON 序列化；哈希值对相同内容稳定 | ✅ 已实现（Q46 后 `compute_version_hash_v2` 与 `manifest_v2.py` 已删，v1 内联 `_stream_df_hash`） |
| P0-2 | `RetentionManager.enforce` 改为：默认 `dry_run=True` + 删除走 `data_retired` 事件留痕 | `dry_run` 下不产生实际删除；真实删除写事件可审计 | ✅ 已实现 |
| P1-1 | `AtomicFileCommitter._commit` 在 rename 前**预检全部目标分区不存在**（一次性校验） | 构造"目标已存在"场景，断言 commit 前即失败、正式目录零污染 | ✅ 已实现 |
| P1-2 | 补 L1→L0 绑定：Parquet 提交事件携带 `data_version_hash`/`contract_hash`/`runtime_fingerprint` | 从事件流可重建某批 Parquet 的版本指纹 | 历史已实现；**Q46（2026-12-13）收敛**：`data_version_hash`/`runtime_fingerprint` 无生产消费者已移除，保留 `contract_hash`/`manifest_hash`/`n_partitions` |
| P1-3 | 统一事件流哈希算法（`SegmentLog` 复用 `ChainVerifier.compute_hash`） | `SegmentLog` 写的事件能被 `ChainVerifier` 验出正确性 | ✅ 已实现 |
| P2-0 | 收敛两套事件流（决策 1 方案甲 + seq 派生量裁定，见 `event_log_convergence_plan.md`） | 备份/观测/归档统一走 EventLog 单一读路径；删本地冷段后仍可全量重放 + 验链 + 检查点可证伪 | ✅ 已实现 |
| P2-1 | 事件流加索引，替换 `EventLog.query` / `SegmentLog.query` 全量线性扫描 | 事件量 10 万级时按类型查询不随总量线性变慢 | ✅ 已实现（内存倒排索引，见 `event_log.py` `_type_index`） |
| P2-2 | 引入 DuckDB(L2)（满足决策 3 触发条件时） | 从 L0/L1 重建 DuckDB 投影后与事件流一致 | ⏳ 待实现 |

### 8.6 行为变更记录（v5.3）

- **`RetentionManager` 默认 `dry_run` 由 `False` 反转为 `True`**：调用方须显式 `dry_run=False` 才会真正删除。这是**破坏性行为变更**，影响任何依赖"默认即删除"语义的调用方（当前仅测试）。生产代码如要真删，必须显式传 `dry_run=False`。
- **`SegmentLog` 的 `content_hash` 计算方式变更**：由"含 `seq` 的整条 event dict 哈希"改为"复用 `ChainVerifier.compute_hash`（只覆盖 event_type/payload/timestamp/prev_hash）"。这意味着**旧段文件的哈希链在 `verify_chain` 下会全部报不匹配**——升级后需重建事件流或接受旧数据仅可读不可验。当前项目无持久化生产数据，无迁移负担；若后续有历史数据，需一次性重哈希迁移。
- **`compute_version_hash` 的哈希值变化**：由"全量 JSON 哈希"改为"流式分块哈希"，**哈希值本身会与旧实现不同**（但确定性与 schema/内容敏感性不变）。历史已落盘的版本哈希将无法与新算出的哈希对上，属预期（这是修 OOM 的代价）。

### 8.5 实施纪律（延续项目既有约定）

- 每批完成：可失败断言测试（含负向对照）→ 全量 pytest 零回归 → 同步本协议与设计主文档。
- P0 优先于 P1/P2；DuckDB 放在 P0/P1 收敛**之后**，不在地基裂缝上铺新墙纸。
- 任何模块不得直接 `write_parquet` / 追加事件 / 删除数据，一律走提交器并留事件（§2、§5 既有红线）。