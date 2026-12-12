# quant_ingest 收敛设计评审稿

> 状态：**方案稿（未实施）**，供第三方评审。对应讨论台账 Q10（`docs/discussion_ledger.md`）。
> 用户诉求原文：「为什么 quant_ingest 要做这么复杂？我们只需要多个数据源按照可信度和数据丰富度来填充最终需要的 fused 表，quant_swarm 的数据来源就是 fused 表」。
> 本稿从白板前提出发，给出目标态、删除清单、待评审的关键张力与候选方案。所有"现状"均标代码出处，评审人可逐条核验。

## 0. 一句话主张与评审请求

**主张**：quant_ingest 应只保留"把外部数据按可信度/丰富度填进 fused 单表"的能力；quant_swarm 只读 fused 单表。围绕产物快照、目录回收、双态门控的那套治理层应移出 quant_ingest，或按第 5 节三方案之一重新安置。

**请求评审人回答的三件事**：
1. 第 5 节的张力（重放核验依赖产物层，与"删除产物层"直接冲突）该如何取舍？我倾向方案 B，请评审。
2. 第 4 节删除清单里，哪些是"真冗余"、哪些其实是"被 Q14/Q15/Q16 暗中使用"的伪冗余？
3. 第 6 节的 `load_fused_panel` 薄适配接口是否足够，还是需要保留最小产物身份层？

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
| `panel_artifact.py` | `build_panel_artifact`：多源 left join → 网格补全 → ST/股票池过滤 → 物化产物（`:24-101`） | 仅 `run_research.py` + 测试 |
| `manifest_v2.py` | 整表内容 hash `compute_version_hash_v2`（`:158-195`） | 被 `artifact_store.py` 用于 version 派生 |
| `catalog.py` | ArtifactCatalog 保留/回收，探索态产物过期回收（`:143-204`） | 仅测试直接验证；无生产写路径 |
| `atomic_replace.py` / `file_lock.py` | 文件锁 + 原子提交，用于 parquet 分区/artifact 跨进程串行化 | 被 `artifact_store.write`、`parquet_source.append_partitioned` 调用 |
| 双态门控 / 回收 | `Provenance.EXPLORATORY/PUBLISHED` 在产物上打标，`assert_formal` 拒探索态进基线/晋升 | 见第 5 节：门控本身在研究侧 `core/research_mode.py`，**不在 quant_ingest** |

**关键事实（已核查）**：生产侧代码里 import 产物层的只有 `scripts/run_research.py`；其余引用全部在测试。也就是说，B 类目前的服务对象是一条"fused → 物化产物 → Panel"的路径，而这条路径正是用户主张要去掉的中间层。

## 3. 目标架构

```
外部数据源 ──填──> fused 单表(append-only) ──只读薄适配──> Panel ──> quant_swarm 因子挖掘
                        │
                        └─ 数据口径变更 → events.db 显式事件(Q9/Q11)
```

- **fused → Panel 薄适配**：新增 `load_fused_panel(root, version_hash=None) -> Panel`（或等价接口），只做：读 fused parquet → 转成 Panel 矩阵 → 填 `artifact_id` / `provenance`。不写盘、不做 join、不做过滤（这些已在 fused 构建时完成）。
- **数据变更事件**：口径变更（改历史分区）时显式发 `DATA_VERSION_CHANGED` 到 `events.db`（Q9 落点已定、事件名/字段未定）；正常每日新增（`append_partitioned`）不发。判据见 Q11：绑"是否改写历史分区"，不绑整表 hash（否则每日增量误报，Q8 已证）。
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

## 5. 核心张力（本次评审的重点）

这里存在一个真实冲突，必须正面裁决，不能假装没有：

- **Q7（用户决策）**：口径变更后旧结果不需复现，只需知道"数据变更、无法复现"。→ 支持删除产物快照层。
- **Q14/Q15/Q16（刚落地）**：重放核验靠产物的 `artifact_id`（由 content_hash 派生）；Q15 让 `BACKTESTED.data_version_hash` 从 `artifact_id` 派生；Q16 让历史窗口进 `caliber → version`。→ 这些**都依赖产物层存在**。
- **Q17（本轮确认）**：随手试的好结果不算正式统计——这依赖研究侧双态门控，而门控读的是 `panel.provenance`，由产物层打标。→ 删产物层后，这个标记的载体没了。

三个候选方案：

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
    start_date: str | None = None,
    end_date: str | None = None,
    version_hash: str | None = None,   # 校验用：当前 fused 是否等于实验声明版本
    mode: ResearchMode = ResearchMode.FORMAL,  # provenance 由运行参数承担(Q17)
) -> Panel:
    """读 fused parquet → Panel。不写盘、不 join、不过滤。
    version_hash 只校验、不用于取回老数据(Q6/Q7)。"""
```

评审点：`artifact_id` 到底由产物层写（方案 B）还是由 fused 分区 hash 派生（方案 A/C）？这决定 `Panel.artifact_id` 字段的填充方。

## 7. 明确不做（无论哪个方案）

- fused 仍是唯一真相源；不恢复"六源不可变可溯源"旧纪律（用户 2026-11-29 已废）。
- 不维护历史快照以复现旧结果（Q7）——"不可复现"用事件标记，不用快照兜底。
- 不把外部数据溯源责任揽进项目（用户决策：溯源责任在用户）。
- 多进程写入安全保留（`file_lock` / `atomic_replace` 的分区提交部分不动）。

## 8. 评审输出要求

请第三方逐条给出：方案选择（A/B/C 或别的）、删除清单的修正、接口草案的修正、以及"哪些现有测试应保留/改写/删除"。评审结论回填 Q10 后再决定是否动手实现——本阶段不改代码。

---

> 状态：方案稿（待第三方评审）。相关决策：Q6/Q7/Q8/Q14/Q15/Q16/Q17（台账）、`docs/data_research_decoupling_design.md` §11-§12。基线 1369。
