# quant_ingest 收敛设计评审稿

> 状态：**A′ 切主链路已实施（2026-12-13）：§9.5 六步全部落地，产物层三文件物理删除，全量 1391 passed / 7 skipped / 0 failed**。§9.7 顶层 run 身份重构已于 2026-12-13 先于主链路实施。本稿保留评审时的问题与裁决链，实施结果回填在 §9.8。对应讨论台账 Q10/Q36/Q37/Q39/Q40（`docs/discussion_ledger.md`）。
> 用户诉求原文：「为什么 quant_ingest 要做这么复杂？我们只需要多个数据源按照可信度和数据丰富度来填充最终需要的 fused 表，quant_swarm 的数据来源就是 fused 表」。
> 本稿从白板前提出发，给出目标态、删除清单、待评审的关键张力与候选方案。所有"现状"均标代码出处，评审人可逐条核验。

## 0. 一句话主张与评审请求

**主张**：quant_ingest 应只保留"把外部数据按可信度/丰富度填进 fused 单表"的能力；quant_swarm 只读 fused 单表。围绕产物快照、目录回收、双态门控的那套治理层应移出 quant_ingest。

**用户裁决已定（2026-12-12 21:54）**：历史数据不变则支持重放、变了直接返回"数据变了"错误。据此重放 = 历史指纹校验 + 重算，不依赖快照层；方案推荐从 B 改为 **A′（无快照 + fused 历史指纹）**，详见第 5 节。

**用户补充裁决（2026-12-12 22:26，收口方案选择）**：字节级快照在两种情况下都没有价值——① 数据变了，说明有更准确的数据来更新，旧数据本就是错误数据、在它上面跑出的结果没有意义，取回无价值；② 数据没变，则直接从 fused 重取重算即可复现，不需快照。**因此快照层在任何分支都无价值，方案 A′ 从"推荐"升为"用户已裁决"**，方案 B/C 仅作对照留档。

**请求评审人回答的四件事**（方案取舍已裁决为 A′，以下均为实现细节，不再评审方案是否成立）：
1. **指纹口径** — fused 历史指纹是"全部历史分区 hash 组合"还是"重放窗口内分区 hash"？该口径直接决定 Q16 窗口级重放的粒度，以及"窗口外历史被改写能否被检出"。
2. **ST/股票池过滤的保留方式** — 核查（Q20）确认：`panel_artifact.py:46-94` 四步中，**多源 join / 网格补全 / 标准化在 fused 构建阶段（`fuse_sources.py::fuse`、`build_fused_all.py:180`）已做**，artifact 层是重复劳动，删即可、不需搬；唯一 fused 不做、且属口径纪律（消除幸存者偏差）的是 **ST/股票池过滤**（`universe_source.py:363`，ST 表实测 1765 行、主链路 `has_st=True` 生效）。评审点收窄为：这个纯函数挂到 `load_fused_panel` 可选参数是否足够，还是应在 fused 阶段统一做掉？**此前「ETL 搬家是最大隐藏成本」的判断已撤回（Q20）。**
3. **删除清单逐项确认 + 隐性代价拍板** — 第 4 节清单里哪些是"真冗余"、哪些是被 Q14/Q15/Q16 暗用的伪冗余；并拍板是否接受 `builder_version` 钉入身份的"代码变更保护"丢失（方案 A′ 只校验数据指纹，代码变了但数据没变时会重算通过，可能与旧结果不同）。
4. **接口与错误实现** — 第 6 节 `load_fused_panel` 签名是否足够；`DataChangedError` 定义位置与 payload；既有测试哪些保留 / 改写 / 删除。Q9 数据变更事件已裁决**不发**（23:29），不再评审事件名字段。

## 1. 白板前提（不依赖现状，先定应然）

从零设计一条"外部数据 → 因子挖掘"的链路，最小必要集合只有三段：

```
[外部数据源]  --按可信度/丰富度填充-->  [fused 单表]  --只读-->  [quant_swarm 因子挖掘]
```

- **数据源侧职责**：拉取、清洗、按可信度/丰富度覆盖/补齐字段、落进 fused。多源之间怎么取舍是这一侧的事。
- **fused 单表职责**：唯一数据真相源，append-only（历史分区不改写，见 Q8 / `parquet_source.py:211-221`）。
- **研究侧职责**：从 fused 读一份数据，做因子挖掘。它不该知道"这是从哪几个源拼的、产物版本怎么派生、目录怎么回收"。

在这个白板模型里，**quant_ingest 的边界 = 数据源侧 + fused 单表**，到此为止。产物治理不属于它。

## 2. 现状盘点：复杂度来自哪里

`src/quant_ingest/` 共 33 个模块。按白板边界二分：

### A 类——填 fused（白板模型内，保留）

| 类别 | 模块 | 职责 |
| --- | --- | --- |
| 源适配器 | `tencent_source.py`、`baostock_source.py`、`eastmoney_flow_source.py`、`ftshare_source.py`、`wudao_source.py`、`zhitu_source.py`、`cninfo_source.py`、`fundamental_source.py`、`universe_source.py` | 拉数 + 清洗 + 契约长表 |
| 落盘与融合 | `layout.py`、`ingest.py`、`parquet_source.py`、`aligner.py`、`adjust.py`、`index_manager.py`、`dtype_contract.py`、`registry.py` | L1 分区落盘、多源对齐/复权/标准化、契约校验 |
| 融合脚本 | `scripts/fuse_sources.py`（六源→fused）、`scripts/build_fused_all.py`（全市场 fused_all）、`scripts/build_market_daily.py` 等 | 把多源填进 fused（首次 `write_partitioned`、增量 `append_partitioned`） |

这一类是用户说的"按可信度和丰富度填充 fused"，**无争议保留**。

### B 类——产物治理（白板模型外，收敛对象）

| 模块 | 现状职责 | 生产侧实际依赖 |
| --- | --- | --- |
| `artifact_store.py` | `ParquetArtifactStore.write` 用 `(name, caliber, content_hash, builder_version, provenance)` 派生 version，write-once 落 `panel.parquet`（`:68-71, 154-161`） | 仅 `scripts/run_research.py` + `panel_artifact.py` |
| `panel_artifact.py` | `build_panel_artifact`：读已融合表 → 重复的 join/网格/标准化 → **ST/股票池过滤（唯一非冗余）** → 物化产物（`:24-101`，见 Q20） | 仅 `run_research.py` + 测试 |
| `manifest_v2.py` | 整表内容 hash `compute_version_hash_v2`（`:158-195`） | 被 `artifact_store.py` 用于 version 派生 |
| `catalog.py` | ArtifactCatalog 保留/回收，探索态产物过期回收（`:143-204`） | 仅测试直接验证；无生产写路径 |
| `atomic_replace.py` / `file_lock.py` | 文件锁 + 原子提交，用于 parquet 分区/artifact 跨进程串行化 | 被 `artifact_store.write`、`parquet_source.append_partitioned` 调用 |
| 双态门控 / 回收 | `Provenance.EXPLORATORY/PUBLISHED` 在产物上打标，`assert_formal` 拒探索态进基线/晋升 | 见第 5 节：门控本身在研究侧 `core/research_mode.py`，**不在 quant_ingest** |

**关键事实（已核查）**：生产侧代码里 import 产物层的只有 `scripts/run_research.py`；其余引用全部在测试。也就是说，B 类目前的服务对象是一条"fused → 物化产物 → Panel"的路径，而这条路径正是用户主张要去掉的中间层。

## 3. 目标架构

```
外部数据源 ──填──> fused 单表(append-only) ──只读薄适配──> Panel ──> quant_swarm 因子挖掘
                        │
                        └─ 数据口径变更 → 重放校验失败抛 DataChangedError(Q9/Q11，§9 规划)
```

- **fused → Panel 薄适配**：新增 `load_fused_panel(root, start_date, end_date, version_hash=None, drop_st=True) -> Panel`（或等价接口），只做：读 fused parquet → 转成 Panel 矩阵 → 填 `artifact_id` / `provenance`。不写盘、不做 join / 网格 / 标准化（这些已在 fused 构建时完成）；**但 ST/股票池过滤保留为 `drop_st` 可选参数**（Q25/Q31：唯一非冗余、消除幸存者偏差，数据来自专门 ST 表 `parquet/st_intervals/data.parquet` 与可选 universe 表，不是 fused 单表——Q25 已接受的例外，见 Q38）。
- **数据变更审计**：口径变更（改历史分区）**不发独立事件**（Q9 裁决）；审计痕迹是重放时 checksum 校验失败抛出的 `DataChangedError`（§9 规划，当前未落地）。正常每日新增（`append_partitioned`）不改历史分区，校验通过。判据见 Q11：绑"是否改写历史分区"，不绑整表 hash（否则每日增量误报，Q8 已证）。
- **`version_hash` 的语义收缩**：仅作"当前 fused 是否等于实验记录所声明版本"的校验信号，**不声称能取回老数据**（Q6 用户已拍：口径变更后旧结果不需复现）。

## 4. 删除清单与影响

| 删除项 | 直接后果 | 依赖它的现有能力 |
| --- | --- | --- |
| `artifact_store.py` / `panel_artifact.py` | 失去 write-once 产物与 build 流程 | Q14 的"钉版本重放一致"、Q16 的"钉历史窗口重建" |
| `manifest_v2.py` 的整表 hash | 失去产物 version 派生来源 | Q15 的 `data_version_hash` 锚点（`artifact_id`）|
| `catalog.py` 保留/回收 | 探索态产物无生命周期管理 | 阶段 3 的 ArtifactCatalog 测试 |
| `atomic_replace.py` / `file_lock.py`（若仅服务产物层） | 产物层跨进程串行化消失 | 多进程写入数据链测试（阶段 4）——**注意：`file_lock` 也服务 `append_partitioned`，需保留** |
| B 类相关测试 | 约 4 个测试文件失效 | `test_exploratory_gate_and_catalog.py`、`test_replay_version_anchor.py` 等 |

**不能删的**：`file_lock.py` 与 `atomic_replace.py` 的分区提交部分——它们保证 fused 的 `append_partitioned` 跨进程安全（阶段 4 已提交，与产物层无关）。

## 5. 核心张力与用户裁决（本次评审的重点）

这里曾存在一个真实冲突，现已被用户裁决，记录如下：

- **Q7（用户决策）**：口径变更后旧结果不需复现，只需知道"数据变更、无法复现"。→ 支持删除产物快照层。
- **Q14/Q15/Q16（刚落地）**：重放核验靠产物的 `artifact_id`（由 content_hash 派生）；Q15 让 `BACKTESTED.data_version_hash` 从 `artifact_id` 派生；Q16 让历史窗口进 `caliber → version`。→ 这些**都依赖产物层存在**。
- **Q17（本轮确认）**：随手试的好结果不算正式统计——这依赖研究侧双态门控，而门控读的是 `panel.provenance`，由产物层打标。→ 删产物层后，这个标记的载体没了。

### 5.1 用户裁决（2026-12-12 21:54）

> **"历史数据不变，支持重放；变了，直接返回类似数据变了的错误就行。"**

这条裁决把"重放"从**「取回快照复现」**重新定义为**「历史指纹校验 + 重算」**：

- **重放的判据不再是"能不能取回老数据"，而是"历史数据有没有变"**。未变 → 用当前 fused 重算，结果即与旧结果一致（输入相同、代码相同）；变了 → **直接返回 `DataChangedError`**，不试图复现。这兑现了 Q7——不维护快照，只标记"变了、不可复现"。
- **判据绑"历史分区被改写"，不绑整表 hash**（Q8 已证：每日 `append_partitioned` 会改整表 hash，但不改历史分区）。所以需要一个**历史分区指纹**：对 fused 的历史分区（或重放窗口内的数据）算 hash，存进实验记录；重放时重算该指纹并对比。
- 这实质选择了**方案 A 的方向（无快照）**，但**保留 Q14 的重放能力**——不是"回退 Q14/Q15/Q16"，而是**换载体**：`artifact_id` / `data_version_hash` 从"产物 version"改为"fused 历史指纹"。

#### 5.1.1 快照为何在任何分支都无价值（用户补充裁决 2026-12-12 22:26）

> **"变了能取回也没有意义——既然变了肯定是有更准确的数据来更新，之前数据就是错误数据上跑出的结果，没有意义；没变的话，就能从 fused 表重新取出来，依旧能复现。"**

这条论证穷尽了两种分支，证明字节级快照是伪需求：

- **分支一：历史数据变了** → 变化本身意味着"更准确的数据替换了错误数据"。旧结果是错误数据上的产物，没有意义；取回它（Q18 证实当前产物层技术上做得到）也没有价值。**快照在此分支无用。**
- **分支二：历史数据没变** → fused 里就是当时的数据，`load_fused_panel` 重读重算即可复现，字节一致来自"输入相同 + 代码相同"，不来自"存了一份拷贝"。**快照在此分支冗余。**

结论：**快照层没有需要它成立的分支**——它既救不了"变了"的场景（旧结果无意义），也不是"没变"场景的必要条件（fused 可重取）。因此方案 A′ 不是"用能力换简洁"的折中，而是**删除一个从未提供不可替代价值的层**。Q18 记录的"字节级复现能力仍在"是技术事实，但本裁决赋予它价值判断：该能力无实际用途。

### 5.2 裁决对 Q14/Q15/Q16 的调整（换载体，不推翻）

| 既有能力 | 原载体 | 裁决后载体 |
| --- | --- | --- |
| Q14 重放一致性 | 钉 `panel.artifact_id` → 取回不可变 `panel.parquet` | 钉 fused 历史指纹 → 校验未变 → 用当前 fused 重算 |
| Q15 `data_version_hash` | 从 `panel.artifact_id` 派生 | 从 fused 历史指纹派生（`resolve_data_version_hash` 改读 fused 指纹） |
| Q16 历史窗口重建 | 窗口进 `caliber → version`，命中 write-once | 窗口内历史数据指纹进实验记录；同窗指纹相同则可重放，不同则 `DataChangedError` |
| Q17 provenance | `panel.provenance`（产物打标） | 运行参数 `mode` 承担（门控本身已在研究侧，见 `core/research_mode.py`） |

**新增错误语义**：`DataChangedError`（落点 Q28 定为 `quant_panel/errors.py`，PanelError 子类）——Q32 定稿单值指纹后 payload 调整为 `expected_fingerprint` / `actual_fingerprint` / `window`（单值口径无 `changed_partitions`，不再有分区级定位）；在 `load_fused_panel` 校验 `fused_fingerprint` 不匹配时抛出。Q9 裁决后**不再另发 `DATA_VERSION_CHANGED` 事件**；这次报错本身就是审计痕迹（§9 规划，当前未落地）。

**用户已裁决方案（2026-12-12 22:26）**：

- **方案 A′（已裁决）**：删产物层；`artifact_id` = fused 历史分区指纹；重放走"指纹校验 + 重算"，变了抛 `DataChangedError`。无快照、无 write-once。裁决依据是 5.1.1 的"快照无价值"论证。
- **方案 C**（fused 分区即快照）：与 A′ 相近，但保留"分区即快照"的表述；因用户已否定快照语义，A′ 为最终口径，C 仅留档。

**评审范围因此收窄**：方案选择已定（A′），第三方只需评审实现细节（指纹口径、错误语义、删除清单、接口），不再评审方案取舍。

三个原始候选方案留存以作对照：

**方案 A——彻底删 B，重放核验降级**
- 删掉产物层，`Panel.artifact_id` 改为 fused 分区 hash 或 `version_hash` 参数传入。
- `data_version_hash` 从 fused hash 派生（Q15 改实现），不再有 write-once 快照。
- 代价：Q14 的"钉版本重放一致"失效（fused 已变就取不回老数据，与 Q6 一致）；Q16 的"钉窗口重建命中 write-once"失效；Q17 的 provenance 载体要另找（改由运行参数 `mode` 承担，不落数据属性）。
- 符合 Q7 的"不需复现"，但要回退刚提交的 Q15/Q16。

**方案 B——保留最小产物身份层，删治理层**（我倾向）
- 保留 `artifact_store.write` 的 write-once + version 派生（这是 Q14/Q15/Q16/Q17 的载体），但把它**移出 quant_ingest**，移到 `quant_panel` 或独立 `artifact` 包。
- 删 `catalog.py` 保留/回收、`panel_artifact.py` 的多源 join/网格补全（fused 已做），`manifest_v2` 里与产物无关的部分。
- `quant_ingest` 只剩 A 类 + 一个只读薄适配 `load_fused_panel`；产物身份层成为独立小模块，研究侧仍可用 Q15/Q16 的核验能力。
- 代价：多一个包，但边界清晰——"填 fused" 与 "给 fused 拍身份快照" 是两件事，分开符合单一职责。

**方案 C——fused 分区即快照，彻底无产物层**
- fused 分区 append-only 本身就是不可变快照；`Panel.artifact_id` = 当前 fused 的分区 hash 组合。
- 重放核验靠"实验记录里存 fused 分区 hash 列表"，而非产物版本。
- 代价：窗口级细粒度身份（Q16）表达力下降；Q17 的 provenance 完全靠运行参数。最简但能力最弱。

## 6. 待评审的接口草案

```python
# quant_ingest 唯一暴露给研究侧的数据入口（薄适配）
def load_fused_panel(
    root: str | Path,
    *,
    start_date: str,   # 正式 run 必填(Q35)：钉死的历史起点，拒 None
    end_date: str,     # 正式 run 必填(Q35)：钉死的历史终点，拒 None/滚动值
    version_hash: str | None = None,   # 校验用：当前 fused 是否等于实验声明版本
    drop_st: bool = True,   # Q25/Q31/Q38：ST/股票池过滤，唯一非冗余变换
    st_intervals: pl.DataFrame | None = None,  # 来源 parquet/st_intervals/data.parquet
    universe_df: pl.DataFrame | None = None,   # 可选股票池元数据
    mode: ResearchMode = ResearchMode.FORMAL,  # provenance 由运行参数承担(Q17)
) -> Panel:
    """读 fused parquet → Panel。不写盘、不 join、不网格、不标准化(fused 已做)。
    ST/股票池过滤走 filter_universe 逐日掩码(drop_st，Q38 修正"不过滤"旧文字)。
    version_hash 只校验历史指纹，不取回老数据(Q6/Q7)。
    历史指纹不匹配 → 抛 DataChangedError(用户裁决 2026-12-12 21:54)。
    start/end 必填(Q35)：无窗口=全历史指纹会随每日新增误报，故拒 None。"""
```

评审点（裁决后收敛为一个）：`artifact_id` 由 **fused 历史分区指纹** 派生（方案 A′/C），产物层不再写它。指纹口径已由 Q32 定为**实验声明窗口内的单值 hash**。

**窗口边界与落地口径（Q35 定稿，2026-12-13）**：设 W=[start,end]，指纹只覆盖 W 内分区。① d<s 或 d>e 的改写→不进指纹、不进计算→检不到但结果不变（纯审计盲区，Q30 已接受）；② W 内改写或补分区→指纹变→`DataChangedError`；③ 每日新增 d>e→不进窗口→不误报（设计目的）。前提 e 是钉死的历史日期，滚动 end 使基线不可比。两个缺口已闭合：**① `run_research.py` 的 `--start-date/--end-date` 改为正式 run 必填、拒 None**（消除"无窗口→全历史指纹随每日新增误报"路径；不采纳"存分区名集合"与"无窗口免校验"两案，Q35 选 a）；**② 基线 payload 补存 `window_start`/`window_end`**，重放端从 `RESEARCH_MODE_ENTERED.payload` 自动读 W 重算，不再依赖人工重传。

## 7. 明确不做（无论哪个方案）

- fused 仍是唯一真相源；不恢复"六源不可变可溯源"旧纪律（用户 2026-11-29 已废）。
- 不维护历史快照以复现旧结果（Q7）——"不可复现"用重放报错（`DataChangedError`）标记，不用快照兜底，也不发独立数据变更事件（Q9）。
- **历史数据变了不试图复现，直接返回 `DataChangedError`**（用户裁决 2026-12-12 21:54）——重放只在历史指纹一致时成立。
- 不把外部数据溯源责任揽进项目（用户决策：溯源责任在用户）。
- 多进程写入安全保留（`file_lock` / `atomic_replace` 的分区提交部分不动）。

## 8. 评审输出要求

方案选择已裁决为 A′，不再接受"换方案"的评审意见。请第三方逐条回答第 0 节四件事（指纹口径 / ETL 搬家与口径对齐 / 删除清单与隐性代价 / 接口与事件实现），结论回填 Q10 后再决定是否动手——本阶段不改代码。

## 9. 三项剩余评审结论（2026-12-12 自主核查，达到可实施程度）

用户 22:58 决定「继续评审直到可实施」，不立即改码。以下逐项核查代码后给出结论；凡需用户再拍板者单列，不自行假设。

### 9.1 评审①：fused 历史指纹口径 — **结论：复用分区 `_SUCCESS` checksum，不做整表 hash**

- **发现（2026-12-12 23:38 实测复核）**：`ParquetDataSource` 每个分区提交时已在 `_SUCCESS` 写 `FileManifest.checksum = sha256(parquet 文件字节)`（`atomic_replace.py:256-259`）。`D:/quant_data/parquet/fused` 共 2925 个 `date=*` 分区，**全部**有 `_SUCCESS` 且都含本分区 `data.parquet` 的 checksum（own-partition 命中 2925/2925）；抽样 `date=2026-12-11` 的 checksum 与实际文件字节重算一致。注意：其中 2915 个 `_SUCCESS` 写的是**全量 2915 条文件清单**（约 513KB/个，合计约 1.46GB），10 个增量分区只含 1~2 条；实测按内容哈希只有 11 种取值——**2915 个逐字节完全相同**（同一全量 batch `fused_hfq`、同一 timestamp），10 个增量各不同（`fused_daily_incr`）。marker 顶层含 `manifest_hash`/`files`/`timestamp`/`batch_id`/`event_id`（`atomic_replace.py:47-81`），`files` 是整批清单而非本分区专属。「清单已存在磁盘」与「实验记录里另存一份」是两件事。
- **口径（Q32 定稿，23:57）**：`fused_fingerprint = sha256(排序后的 (分区名, checksum) 列表)`，**只对实验声明窗口内的分区计算**（窗口来自 Q16 `--start-date/--end-date`），不覆盖全部历史。理由：全历史单值指纹会随每日新增变化 → 重放必误报，与 Q8「每日新增不改历史」冲突；单值 hash 也无法"比对子集"（原 §9.1 自相矛盾，已收死）。窗口外改写检不到是 Q30 已接受的边界。重放时按同窗口重算指纹与实验记录基线比对，不同即抛 `DataChangedError`。
- **解决 Q19①的张力（Q32 定稿）**：存**单值 `fused_fingerprint`**（排序后的 `(分区名, checksum)` 列表取 hash），不存分区级清单。Q34 已判「全量 vs 子集」为伪问题；Q32 进一步定"存单值、不存清单"。重放时按同窗口重算指纹比对，不同即报错；窗口外改写检不到（Q30 边界）。
- **落点（Q32 定稿，Q35 补窗口字段）**：指纹 + `builder_version` + **`window_start`/`window_end`**（Q35）写进 **run 级事件 `RESEARCH_MODE_ENTERED` 的 payload**（`core/events.py:163`，每 run 一条，由 `enter_research_mode` 写入），不放 `BACKTESTED`（每因子一条会重复膨胀）。窗口必填拒 None（Q35 选 a），重放端从 payload 自动读 W 重算指纹，不依赖人工重传。payload 进哈希链，符合「事件流是事实源」。当前树无 `fused_fingerprint` 实现、该事件也不收指纹/窗口参数，属 §9 待实施。
- **澄清（用户追问 23:11；按 Q9/Q31 更新）**：窗口外改写**不影响单次重放一致性**——`build_panel_artifact` 用 `load_parquet(source, start_date, end_date)` 只读 `[start, end]` 内分区（`panel_artifact.py:48`；`parquet_source.py:78-90`），窗口外数据不进这次因子计算。两种粒度下"重放结果一致"都成立。"沉默"仅指**审计层**：Q9 已取消 `DATA_VERSION_CHANGED`，窗口外改写不发事件；重放按声明窗口重算窗口内单值指纹比对（见 9.4，Q32 定稿），所以窗口外改写不会在本次重放触发 `DataChangedError`，除非将来重放窗口覆盖它。取舍是审计材料完整性 vs 存储节省，不是结果正确性。上轮"永久沉默"混淆两层，特此更正。

### 9.2 评审②：删除清单修正 + builder_version 隐性代价 — **结论：清单需修正两处；隐性代价接受且需显式记账**

- **清单修正（原 §4 有误）**：
  - `manifest_v2.py` **不能删**——`parquet_source.py:23-25,112,139,174,237` 用它算 fused 写入的 version_hash，是 fused 写入链的一部分，非产物层专属。
  - `atomic_replace.py` / `file_lock.py` **不能删**——服务 `append_partitioned` 的跨进程串行化（阶段 4 成果），与产物层无关。
  - 真正可删：`artifact_store.py`、`panel_artifact.py`、`catalog.py`（生产侧仅 `run_research.py` + `__init__` import）；`manifest_v2` 中只服务产物的 `compute_version_hash_v2` 保留给 fused。
  - **后续修订（2026-12-13 03:02，Q46 用户拍板）**：上条 `manifest_v2` "不能删"是当时基于"fused 写入链需要该哈希"的判断。Q46 逐行核查确认四个调用点全部只写不读、生产侧零消费者，用户据此授权删除——`manifest_v2.py` 已物理删除，`compute_version_hash` 的流式哈希内联到 `manifest.py`，`DATA_BATCH_COMMITTED` / `DATA_APPENDED` 不再携带 `data_version_hash` / `runtime_fingerprint`。`atomic_replace.py` / `file_lock.py` 结论不变，仍保留。
- **builder_version 隐性代价**：方案 A′ 只校验数据指纹，代码变更（builder 逻辑改了）但数据不变时，重算会通过校验、结果却可能与旧结果不同。处理办法：**把 `builder_version` 作为独立字段写进实验记录并参与比对**——指纹一致 + builder_version 一致才算可重放；builder 变了即使数据没变也报 `DataChangedError`（语义扩展为"输入或变换逻辑变了"）。这样不需要快照，也找回代码变更保护。**已定稿接受该语义扩展**（Q27，见 9.4 第 2 条）。

### 9.3 评审③：DataChangedError 落点与判据 — **结论：异常归 quant_panel，不发事件，判据绑分区 checksum**

- **`DataChangedError` 位置**：`quant_panel/errors.py`（`PanelError` 子类）。理由：它是 `load_fused_panel` 校验失败时抛给研究侧的错误，与 `ArtifactNotFound` / `CaliberMismatch` 同类；payload 按 Q32 单值口径带 `expected_fingerprint` / `actual_fingerprint` / `window`（原分区级 `partition`/`checksum` 字段作废）。
- **Q9 数据变更事件**：**取消**（用户 23:29）。不登记 `DATA_VERSION_CHANGED`，不往 `events.db` append；原拟 `quant_ingest/events.py` 落点与 payload（`source_id` / `changed_partitions` / `expected_checksum` / `actual_checksum` / `detected_at`）作废，仅留痕。审计痕迹由下面的 `DataChangedError` 报错承担。
- **判据**：与 Q11 一致，绑"历史分区 checksum 是否改变"，不绑整表 hash。正常 `append_partitioned` 加新分区不改旧 checksum → 重放校验通过；改写历史分区 → checksum 变 → `load_fused_panel` 抛 `DataChangedError`。**无事件 append**，错误即审计痕迹（§9 规划，当前未落地）。

### 9.4 两项拍板定稿（2026-12-12 23:11）

用户在 AskUserQuestion 中未逐项选择，而是追问 Q26 的"沉默"含义；澄清后用户指示"继续完成未完成的任务"。结合 Q7 口径（数据变了要能知道）与两轮一致的推荐形成定稿（后续裁决：23:29 Q9 取消事件 → 第 1 条「发事件」理由失效；23:50 Q31 判「全量 vs 子集」为伪问题；23:57 Q32 定稿单值指纹挂 `RESEARCH_MODE_ENTERED`）：

1. **重放基线：单值 `fused_fingerprint`，挂 `RESEARCH_MODE_ENTERED`（Q32 定稿）**。Q34 判「全量 vs 子集」为伪问题（磁盘 `_SUCCESS` 已有 checksum、Q9 取消事件、单值无清单粒度）；Q32 定稿为**单值指纹**（按声明窗口内分区计算，避免每日新增误报）+ `builder_version`，写在 run 级 `RESEARCH_MODE_ENTERED.payload`。不放 `BACKTESTED`（每因子一条重复膨胀）。当前树未实现，属 §9 待实施。
2. **builder_version：纳入校验**。理由：找回 Q19③的代码变更保护——代码改了即使数据没变也报 `DataChangedError`（语义扩为"输入或变换变了"），无需快照。
3. **窗口必填 + 基线存窗口（Q35 定稿，2026-12-13）**：`--start-date/--end-date` 改为正式 run 必填、拒 None（选 a，不采纳"存分区名集合"与"无窗口免校验"）；基线 payload 在同字段补存 `window_start`/`window_end`，重放端自动读 W 重算。闭合 Q32"按窗口算指纹"的两个落地缺口。

**至此 §9 各项结论全部定稿**——Q31 判伪、Q32 定稿单值指纹挂 `RESEARCH_MODE_ENTERED`、Q35 闭合窗口落地缺口，实现顺序见 §9.5；代码尚未实施，需用户明确"开始实施"。

### 9.5 实施顺序（A′ 收敛，已执行；结果见 §9.8）

1. 新建 `load_fused_panel`（fused parquet → Panel，`start_date`/`end_date` **必填**、拒 None（Q35），`drop_st` 可选参数走逐日掩码 `filter_universe`）。
2. 新增 `quant_panel/errors.py::DataChangedError`（PanelError 子类，payload `expected_fingerprint`/`actual_fingerprint`/`window`；`window` 由基线 payload 的 `window_start`/`window_end` 填充）。
3. **不发数据变更事件**（Q9 裁决）：`quant_ingest/events.py` 不新增常量，组合根不做 append；审计痕迹由第 2 步的 `DataChangedError` 报错承担。
4. `run_research.py` 的 `--start-date/--end-date` 改为必填（Q35 选 a，拒 None）；`resolve_data_version_hash` 改由窗口内 `fused_fingerprint`（读 `RESEARCH_MODE_ENTERED` payload）+ `builder_version` 派生：`enter_research_mode` 的 payload 新增 `fused_fingerprint` + `builder_version` + `window_start`/`window_end`（Q35），`resolve_data_version_hash` **保持纯函数、只读 ctx**（Q37 解法 1）：由组合根从 §9.7 的 `RunIdentity` 声明读窗口/指纹后显式注入 ctx 的 `data_version_hash`，走现有 `explicit` 分支（保留"裸 Panel 返回空串"负向语义）；不再写"纯函数读 payload"。重放端从声明的窗口字段自动重算指纹。Q32 定稿：单值指纹、不存清单。
5. 切换 `run_research.py` 主链路到薄适配；删除 `artifact_store.py` / `panel_artifact.py` / `catalog.py`（`atomic_replace`/`file_lock` 保留——服务 fused 写入链；`manifest_v2` 后经 Q46 授权追加删除）。
6. 改写测试：Q15/Q16 断言从 artifact_id/write-once 迁到窗口内 `fused_fingerprint`（`RESEARCH_MODE_ENTERED.payload`）+ `DataChangedError` 错误路径；保留负向对照（裸 Panel 返回空串、每日新增不误报、窗口外改写边界）。全量回归、基线同步、文档同步。

### 9.6 继续评审发现的三处冲突（2026-12-13，逐行核查代码后）

前五节定稿后继续核查，发现三处文档与代码的实质矛盾（均为代码事实，非假设场景）：

1. **Q38（已收口）"不做过滤"残留旧文字**：§3/§6 原写 `load_fused_panel` "不做过滤"，但 Q25/Q31 已裁决 ST/股票池过滤挂 `load_fused_panel`（唯一非冗余、消除幸存者偏差）。已修正 §3/§6 措辞与签名为 `drop_st` 可选参数；ST 数据来自 `parquet/st_intervals/data.parquet`（`st_intervals.py:13-19`）与可选 universe 表，非 fused 单表——Q25 已接受的例外。
2. **Q36（待拍板）身份字段体系未定**：`RESEARCH_MODE_ENTERED.payload` 现有 `artifact_id`（`core/research_mode.py:47`）+ ResearchRun 自带的 `fingerprint`（mode+note 配置指纹，`quant_panel/research_mode.py:42-46`）；Q32/Q35 又要新增 `fused_fingerprint`（数据指纹）；`BACKTESTED` 另带 `data_version_hash`（`orchestrator.py:1135`）。若 `artifact_id` = `fused_fingerprint`，同一 payload 存两份同值字段；三者派生关系未定，`fingerprint` 与 `fused_fingerprint` 名字近、语义异。**待拍板**：单一数据身份字段名、三者派生关系、payload 是否去重。
3. **Q37（待拍板）`resolve_data_version_hash` 读不到事件 payload**：§9.5 第 4 步写"从 `RESEARCH_MODE_ENTERED` payload 读指纹派生"，但 `resolve_data_version_hash(ctx)`（`orchestrator.py:54`）是**纯函数、签名只有 ctx**，无 event_log；基线事件由 `run_min_kernel.py:43` 在入口写，调用点在 `orchestrator.py:372` 的批处理阶段。解法 (1) 组合根读事件显式注入 ctx（走现有 `explicit` 分支、不改纯函数，倾向）；(2) 改函数签名接收 event_log（破坏纯函数、需改测试）。**待拍板**。

### 9.7 顶层 run 身份重构（Q40 第一步，2026-12-13 已实施）

用户裁决「先做顶层 run 身份重构」：在 A′ 切主链路之前，先把"一次顶层运行"做成一等公民，解决 §9.6 指出的致命前提错误（一次 full run 写三条 `RESEARCH_MODE_ENTERED`，`query_latest` 取到的是最后一次 kernel 声明）。

**已落地代码**：

- `core/run_identity.py::RunIdentity`（冻结）：uuid4 hex `run_id` + mode/note + 窗口 + `data_fingerprint` + `builder_version` + `drop_st`/universe；`provenance` 由 mode 派生（Q39②）；`identity_fingerprint` 与 `ResearchRun.fingerprint` 区分命名（Q36 命名冲突缓解）。`run_id` 复用 `Event.SCOPE_FIELDS` 已保留的字段与 `append(scope=)`/`query(scope=)`（既有模式见 `core/runmode.py:121-136`），**不改 Event 结构、不改哈希链**——直接规避 Q40 坏处②。
- `enter_research_mode` 按 `query(RESEARCH_MODE_ENTERED, scope=run_id)` 幂等：同一顶层 run 三次 kernel 入口只写一条声明，mode 混用显式 `ResearchModeViolation`；不传 identity 保持旧行为（向后兼容既有调用与测试）。
- `run_full`/`run_min_kernel`/`run_shadow`/`run_ablation` 全程下传 identity；`scripts/run_research.py` 创建并打印 run_id；`run_full` 返回 run_id。
- 测试 `tests/core/test_run_identity.py` 13 项（含空 run_id、裸串 mode、mode 混用、旧路径兼容 4 项负向对照）；全量 **1382 passed / 7 skipped / 0 failed**（1369+13）。

**未落地 / 不在本批范围**：`fused_fingerprint` 仍零实现；`resolve_data_version_hash` 仍是只读 ctx 的纯函数（Q37 解法 1 的 ctx 注入留 A′ 批次）；`data_version_hash` 字段名/语义/六处消费者未动（Q40 坏处④）；`artifact_id` 与 `data_fingerprint` 同值共存的去重留 Q36。因此 §9.5 第 4 步在 A′ 切主链路时须改为"从 `RunIdentity` 声明取窗口/指纹经组合根显式注入 ctx"，不再写"纯函数读 payload"。

### 9.8 A′ 切主链路实施结果（2026-12-13）

用户裁决「开始实施 A′ 切主链路」+「物理删除+改写测试」+「统一为 fused 指纹」后落地。逐项对应 §9.5 六步，全部为代码事实：

1. **薄适配**：新增 `src/quant_ingest/fused_panel.py::load_fused_panel(root, *, start_date, end_date, version_hash=None, builder_version=None, drop_st=True, st_intervals=None, universe_df=None, mode=FORMAL, contract=None)`；窗口必填拒 None（Q35），ST/股票池过滤走 `filter_universe`（Q38），provenance 由 mode 派生（Q39），不写盘、不做 join/网格/标准化（已在 fused 构建阶段完成，Q20）。过滤口径另由 `compute_filter_fingerprint(drop_st, universe)` 编码，`expected_filter_fingerprint` 基线不符即抛 DataChangedError（Q39 闭合）。
2. **错误语义**：`quant_panel/errors.py::DataChangedError`（PanelError 子类）承载 expected/actual fingerprint + window；数据或 builder_version 不符即抛，不试图复现（Q7/Q11/Q27）。
3. **不发事件**（Q9）：`quant_ingest/events.py` 未新增常量，组合根不 append；审计痕迹由 `DataChangedError` 报错承担。
4. **窗口与身份**：`scripts/run_research.py` 真实主链路 `--start-date/--end-date` 必填（synthetic 路径保留为离线内存 Panel）；`RunIdentity.create(data_fingerprint=panel.artifact_id)` 把窗口 / 指纹 / builder_version / drop_st / universe 写进唯一的 `RESEARCH_MODE_ENTERED`（Q40 幂等）。`resolve_data_version_hash` **仍是只读 ctx 的纯函数、未改签名**——Q37 的实际解法不是原定"组合根注入 ctx"，而是让 `panel.artifact_id` 承载 fused 指纹，走现有 `panel.artifact_id` 分支自然同源（Q36/Q47）。
5. **物理删除**：`artifact_store.py` / `panel_artifact.py` / `catalog.py` 删除，`quant_ingest/__init__.py` 清掉旧导出与重复 `DEFAULT_BASE_SOURCE_ID`；`atomic_replace` / `file_lock` 保留（服务 fused 写入链）；`manifest_v2` 在 Q46 补批追加删除。测试中对已删模块的负向对照字符串改为真实存在的 `quant_ingest.fused_panel`。
6. **测试与回归**：新增 `tests/core/test_fused_panel.py` 14 项（指纹稳定/窗口隔离/每日新增不误报/窗口内改写检出/重放通过/数据与 builder 与过滤口径不符抛错/窗口 None 拒收/无 `_SUCCESS` 拒收等）；Q15/Q16 等旧断言迁到 fused 语义；多进程 D2/D5 修复"共用 batch_id → staging 目录互相踩踏"的假绿（改用每进程唯一 batch_id，竞态落回目标分区）。全量 **1383 passed / 7 skipped / 0 failed**（当时基线链 1382 → 1385 → 1386 → 1383；随后 Q12 JSONL 兼容层守卫 +1 → 1384，Q49 断点续跑闭合 +7 → 当前 1391）。

**Q39 补批（2026-12-13 用户拍板「重放校验消费过滤口径」）**：用户新增的测试原断言"数据指纹层同窗不同过滤同值、由声明层区分"，经澄清后选择让重放校验也消费口径。落地：`compute_filter_fingerprint(drop_st, universe)` 16 字符短 hash；`load_fused_panel` 新增 `universe_label` / `expected_filter_fingerprint`，基线非空且不符抛 `DataChangedError`（message 标"过滤口径已变更"）；组合根新增 `--drop-st` / `--universe` / `--expected-filter-fingerprint`，把本次口径填进 `RunIdentity` 声明并打印指纹供下次钉基线。数据指纹（64 字符）口径不变，仍只覆盖窗口内分区 checksum——两层分工：数据层答"输入变没变"，过滤口径层答"这次跑的是哪种口径"。

**Q46 补批（2026-12-13 03:02 用户拍板「删掉 manifest_v2.py 和那 4 个调用点」）**：Q46 核查确认 `compute_version_hash_v2` 的四个调用点（`parquet_source.py:112/139/174/237`）全部只写事件/内存对象、生产侧零消费者，是历史 P1-2「L1→L0 绑定」留下的无消费者留痕。落地：物理删除 `manifest_v2.py` 与其专属测试 `test_manifest_v2.py`；`compute_version_hash` 的 `_stream_df_hash` 内联到 `manifest.py`（v1 链路仍是 `get_version_hash` 契约实现，不能删）；`parquet_source.py` 改用 v3.9 `ManifestBuilder(event_log=...)`，`DATA_BATCH_COMMITTED` / `DATA_APPENDED` 不再写 `data_version_hash` / `runtime_fingerprint`，`DATA_LOADED` 与 `get_version_hash` 走 v1 入口；独立包 `pyproject.toml` 去掉 scipy（唯一消费者是已删的 `RuntimeFingerprint`）。负向对照：两处事件字段不得复活、独立包不得重新声明 scipy。基线 1386 → 1383（减少的 3 项即已删专属测试）。**Q45 的「同名不同义」随之消解**：生产侧 `data_version_hash` 字段已不存在，研究侧 `BACKTESTED.data_version_hash` 仍是窗口内 fused 指纹，语义不变。

**Q49 补批（2026-12-13 03:53 用户拍板「把断点恢复两个缺口都闭合」）**：Q48 跨进程验证暴露两缺口——①`RunCheckpoint` 无续跑构造器、`resume_from` 只是建议值；②生产入口零引用。落地：
- `run_lifecycle.py`：`RunCheckpoint.resume(recovered, stages=...)` 构造器——复用同一 run_id，从第一个未完成阶段起，**不重放已完成阶段、不重复写 RUN_PHASE_STARTED**，写一条 `RUN_PHASE_RESUMED` 留痕；`RecoveredRun`/`RunRecovery` 增 `stages` 参数支持阶段子集；新增 `PRODUCTION_STAGES`（组合根 COLD_START/INGEST + run_full MINE/GRADE/PROMOTE）/ `FULL_RUN_STAGES`（run_full 独立调用）。
- `events.py` 新增 `RUN_PHASE_RESUMED`（ALL_EVENTS 自动收集，事件名守护覆盖）。
- `run_full.py` 增可选 `checkpoint` 参数，阶段完成落 `RUN_PHASE_COMPLETED`；续跑走 `_pending()` 跳过已完成阶段（各阶段自包含：shadow/ablation 内部各自重跑 kernel，跳过安全）；校验 checkpoint.run_id 与身份一致、stages 仅接受两种子集。
- `scripts/run_research.py` 正式态装配 PRODUCTION_STAGES checkpoint（组合根标 COLD_START/INGEST，run_full 标后三阶段），新增 `--resume-run-id` 复用原 run_id 从断点续跑；探索态不建恢复点（不计 N、无续跑价值）。
- 跨进程演练实测：进程 A 完成 COLD_START/INGEST/MINE 后崩溃 → 进程 B `resume_from=grade`，只推进 GRADE/PROMOTE；每阶段 COMPLETED 恰好 1 条、STARTED 恰好 1 条、RESUMED 1 条、哈希链完整。基线 1384 → 1391（+7 断言）。

**三处冲突回填**：Q36 = 值层面统一为 fused 指纹（`artifact_id` / `data_fingerprint` / `data_version_hash` 同源），payload 仍留两个同值字段、字段名去重未做（不影响语义）；Q37 = 由"值同源"替代 ctx 注入，纯函数与六处消费者全不动（避开 Q40 坏处④）；Q39 = `provenance` 由 mode 派生已落地，`drop_st`/`universe` 进声明且另派生过滤口径指纹参与重放校验（补批已闭合，见上段）；数据指纹仍不含过滤口径，两层分工明确。

**本批新发现**：① 多进程并发写测试用相同 `batch_id` 会让 `AtomicFileCommitter.stage()` 的 staging 目录冲突（`atomic_replace.py:134-136`），测到的是 staging 踩踏而非目标分区 rename 竞态——已修测试构造；② 全量 pytest 因 C 盘仅剩 10MB 导致默认临时目录 fixture 批量 error，改用 D 盘 `TMPDIR` + `--basetemp` 后全绿，属环境约束而非代码回归。

> 状态：**§9.1-§9.5 规格已全部实施（§9.8），§9.6 三处冲突 Q36/Q37/Q38/Q39 均已收敛，§9.7 顶层 run 身份与 §9.8 主链路均已落地；Q46 补批删除 manifest_v2，Q49 补批闭合断点续跑两缺口（RunCheckpoint.resume + 生产入口接线）**。相关决策：Q6-Q11/Q14-Q40/Q45/Q46/Q49（台账）、`docs/data_research_decoupling_design.md` §11-§12。基线 1391。产物层与 manifest_v2 均已删，Q15/Q16 的产物锚点由窗口内 fused 指纹取代；过滤口径由独立指纹承载并在重放时校验；生产侧 `data_version_hash` 已移除，Q45 同名不同义消解；run 级恢复点已落事件流并可跨进程续跑。
