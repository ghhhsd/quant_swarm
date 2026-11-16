# 存储层协议（v5.2）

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