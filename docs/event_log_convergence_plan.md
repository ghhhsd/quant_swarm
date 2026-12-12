# 事件流收敛方案（EventLog × SegmentLog）

> 状态：方案稿（未实施）。呼应 `storage_protocol.md` §8.1 现象 A 与 §8.1.1 定责记录。
> 目标：把「两套事件流实现并存」收敛为「一套事实源」，兑现 §8.2 目标态第 1 条。

## 1. 现状差异清单（代码级）

| 维度 | EventLog（主链路） | SegmentLog（长期存储） | 是否已统一 |
|---|---|---|---|
| 落盘格式 | 单文件 `events.jsonl` | 分段 `segment_{start}_{end}.jsonl` + `_chain_head.json` | 否 |
| 哈希算法 | `ChainVerifier.compute_hash` | 复用 `ChainVerifier.compute_hash`（`segment_log.py:125-134`） | ✅ v5.3 P1-3 已统一 |
| 哈希覆盖字段 | `{event_type,payload,timestamp,prev_hash}` | 同左（不含 seq） | ✅ 已统一 |
| seq 持久化 | **不落盘**（seq = 内存列表下标） | **显式落盘**（`segment_log.py:114-119`） | 否 |
| append 返回值 | `Event` 对象 | `dict`（含 seq） | 否 |
| 验链 | `ChainVerifier.verify`（内存） | 浅验 + 深验（段内 + 跨段） | 语义等价、实现两套 |
| 链头 | 无（用 `_last_hash` 内存态） | `_chain_head.json` 持久化 | 否 |
| 检查点 | 有（`checkpoint.py` 集成） | 无 | 否 |

## 2. 调用方分布（决定收敛方向）

- **EventLog**：历史上被 orchestrator / ablation / candidate_tier / main_tier / core 等 100+ 生产模块引用；`GLOBAL_EVENT_LOG` 曾是主链路唯一入口。**该形态已废止**——2026-12-12 事件日志白纸化后，生产唯一后端是 `SqliteEventLog`，组件直接依赖该实体类并由组合根显式注入（迁移期协议层已删），无全局单例。
- **SegmentLog**：仅被 `backup.py`、`observability.py` 及测试引用，且都当「读取/备份」工具用；**没有任何生产链路往 `segment_*.jsonl` append**。

结论：EventLog 是唯一在生产写数据的实现，SegmentLog 是「能力存在但未接入」的长期存储骨架。

## 3. 关键设计分叉：seq 是否落盘

两套实现最核心的语义差异，是「seq 是否作为持久化字段」。

- `EventLog` 认为 seq 是**派生量**（内存列表下标，append 顺序天然编码），落盘不写 seq。
- `SegmentLog` 认为 seq 是**显式字段**（跨段排序、链头 `max_committed_seq` 依赖它）。

而 `test_segment_log.py:91-113` 已经明确验证：**seq 不参与 content_hash**，即 seq 不是「事实」，只是「位置」。这为「seq 作为派生量」的收敛方向提供了纪律级依据。

## 4. 两个收敛方向

### 方案 A：EventLog 补落盘 seq（彻底统一）
让 EventLog 吸收分段 + 链头，落盘事件带上 seq 字段。

- 优点：一劳永逸，真正单一格式；兑现「可归档 / 可索引 / 按需重放」。
- 代价：**改落盘格式 = 破坏性变更**。`Event.to_json()` 序列化字段集变化，影响所有依赖 `events.jsonl` 格式的读路径（含 `verify_from_file`、`_authoritative_tail_hash`、backup 的 `_read_single_tail`），需全量回归 + 迁移说明。

### 方案 B：seq 作为派生量（零破坏，推荐）
EventLog 保持单文件 + 内存索引 + 不落盘 seq，只吸收「分段落盘」和「链头缓存」两件事，链头定位为可丢弃的加速结构（与项目「检查点/快照是可丢弃加速结构」纪律一致，见 README 事实源纪律）。

- 优点：`Event` 序列化格式不变，100+ 调用方零影响；分段只是文件切分，不改事件语义。
- 代价：需在文档与代码注释中明确「seq 不是事实源字段，落盘格式不得依赖 seq」，防止未来有人把 seq 当事实用。

## 5. 推荐与实施边界

**推荐方案 B**，理由有二：
1. 纪律自洽：seq 已证不参与哈希（`test_segment_log.py:91-113`），把它当派生量而非持久化字段，与「检查点是可丢弃加速结构」的既有裁定完全一致。
2. 风险最小：不动 `Event.to_json()`，主链路 100+ 调用方零回归风险，收敛可分批推进（先切分、后索引、再归档）。

**实施边界（本方案不覆盖）**：
- 不引入 DuckDB（P2-2，需满足 `storage_protocol.md` §8.3 决策 3 触发条件）；
- 事件流索引（P2-1）依赖分段收敛完成后再做——✅ 已随阶段 3 收口后单独立项落地（2026-12-12，内存倒排索引 `event_log.py` `_type_index`，见 `storage_protocol.md` §8.3 决策 4）；
- 不迁移 `SegmentLog` 现有落盘格式（当前无持久化生产数据，无迁移负担）。

## 6. 方案 B 完整设计

### 6.1 设计原则（三条，均引自项目既有裁定）

1. **事实源唯一（README:331 纪律 1）**：append-only 事件流是唯一事实源；补偿以追加事件表达，不删历史。分段、链头、索引、归档位点全部是可丢弃的加速结构，任何一项损坏都退化为「从头重放」，而非带着错误状态继续跑。
2. **位置不是事实（README:335 纪律 5 + `test_segment_log.py:91-113`）**：seq 是「事件在链中的位置」，100% 可由「从头重放」重新数出；它不参与 content_hash，因此不得成为持久化事实字段。凡是位置/计数/位点类量，一律放派生层、系统派生，生产者不得自报。
3. **零破坏收敛**：`Event` 序列化格式（`event_type/payload/timestamp/prev_hash/content_hash`）不变，主链路 100+ 调用方与全部既有测试的语义零回归；收敛是「吸收能力」，不是「替换接口」。

### 6.2 目标架构

```
单一事实源：EventLog（对外唯一接口，接口签名不变）
  ├─ 写路径：append() 追加到「当前热段」segment_XXXX.jsonl
  │          （不落盘 seq；段内行序即派生 seq，跨段由段序号推导）
  ├─ 链头：_chain_head.json（可丢弃缓存，记录 latest_segment / latest_event_hash / n_segments）
  │         —— 仅加速冷启动与验链位点定位，损坏即重扫段文件重建
  ├─ 读路径：query / verify_chain 走统一段扫描，冷段可归档后按需取回
  └─ 检查点：checkpoint.py 原样保留（last_seq = 派生位点，绑定链尾哈希）
```

关键不变式：**删除本地任何冷段 + 删除链头后，仅凭剩余段文件仍能全量重放、验链通过、重建链头。** 这是「可丢弃加速结构」的落地判据。

### 6.3 模块划分与职责

| 模块 | 现状 | 收敛后 |
|---|---|---|
| `core/event_log/event.py` | `Event` 无 seq，`to_json` 五字段 | **不变** |
| `core/event_log/event_log.py` | 单文件 `events.jsonl`，内存全量，`_last_hash` 内存态 | 吸收「分段切分 + 链头缓存」，对外接口不变；`_load` 改为按段扫描 |
| `core/event_log/chain_verifier.py` | `verify(events)` / `verify_from_file(path)` | 新增 `verify_segments(dir)`，段内 + 跨段深验复用现有 `compute_hash` |
| `core/storage/segment_log.py` | 独立实现，落盘 seq | **降级为兼容壳**：`append` 委托 EventLog，`seq` 由行序派生（只读兼容 backup/observability 的读用法），或直接删除 |
| `core/storage/backup.py` | 双格式 `_detect_format` 分支 | 保留双格式分支，但分段验链改接 EventLog 统一读路径 |
| `core/storage/observability.py` | 用 `SegmentLog` 验链 | 改接 EventLog 统一验链 |
| `core/event_log/checkpoint.py` | `last_seq` 绑定链尾哈希 | **不变**（seq 本就是派生位点） |

### 6.4 逐步迁移（分三阶段，每阶段独立可回滚、零回归）

**阶段 1：链头缓存落地（不改写路径）**
- `EventLog` 内部新增 `_chain_head.json` 写入（`latest_segment` 概念暂指向 `events.jsonl` 本身，`latest_event_hash` = 权威链尾，`n_segments` = 1）。
- 链头仅在 append 后异步/惰性更新，**读取不依赖它**；损坏即重建。
- 验收：删链头后 `verify_chain_from_file()` 仍通过。

**阶段 2：分段落盘（干净切段，无迁移）**
- `append` 从「写 `events.jsonl`」改为「写当前热段 `segment_00000000_XXXXXXXX.jsonl`」；段满（按 `segment_size` 事件数或字节阈值）即封段开新段。
- **不落盘 seq**：段内行序即派生 seq；跨段由段文件名序号推导（沿用 `segment_{start:08d}_{end:08d}` 命名，但 start/end 为派生值，非落盘字段）。
- **不做「读路径双兼容」，也不做「存量迁移」**：`events.jsonl` 单文件形态只在阶段 1 的开发期临时存在，从设计上不进入任何持久化部署——当前无持久化生产数据（`storage_protocol.md:145`），而目标态事件流从第一条起就是分段格式，因此不存在「旧单文件与分段并存」的中间态。`_load`/`query`/`verify_chain` 直接读分段。
- 验收：新写入走分段；`verify_chain` 跨段深验通过。

**阶段 3：清退 SegmentLog 独立实现 + 归档就绪**（✅ 已落地，2026-12-12）
- `backup.py`/`observability.py` 改接 EventLog 统一读路径（分段验链不再依赖 `SegmentLog`，改用 `EventLog(segment_size=1).verify_chain()`）。
- **选择「保留 `SegmentLog` 文件、不删除」**，理由：`EventLog` 的分段读路径（`Event.from_json` 只取 `event_type/payload/timestamp/prev_hash/content_hash`，天然忽略 seq）能同时读「SegmentLog 写的带 seq 分段」和「EventLog 写的不带 seq 分段」，向后兼容无需迁移；删 `SegmentLog` 需连带删 `test_segment_log.py` 9 项测试，收益仅是「少一个文件」，不划算。故 `SegmentLog` 保留为历史骨架，但**不再是任何生产读写路径的依赖**（仅 `test_segment_log.py` 自测）。
- 阶段 3 实测暴露并修复一个真 bug：`SegmentLog._verify_deep` 依赖落盘 `seq` 排序（`KeyError: 'seq'`），无法读 EventLog 写的无 seq 分段——这正证明「统一读路径」是必须的，而非可选重构。
- 归档能力就位：冷段可移动到归档目录，链头记录归档位点，`facts_archived` 事件留痕（复用已实现的 `retention._archive`）。
- 验收（终局断言）：删本地冷段 + 删链头后，剩余段仍能全量重放 + 验链通过（`test_final_replay_after_delete_cold_and_head`）。

### 6.5 验收断言（可失败，含负向对照）

| # | 断言 | 类型 |
|---|---|---|
| 1 | `Event.to_json()` 字段集与收敛前完全一致（无 seq 泄漏） | 负向对照：若序列化出现 seq 字段即 fail |
| 2 | 删链头后 `verify_chain` 仍通过（链头可丢弃） | 正向 |
| 3 | 删任意冷段后，从归档全量重放 + 验链通过 | 正向（终局） |
| 4 | 篡改段内任意事件，`verify_chain` 检出 | 负向对照（延续 `test_segment_log.py:43-58`） |
| 5 | 检查点位点对账失败时确定性拒绝（不被「seq 派生」绕过） | 负向对照 |
| 6 | 全量 pytest 零回归，基线数只增不减（新增测试项数可精确对齐） | 回归门 |

> **事实边界（2026-12-12 澄清）**：`events.jsonl` 单文件形态只在阶段 1 的开发期临时存在，永不进入持久化部署。依据：当前无持久化生产数据（`storage_protocol.md:145`），且目标态事件流从第一条起就是分段格式。因此阶段 2 **不做存量迁移、不做读路径双兼容**——「旧单文件与分段并存」这个中间态在设计上不会出现，为其加复杂度属于「为未来假设加复杂度」，违背项目「避免为用而用」（`storage_protocol.md` §8.3 决策 3）的既有纪律。

### 6.6 风险与回滚

- **主要风险**：阶段 2 切写路径时，若 `_load`/`verify_chain` 的段扫描与跨段深验有遗漏边界（空段、段文件命名解析、尾段不完整），会误判链断裂或漏读。缓解：切段逻辑与段扫描各自配负向对照（空段、跨段边界、尾段截断），每阶段单独跑全量 pytest。
- **已知缺口（当前未暴露，阶段 3 / 归档阶段接入生产前必须修复）**：切段模式的 `prev_hash` 取内存链尾（`self._last_hash`），隐含「单进程单实例单写者」假设。一旦多进程/多实例共写同一份分段事件流，各自内存链尾互相不知情，会写出 `prev_hash` 相同的两条事件 → 哈希链分叉。这是 `v5.9 G2`（`event_log.py` 单文件分支注释）早已裁定的「内存链尾在多实例下不可信」问题在切段路径上的复现。当前切段模式无生产调用方、无多进程共写，故可接受；但**接入生产前，`prev_hash` 必须改为在锁内回读磁盘尾部（复用单文件模式 `_authoritative_tail_hash` 思路）**。代码内已加 ⚠️ 注释显式标注，见 `event_log.py` `append` 分段分支。
  - **具体触发路径（非抽象假设，项目内已有据）**：`docs/factor_mining_implementation_plan.md:783` 记录 G2 原始事故时明确点名——「L7 夜间任务与主干 Orchestrator 若各持一个 `EventLog` 实例共写同一文件，哈希链会断」。即本项目架构里本就存在一个跨进程写同一事件流的场景：L7 夜间评分/季度反思是独立定时任务（`README.md:73`），与白天主干 Orchestrator 是两个进程。当前它走单文件模式、且「真并发未跑」（`README.md:103`），所以安全；一旦 L7 夜间任务接入切段模式、同时真并发启动，两个进程各持内存链尾写同一份分段事件流，就会复现 G2 的同一类断链事故。故本缺口的触发条件是「L7 夜间 vs 主干接入切段 + 真并发启动」两者同时成立，在那之前是沉睡态、之后是活跃态。
- **回滚**：三阶段各自独立、可逆。阶段 1/2 未动 `Event` 格式，回滚 = 还原 `event_log.py`；阶段 3 删 `SegmentLog` 前先确认 backup/observability 已改接。
- **不引入**：DuckDB（P2-2）仍待后续批次；事件索引（P2-1）已随分段收敛完成后落地为内存倒排索引（`storage_protocol.md` §8.3 决策 4），避免在地基裂缝上铺新墙纸（`storage_protocol.md` §8.5）。
