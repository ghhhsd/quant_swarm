# 分段能力在 SQLite 事实源下的归宿（设计定稿）

> 状态：✅ 已实施（2026-12-12，第 3b 步完成）。backup.py / observability.py 已支持
> .db 分支，GLOBAL_EVENT_LOG 已替换为惰性 SQLite 单例。
> 语境：`SqliteEventLog` 已完成接口对齐 + 等价证明 + 单例新增（第 1/2/3a 步）。
> 第 3b 步要把现有 `GLOBAL_EVENT_LOG = EventLog()` 换成 SQLite 后端，卡点是
> `backup.py` / `observability.py` 两个模块依赖「分段落盘」的 `segment_*.jsonl`
> 文件。本文裁定「分段」在 SQLite 下的归宿，作为 3b 的实施依据。
> 关联：`event_log_convergence_plan.md`（方案 B 三阶段）、`greenfield_architecture_layers_v2.md`
> §C（SQLite 事实源）、`storage_protocol.md` §8。

---

## 1. 结论先行

**「分段」在 SQLite 事实源下，归宿是「消失」——它不是「用 SQLite 重新实现分段」，而是「SQLite 让『分段』这个概念不再需要独立存在」。**

具体拆成三条：

| 现有「分段」承担的职责 | SQLite 下的归宿 | 由谁承担 |
|---|---|---|
| 冷热分离（热段快、冷段慢） | 单文件 B-tree，`id` 主键聚簇索引即「有序段」 | 引擎原生，无需自研 |
| 归档 / 按需取回（删本地冷段后仍可重放） | `ATTACH` 归档库 / 全量 `VACUUM INTO` 快照 | 引擎原生 |
| 段内 + 跨段验链（防篡改、防断链） | 单条 `SELECT ... ORDER BY id` + 哈希链验 | `SqliteEventLog.verify_chain` 已实现 |
| 段文件命名 / 段大小 SLO（观测） | 表页数 / 文件大小 / 事件数 | `StorageObserver` 改接 |
| 链头缓存（冷启动加速） | 无需（`get_last_hash()` 一次索引回读） | 已退化 |

**一句话：自研 JSONL 分段的存在理由——「单文件会无限膨胀、验链要全量读、冷段要能删」——在 SQLite 里全部由引擎原生解决。保留「分段」就是保留一个 SQLite 已经免费提供的能力的劣质复制品。**

---

## 2. 为什么「分段」会消失：一个因果链

现有分段落盘（`event_log.py` `_segment_mode` / `SegmentLog`）的设计动机，在
`event_log_convergence_plan.md` §6 里写得很清楚：

> 分段是「冷热分离 + 归档 + 按需取回」的实现手段——单文件 `events.jsonl`
> 会无限膨胀，验链要全量读，冷段要能删掉腾空间。

这三个动机，逐一在 SQLite 下失效：

1. **「单文件会无限膨胀」** → SQLite 单文件可以到 TB 级（SQLite 官方上限 ~281TB），
   且有 `AUTOINCREMENT` 主键聚簇索引保证「按 id 顺序读」是 O(log n) 而非 O(n)。
   真正需要「冷热分离」的规模（百亿级事件），才需要 `ATTACH` 归档库——那是
   P2-2 DuckDB 或分区表的触发条件，不是现在这个量级的事。

2. **「验链要全量读」** → 这是自研 JSONL 的问题（无索引、必须顺序扫）。SQLite
   有 `id` 主键索引，验链 `SELECT ... ORDER BY id` 也是顺序读，但**单条追加
   的写成本是 O(log n)，读链尾是 O(1)**，不再需要「把冷段删掉」来加速验链。

3. **「冷段要能删掉腾空间」** → SQLite 里「删冷段」的等价物是 `VACUUM` /
   `ATTACH` 归档库，且它不破坏哈希链（哈希链在 `prev_hash` 字段里，不依赖
   物理分段）。「删本地冷段后仍能全量重放 + 验链通过」这个终局判据，在 SQLite
   下自动成立——因为**哈希链是逻辑链，不绑定物理文件边界**。

**核心差异**：自研 JSONL 的「分段」是**物理切分**（把哈希链拆到多个文件，链头
单独存，验链要跨文件拼），而 SQLite 的哈希链是**逻辑链**（`prev_hash` 字段 + 
`id` 主键，物理上就是一张表，不存在「跨文件拼接」）。物理切分的全部复杂度
（段命名、段边界、跨段验链、链头缓存、`_detect_format` 判据）在逻辑链下**从
根上不存在**。

---

## 3. 两个消费方的「真实需求」与 SQLite 映射

### 3.1 `backup.py`：要「完整备份 + 验链恢复」

剥掉「段文件」这个实现细节，`BackupManager` 的真实需求是：

> 把事实源完整复制一份到备份目录，恢复时能验链、能重放。

SQLite 下的正确实现（不复制段文件，复制整个数据库）：

- **备份**：`sqlite3 .backup` API 或 `VACUUM INTO '<backup>.db'`（两者都产出
  一个一致性快照的 `.db` 文件，WAL 下也安全）。这替代「复制 N 个段文件 + 链头」。
- **位点**：`get_last_hash()` + `size()` 直接取，替代「从链头读 max_committed_seq/latest_hash」。
- **验链**：`SqliteEventLog(restore_db).verify_chain()`，替代 `EventLog(segment_size=1).verify_chain()`。
- **恢复演练**（链头丢失 / 段截断）：链头在 SQLite 下本就不存在（已退化），
  「链头丢失」场景自然消失；「段截断」改为「篡改 events 表 / 删尾行」的等价
  故障注入（验链应检出断链）。

**`_detect_format` 判据的归宿**：单文件 vs 分段这个二元判据，在 SQLite 下退化为
「`.db` vs `.jsonl`」——但既然目标是「替换现有单例、淘汰 JSONL 事件流」，
`_detect_format` 里「segment / single」两个分支都应被 `.db` 分支替代，`segment`
分支**不再需要**（旧 SegmentLog 分段文件是历史骨架，无生产数据，见
`event_log_convergence_plan.md` §6.4 阶段 3「当前无持久化生产数据」）。

### 3.2 `observability.py`：要「存储层 SLO 指标」

`StorageObserver.collect` 里跟分段相关的指标是：

- `n_segments`（段数）→ SQLite 映射为 `1`（单文件），或映射为「页数
  `PRAGMA page_count`」更有意义（真实反映存储规模）。
- `avg_segment_size_bytes`（平均段大小）→ 映射为「数据库文件大小 / 页数 × 页大小」。
- `verify_chain_latency_ms` → 直接 `SqliteEventLog.verify_chain()` 计时。

其余指标（commit 延迟、staging 残留、孤儿文件）与分段无关，保留。

---

## 4. 设计红线（沿用 v2 §2.1 单写者 → 多写者裁定）

一个必须写死的边界，防止「分段消失」被误读成「放弃冷热分离导致事实源膨胀」：

- **当前量级（万~十万级事件）不需要物理分段**。SQLite 单表这个量级下读写都是
  毫秒级，物理分段是「为未来假设加复杂度」，违背 `storage_protocol.md` §8.3
  决策 3「避免为用而用」。
- **当真正出现「内存外查询 / 百亿级事件 / 即席跨流 join」时**，触发 P2-2
  DuckDB L2 落地（`storage_protocol.md` §8.3 决策 3 的既有触发条件），那时
  「冷热分离」由 DuckDB 的分区 Parquet 承担，**仍然不是回到自研 JSONL 分段**。

即：「分段」不是「暂时不做」，而是「这个概念在 SQLite 事实源下被引擎能力
取代了，未来即便要冷热分离，归宿是 DuckDB 分区，不是自研文件切分」。

---

## 5. 落地清单（第 3b 步实施范围）

按此设计，第 3b 步「替换现有单例」的完整实施边界：

1. **改 `backup.py`**：
   - `_detect_format` 新增 `.db` 识别（`source_dir.glob("*.db")` → `"sqlite"`）。
   - `backup()` / `restore()` / `drill_restore()` 增加 `.db` 分支：用
     `sqlite3` 连接复制 / `VACUUM INTO`，位点用 `get_last_hash` + `size`，
     验链用 `SqliteEventLog.verify_chain`。
   - 移除对 `ChainHead` / `SegmentLog` 的 import 依赖（若 `segment` 分支仍
     保留用于读历史骨架，则降级为「只读兼容」，不再作为主路径）。
2. **改 `observability.py`**：`collect()` 增加 `.db` 分支，`n_segments` 映射
   为 `page_count`，`avg_segment_size_bytes` 映射为文件大小，验链用 `SqliteEventLog`。
3. **替换单例**：`GLOBAL_EVENT_LOG = EventLog()` → 惰性 SQLite 单例（避免
   import 即建库的副作用，见 `sqlite_event_log.py` 单例注释）。
4. **TDD**：先写可失败断言（`.db` 备份/恢复/验链、观测指标映射），红→绿，
   全量零回归，同步基线 + commit。
5. **不删 `SegmentLog`**：沿用 `event_log_convergence_plan.md` §6.4 阶段 3 的
   既有裁定——保留为历史骨架，仅 `test_segment_log.py` 自测，不再是生产读写路径。

---

## 6. 验收判据

- [ ] `backup.py` 能对 `events.db` 做完整备份 + 验链恢复（等价原「分段备份恢复」）。
- [ ] `observability.py` 能对 `events.db` 采集 SLO 指标（等价原「段数/段大小」）。
- [ ] 负向对照：篡改 `.db` 内任意事件 / 删尾行，`verify_chain` 检出（等价原「段截断检测」）。
- [ ] `GLOBAL_EVENT_LOG` 替换后，全量 pytest 零回归，基线只增不减。
- [ ] 全量测试中，不再有生产路径依赖 `segment_*.jsonl`（`SegmentLog` 仅测试自测）。
