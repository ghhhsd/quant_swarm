# 数据接入与因子研究彻底解耦（设计稿）

> 状态：阶段 1 已落地（中立包 + 产物物化 + 研究侧改造 + §6 断言全绿）；
> 阶段 2 已落地（生产侧迁出为 `quant_ingest`，§10 断言 B1–B8 全绿）；
> 阶段 3 已落地（§11 探索态双态门控 + N 计数守卫 + 产物 catalog 与回收，断言 C1–C12 全绿）。
> 实施顺序固定为「设计 → 可失败断言 → 代码」。
> 关联：`docs/greenfield_architecture_layers.md` §A1（v1 提出解耦）、
> `docs/greenfield_architecture_layers_v2.md` §3 分歧 3（口径进主键）、
> `docs/event_log_convergence_plan.md`（组合根显式注入纪律）。

## 0. 结论与全局判据

**边界定在「不可变、已对齐、自描述的数据产物（artifact）」上**，而不是定在某个类、
某层目录或某个 source_id 字符串上。研究侧只依赖一个中立包 `quant_panel`
（契约 / Panel / Artifact 元数据 / 只读 Reader 抽象）；生产侧实现产物写入与读取；
组合根（scripts / `__main__` / 测试 fixture）是唯一同时接触两侧的地方，负责构造
Reader 并显式注入。研究侧**必须钉版本**，不提供 `latest`——只要还读一个会被 ETL
改写的指针，解耦就又漏回去。

全局判据（每条都必须有可失败断言，见 §6）：

1. 研究侧模块 import 生产侧包即失败；
2. `quant_panel` 对 `quant_swarm` 零依赖；
3. 生产侧不得 import 研究侧；
4. 产物 write-once，同版本重复写即失败；未钉版本打开即失败；
5. 研究入口不接受数据源字符串/落盘布局，只接受 Panel；
6. 探索态产物不得计入 N、不得进基线、不得晋升；
7. 研究侧拿到的对象不暴露路径、源身份、join 能力。

## 1. 现状耦合点（证据）

| 耦合点 | 位置 | 性质 |
|---|---|---|
| 研究侧桥接层知道物理布局、路径、写入侧管线 | `orchestration/data_loading.py`：`DataLayout`、`layout.source_parquet_dir()`、`IngestPipeline`（写入侧类拿来读）、硬编码 `("parquet","st_intervals_ftshare","data.parquet")` | 研究侧依赖 ETL 内部结构 |
| 研究侧执行 ETL 职责 | 同上：`MultiSourceAligner` 多源 join、`MultiIndexManager` 网格补全、`filter_universe` 幸存者/ST 过滤、版本指纹计算 | 职责错位 |
| 研究入口自己造数据 | `orchestration/run_min_kernel.py`：`data_source="synthetic"` 内置 `SyntheticDataGenerator` + `PanelBuilder` pivot | 研究侧持有生产侧实现 |
| 研究入口知道落盘布局 | 同上：`layout` / `base_source_id` 参数、`DataLayout` import | 接口泄漏 |
| 研究侧依赖生产侧包 | `core/backtest/panel.py`、`core/dsl/{compat,dsl_checker,functions}.py`、`core/executor/{env,metrics}.py`、`main_tier/l1_favor/facts.py`、`main_tier/l6_skillstore/content_hash.py` 均 `from quant_swarm.core.data import ...` | 包级依赖方向错误 |
| 抓取实现与契约同包导出 | `core/data/__init__.py` 同时导出 wudao/tencent/ftshare/zhitu/baostock/eastmoney 与契约/对齐/落盘 | 研究侧 import 即拖入抓取实现 |
| 源身份靠字符串对齐 | `FUSED_SOURCE_ID = "fused"`、ST 路径常量 | 隐式契约 |

## 2. 三包结构与依赖方向

```
                quant_panel（中立，零 quant_swarm 依赖，可独立发包）
                   ↑                              ↑
        生产侧（ingestion）                  研究侧（research）
  core/data/**（阶段 2 迁出为 quant_ingest）   orchestration / candidate_tier /
  抓取源 · 落盘布局 · 导入管线 · 对齐 ·        main_tier / ablation /
  网格 · universe/ST 过滤 · 合成数据 producer   core.backtest / core.dsl /
                                               core.executor / core.features / core.stats
                   ↑                              ↑
                   └──────── 组合根（scripts / __main__ / 测试 fixture）────────┘
                        构造 Writer/Reader 并显式注入；唯一允许同时接触两侧的位置
```

- 生产侧不得 import 研究侧；研究侧不得 import 生产侧；两侧都只 import `quant_panel`。
- 研究侧拿到的是 `PanelReader` 抽象与 `Panel` 值对象，**不是**生产侧实体类。
- 与事件日志白纸化一致的纪律：不隐式回退、不静默造对象、缺注入即 `TypeError`。

> 说明：这里的 Reader 抽象**不是**迁移缝。它是两个独立包之间唯一的接口，且研究侧
> 只能拿到只读能力（无路径、无源、无 join），不存在「可绕过 / 可静默降级」的路径。

## 3. 中立包 `quant_panel` 的内容

| 模块 | 内容 | 来源 |
|---|---|---|
| `contract.py` | `FieldSpec` / `CaliberField` / `DataContract`（`primary_key()` 含口径、`content_hash()` 含口径）/ `DEFAULT_DATA_CONTRACT` / `get_field_types` / 缺失策略常量 | 从 `core/data/contract.py` 迁出 |
| `panel.py` | `Panel`：fields / dates / assets / contract_hash / artifact_id / tradable_mask / industry；`get()` / `shape()` / `slice()` | 从 `core/backtest/panel.py` 的 `PanelData` 迁出 |
| `artifact.py` | `ArtifactId`、`DataArtifact` 元数据、`QualityManifest`、`Provenance`（published / exploratory） | 新增 |
| `reader.py` | `PanelReader` 抽象（`open` / `list_versions`）、错误类型 | 新增 |

不含任何 IO 实现、任何数据源、任何落盘布局。`PanelBuilder`（long→wide pivot）
**不进中立包**：pivot 是数据整形，属生产侧。

### 3.1 `PanelReader` 抽象

```python
class PanelReader(ABC):
    @abstractmethod
    def open(self, name: str, version: str, *,
             columns: Optional[Sequence[str]] = None,
             start_date: Optional[str] = None,
             end_date: Optional[str] = None) -> Panel: ...

    @abstractmethod
    def list_versions(self, name: str) -> Tuple[str, ...]: ...
```

- `version` 是必填位置参数：**没有 `latest`、没有默认值**，未钉版本即 `TypeError`。
- 只提供列投影与日期范围；**不提供** join、过滤口径、按 PIT 过滤、读路径、读源。
- 返回 `Panel` 不含 path / source_id / 布局字段。

### 3.2 产物元数据

```python
@dataclass(frozen=True)
class DataArtifact:
    name: str                 # 逻辑名（如 "equity_daily_panel"）
    version: str              # 由身份派生，不可手写
    caliber: Tuple[Tuple[str, str], ...]   # 口径集合（adjust_mode/source_id/pit_date/coverage…）
    contract_hash: str
    content_hash: str         # 面板内容级哈希
    builder_version: str      # 生产侧构建器版本
    n_rows: int
    n_dates: int
    n_assets: int
    date_range: Tuple[str, str]
    pit_columns: Tuple[str, ...]          # 知识时间戳列（announce_date / pit_date）
    provenance: Provenance               # published / exploratory
    quality: QualityManifest             # 覆盖率 / 缺失率 / 已知永久缺口
```

身份 = `(name, caliber, content_hash, builder_version)`；`version` 由身份派生，
因此**口径变更必然产生新版本**，不存在「同版本内容不同」。

## 4. 产物规则

1. **write-once**：同 `(name, version)` 重复写入抛 `ArtifactImmutable`；产物目录
   `artifacts/<name>/<version>/` 落盘后不再改写。
2. **交付形态**：已多源 join、已补网格、已做幸存者/ST 过滤、已按契约对齐的
   分析就绪面板；存储用 long parquet，pivot 由生产侧 Reader 完成。
3. **PIT by construction**：知识时间戳（`announce_date` / `pit_date`）是一等列，
   前视偏差在生产侧消除；Reader 不提供「按 PIT 过滤」语义，研究侧无法自行修补
   或破坏 PIT。
4. **质量随产物交付**：字段覆盖率、缺失率、已知永久缺口（如 `ev_ebitda` 等）写进
   `QualityManifest`；研究侧只消费声明，不自行校验数据源。
5. **溯源边界**：沿用既有决策（2026-11-29）——外部数据溯源由用户负责，产物即真相。
6. **口径切换**：切换口径 = 新产物 + 新 `experiment_id` + 切评分段（锚点纪律），
   不是原地改写，也不是「当前激活视图」。

## 5. 研究侧规则

- 研究入口（`run_min_kernel` / `run_shadow` / `run_ablation` / `run_full`）只接受
  `panel: Panel`；删除 `data_source` / `layout` / `base_source_id` / `n_days` /
  `n_assets` 等「数据从哪来」参数。
- 研究侧禁止：跨源 join、ST/universe 过滤、选口径、读路径、pivot、import 生产侧。
- **可交易性掩码归研究侧**：`tradable_mask` 是撮合假设（涨跌停/停牌/一字板），
  不是数据事实；产物不固化它，由研究侧 `ensure_tradable_mask` 按当前撮合假设
  幂等推导——换撮合假设不需要重算产物，也不会让同一产物在不同假设下被误认为同源。
- 合成数据是**生产侧的一种 producer**，由组合根产出产物后注入；研究入口不再内置
  合成数据生成。
- 探索通道：临时 join / 试新字段必须标 `provenance=exploratory`，不得计入 N、
  不得进基线、不得晋升（复用 `run_mode` / `assert_execution_countable` 思路）。
  要进正式研究，走「提需求 → 生产侧产出新产物」。

## 6. 可失败断言清单（测试先行，必须先红）

| # | 断言 | 负向对照 |
|---|---|---|
| A1 | 研究侧模块不得 import `quant_swarm.core.data`（AST 扫描全仓研究侧目录） | 构造一个 import 生产侧的假研究模块，必须被检出 |
| A2 | `quant_panel` 不得 import `quant_swarm`（零依赖） | 在 `quant_panel` 假模块里 import `quant_swarm`，必须被检出 |
| A3 | 生产侧模块不得 import 研究侧包 | 同上反向 |
| A4 | 产物 write-once：同 `(name, version)` 二次写入抛 `ArtifactImmutable` | 不抛即失败 |
| A5 | 未钉版本打开即失败（`open` 无 version 默认值；Reader 实现拒绝空版本） | 省略 version 必须 `TypeError` |
| A6 | 研究入口签名不含数据源字符串/布局参数（`inspect.signature` 断言） | 出现 `data_source` / `layout` / `base_source_id` 即失败 |
| A7 | `Panel` / `PanelReader` 返回对象不暴露 path / source_id / join 能力 | 出现这些属性即失败 |
| A8 | 探索态产物不得计入 N（研究侧计数守卫拒绝 exploratory） | 传入探索态产物必须被拒 |
| A9 | Reader 产出的 `Panel.contract_hash` 与产物元数据一致；口径变更 → 版本变更 | 改口径复用旧版本必须失败 |

## 7. 迁移映射

| 现有组件 | 归属 | 处置 |
|---|---|---|
| `core/data/contract.py` | `quant_panel.contract` | 阶段 1 留薄 shim；**阶段 2 删除 shim**，生产侧直接 import `quant_panel` |
| `core/backtest/panel.py` 的 `PanelData` | `quant_panel.panel.Panel` | 迁出；原文件留薄 shim（研究侧内部别名，阶段 2 不动） |
| `PanelBuilder`（pivot） | 生产侧 | 从 `core/backtest/` 移到生产侧，研究侧不再持有 |
| `core/data/{*_source,ingest,layout,aligner,index_manager,universe_source,parquet_source,manifest,dtype_contract,registry,version,synthetic}` | 生产侧 | 阶段 2 物理迁出为 `quant_ingest`，`quant_swarm.core.data` 整包删除 |
| `core/storage/{manifest_v2,atomic_replace}` | 生产侧 | 阶段 2 迁入 `quant_ingest`；`core/storage/__init__` 去掉其导出 |
| `orchestration/data_loading.py` | 生产侧 + 研究侧薄封装 | 已删除：产物构建（join/网格/过滤/指纹/质量）落到 `core/data/panel_artifact.py` + `core/data/artifact_store.py`；研究侧只经注入的 Reader 拿 Panel |
| `run_min_kernel` / `run_shadow` / `run_ablation` / `run_full` | 研究侧 | 已改：只接受 `panel`（`assert_countable` + `ensure_tradable_mask`）；数据获取移到组合根 |
| `scripts/*` | 组合根 | 构造 Writer/Reader 并注入；新增 `scripts/run_research.py` |

## 8. 实施阶段

- **阶段 1（已完成）**：`quant_panel` 中立包（契约 + Panel + Artifact + Reader 抽象）
  → 生产侧产物写入/读取实现（含现有 join/网格/ST 过滤/指纹逻辑迁入）→ 研究侧入口
  与数据加载改造为「只认 Panel / 只用注入的 Reader」→ §6 断言全绿 → 全量回归零回归。
- **阶段 2（已完成，见 §10）**：生产侧物理迁出为独立包 `quant_ingest`，
  `quant_swarm.core.data` 彻底删除、全量改 import；数据侧事件名与事件日志
  依赖一并切断；`core/storage` 去掉 manifest_v2 / atomic_replace 导出。
- **阶段 3（已落地，见 §11）**：探索态 provenance 接入双态门控与 N 计数守卫；
  产物 catalog 与保留/回收策略。

## 9. 代价与明确不做

代价（架构上要认的账）：

- 每个口径组合一份物化面板：存储上升、口径变更要重算；
- 研究敏捷性下降：新字段必须走生产侧产出新产物；
- 需要产物目录与保留策略。

明确不做：

- 不做研究侧 SQL / 任意查询层（会重新耦合物理 schema）；
- 不做 `latest` / 「当前激活视图」作为研究入口；
- 不做隐式回退（产物缺失、口径不符、版本未钉一律硬失败）；
- 不做研究侧对生产侧的兼容 shim（研究侧必须直接 import `quant_panel`）。

## 10. 阶段 2：生产侧物理迁出为 `quant_ingest`

> 状态：已落地（断言 B1–B8 全绿，全量 1277 passed / 7 skipped / 0 failed）。

阶段 1 的产物边界不变；阶段 2 只搬「生产侧代码的家」，并把生产侧对
`quant_swarm` 的最后 4 类依赖（事件日志具体类 / 事件名常量 / `manifest_v2` /
`atomic_replace`）一次性切断。阶段 1 已取证：生产侧对 `quant_swarm` 的 import
**只有**这 4 类，且 `quant_swarm.core.data` 的引用面是 127 个测试 + 47 个脚本 +
**0** 个其他生产/研究模块——即迁出不会牵动研究侧一行代码。

### 10.1 用户决策（2026-12-12）

| 决策点 | 结论 |
|---|---|
| 迁出后 `quant_swarm.core.data` 怎么处理 | **彻底删除、全量改 import**，不留 shim / 别名 / 转发层 |
| 数据侧事件名常量放哪 | **`quant_ingest` 自带 `events.py` + `ALL_EVENTS`**；`quant_swarm` 不 import `quant_ingest` |

### 10.2 包结构与依赖方向

```
src/quant_panel/    中立（零 quant_swarm 依赖）
src/quant_ingest/   生产侧（零 quant_swarm 依赖；只依赖 quant_panel + polars/numpy/scipy）
src/quant_swarm/    研究侧 + 组合根（tests / scripts）
```

- `quant_ingest` 自带 `pyproject.toml` + `README.md`（镜像 `quant_stats` /
  `quant_panel`）：`pip wheel ./src/quant_ingest` 可脱离主项目构建，依赖清单只有
  `quant-panel` / `polars` / `numpy` / `scipy`（`manifest_v2` 的运行时指纹用 scipy）。
  **现状修订（Q46，2026-12-13）**：`manifest_v2` 已删除、scipy 唯一消费者消失，
  独立包依赖清单现为 `quant-panel` / `polars` / `numpy`。
- 依赖方向：`quant_ingest → quant_panel`、`quant_swarm → quant_panel`；
  **两个方向都不存在** `quant_swarm ↔ quant_ingest` 的 import。同时接触两侧的只有
  组合根（scripts 与 tests），它们负责构造 `EventSink` 实现并显式注入。
- 研究侧不得 import `quant_ingest`（A1 的生产侧包名随之改为 `quant_ingest`）。

### 10.3 迁入清单

| 来源 | 去向 | 处置 |
|---|---|---|
| `core/data/**` 25 个模块 | `quant_ingest/<同名>.py` | `git mv` 保历史；模块内 import 改 `quant_ingest.*` |
| `core/data/contract.py`（薄 shim） | 删除 | 生产侧直接 `from quant_panel import ...`，不留 shim |
| `core/data/compat.py`（零引用者） | 删除 | 死代码 |
| `core/storage/manifest_v2.py` | `quant_ingest/manifest_v2.py` | 当时消费者只有 core/data + 测试；**Q46（2026-12-13）已物理删除** |
| `core/storage/atomic_replace.py` | `quant_ingest/atomic_replace.py` | 事件依赖改 `quant_ingest.events` + `EventSink` |
| 新增 `quant_ingest/events.py` | 数据侧事件名常量 + `ALL_EVENTS` | 从 `quant_swarm.core.events` 迁出，**原常量删除** |
| 新增 `quant_ingest/event_sink.py` | `EventSink` Protocol | 见 §10.5 |
| `quant_swarm.core.storage.__init__` | 去掉 manifest_v2 / atomic_replace 导出 | 其余 6 模块（tier_contract / segment_log / retention / holdout_isolation / backup / observability）原地不动 |
| 127 个测试文件 + 47 个脚本 | import 改 `quant_ingest` | 组合根，显式注入 `SqliteEventLog` |
| `tests/core/test_manifest_v2.py`、`tests/core/test_two_phase_commit.py`、`tests/core/storage/test_atomic_replace.py` | import 改 `quant_ingest` | 原语测试随模块迁出 |

### 10.4 事件名真相源一分为二

- 数据侧常量（`DATA_*` / `INGEST_COMPLETED` / `APPEND_NOOP` / `ARTIFACT_*` /
  `MULTI_SOURCE_ALIGNED` / `INDEX_STANDARDIZED` / 各源 `*_FETCHED` / `UNIVERSE_*` /
  `INDUSTRY_FETCHED` / `DIVIDEND_FETCHED` / `WUDAO_*` / `TWO_PHASE_COMMIT_*`）全部迁入
  `quant_ingest/events.py`，由该模块自收集出 `ALL_EVENTS`。
- `quant_swarm.core.events` 只保留研究/流程侧事件名，且**不 import `quant_ingest`**
  （否则依赖方向倒挂）。
- 守护测试 `test_event_name_registry.py` 扩展为**分别扫描两个包**：
  `src/quant_swarm`（排除 tests）的 `append("字面量")` ⊆ `quant_swarm.core.events.ALL_EVENTS`；
  `src/quant_ingest` 的 ⊆ `quant_ingest.events.ALL_EVENTS`；负向对照保留。
- 已核实：`SqliteEventLog.append` 不校验事件名，因此注入的数据侧事件名可直接落库；
  两类事件在同一事件流共存，回放/查询按事件名过滤，不需要统一注册表。

### 10.5 `EventSink`：跨包唯一接口，不是迁移缝

```python
@runtime_checkable
class EventSink(Protocol):
    def append(self, event_type: str, payload: dict) -> Any: ...
    def query(self, event_type: str) -> Iterable[Any]: ...
```

- 结构化类型（Protocol）：不继承、不适配、不包装。`SqliteEventLog` 天然满足，
  生产侧**不知道**它的存在，也不 import 它。
- `query` 只为 `BatchCommitLog.get_committed_batches` 的批次提交对账而存在；
  返回对象只需 `.payload`。
- **无默认、无全局、缺注入即 `TypeError`**：所有 `event_log` 参数保持无默认值
  （现状已满足，断言 B7 固化），包内不提供 `NullSink` 之类的静默兜底。
- 为什么这不是「迁移缝」：缝的定义是「可绕过 / 可静默降级 / 旧实现仍可达」。
  `EventSink` 只声明两个方法，不带默认实现、不带回退、不导出任何 `quant_swarm`
  类型，研究侧拿不到它（研究侧不 import `quant_ingest`）。与已删除的
  `core/event_log/protocol.py` 的区别：那个 protocol 是主项目内部为「白纸化」设的
  过渡抽象（当时已有具体实现可绕过），本协议是两个独立包之间**唯一且必需**的接口，
  生产侧对事件日志的全部需求就是这两个方法。

### 10.6 明确删除（不留缝）

- `quant_swarm.core.data` 整包删除：import 必须 `ImportError`（B3）。
- 不留 `core/data/__init__.py` 转发层、不留 `sys.modules` 别名、不留兼容 re-export。
- `quant_swarm.core.storage` 不再导出 `ManifestBuilderV2` / `DataManifestV2` /
  `RuntimeFingerprint` / `capture_runtime_fingerprint` / `compute_version_hash_v2` /
  `AtomicFileCommitter` / `TwoPhaseCommitter` / `StagingContext` / `CommitMarker` /
  `FileManifest`。

### 10.7 阶段 2 可失败断言（测试先行，必须先红）

| # | 断言 | 负向对照 |
|---|---|---|
| B1 | `quant_ingest` 源码零 `quant_swarm` import（AST 扫描全包） | 假模块 import `quant_swarm` 必须被检出 |
| B2 | 子进程 meta_path 屏蔽 `quant_swarm` 后，`quant_ingest` 仍可 import 并跑关键路径（合成数据 → 产物写入 → 钉版本打开，注入自带的 stub sink） | blocker 自验证：屏蔽后 `import quant_swarm` 必须失败 |
| B3 | `quant_swarm.core.data` 不再存在（import 必须 `ImportError`） | 存在即失败 |
| B4 | 研究侧（`src/quant_swarm` 除 tests）不得 import `quant_ingest` | 假研究模块 import `quant_ingest` 必须被检出 |
| B5 | `quant_ingest` 的 `append("字面量")` 必须登记在 `quant_ingest.events.ALL_EVENTS`；`quant_swarm` 侧仍受原守护 | 扫描器必须能从 tests 抓到未登记字面量 |
| B6 | `quant_ingest` 自带 `pyproject.toml` + `README.md`，依赖清单不含 `quant-swarm`，模块清单完整 | — |
| B7 | 缺事件日志注入即 `TypeError`：生产侧公开构造签名里 `event_log` 无默认值，且包内无全局 sink | 带默认值的假签名必须被检出 |
| B8 | 组合根端到端：注入 `SqliteEventLog` → `build_panel_artifact` → `store.open(钉版本)` → `run_min_kernel(panel)` 全链路可用 | — |

阶段 1 的 A1/A3 随之把生产侧包名/目录改为 `quant_ingest` / `src/quant_ingest`，并新增
「生产侧目录必须存在」的断言，防止扫描空目录导致假绿。

### 10.8 代价与明确不做

代价（要认的账）：

- 一次性改动面大（127 测试 + 47 脚本的 import），回归风险集中在 import 路径；
- 事件名真相源一分为二，回放/审计需要同时知道两个注册表；
- `quant_ingest` 需要自己的版本号与发包纪律（与 `quant_panel` / `quant_stats` 一致）。

明确不做：

- 不留 `quant_swarm.core.data` shim / 别名 / 兼容 re-export；
- 不让 `quant_swarm` import `quant_ingest`（依赖方向不倒挂）；
- 不把 `quant_panel` 的契约复制一份进 `quant_ingest`（生产侧直接依赖中立包）；
- 不为 `EventSink` 提供默认实现、全局单例或 `NullSink`（缺注入必须硬失败）。

## 11. 阶段 3：探索态双态门控 + N 计数守卫 + 产物 catalog 与回收

> 状态：已落地（断言 C1–C12 全绿，全量 1292 passed / 7 skipped / 0 failed）。

阶段 1/2 划定了「产物即接口」的边界与两个包的家；阶段 3 补上判据 6
（探索态不得计入 N / 进基线 / 晋升）与 §9 认下的账（需要产物目录与保留策略）。

### 11.1 现状缺口（证据）

| 缺口 | 证据 | 后果 |
|---|---|---|
| 探索通道不存在 | 四个研究入口一律 `assert_countable(panel)`，探索态面板整体被拒 | §5 要求的「可跑但不计数」无路可走，研究侧只能绕过产物边界自造数据 |
| trial mode 是自由字符串且默认计入 N | `SearchBatchCounter.record(mode: str = "production")`，`counted = mode == "production"` | 拼错（`"prodution"`）静默不计入 N；忘记传 mode 则默认计入 N |
| 探索态与基线 / 晋升无连接 | `run_ablation` 无条件构建 `FalsifiableBaseline` 并跑 `PromotionProtocol` | 探索态结果可进基线、可晋升 |
| 产物无 catalog / 无回收 | 产物落盘后只有 `list_versions`；无 provenance 过滤、无体积 / 时间、无保留策略；`core/storage/retention.py` 按 mtime 代理且 `quant_ingest` 不得 import 它 | 探索态产物无限堆积；已发布产物无保护；删除无审计 |
| 探索态可与正式态共享版本号 | 版本身份 `(name, caliber, content_hash, builder_version)` 不含 provenance | 「同版本不同 provenance」不可区分，探索态转正无结构边界 |

### 11.2 双态研究模式（中立包）

`quant_panel/research_mode.py`：

- `ResearchMode`：`FORMAL` / `EXPLORATORY` 两态，无第三态、无「自动」；
  必须是枚举，裸字符串即 `ResearchModeViolation`。
- `ResearchRun`：冻结声明（`mode` + `note`），`fingerprint()` 进事件与锚点
  （中立包内用 hashlib / json，不 import `quant_swarm`）。
- `assert_mode_consistent(mode, panel)`：声明与产物必须自洽，规则**不对称**——
  - `panel.artifact_id` 为空 → `AnonymousPanelError`（任何通道都不得进入：边界不可绕过）；
  - `FORMAL` + `provenance != PUBLISHED` → `ExploratoryArtifactError`
    （探索态产物不得进正式研究）；
  - `EXPLORATORY` → 放行（无论 provenance），但结果不得计入 N / 进基线 / 晋升。
  - 不对称的理由：FORMAL 是可计数方向，必须严格；EXPLORATORY 是安全方向
    （不可计数），用已发布产物做探索只是降级使用，不污染 N。
- `assert_countable(panel)` 语义不变，仍是 FORMAL 路径的计数门。

新增错误（`quant_panel/errors.py`）：`ResearchModeViolation`、`AnonymousPanelError`。

### 11.3 研究入口与 N 计数守卫

- 四个入口新增**必填 keyword-only** `mode: ResearchMode`（无默认值，缺省即 `TypeError`）：
  - `run_min_kernel`：FORMAL → `assert_countable`；EXPLORATORY → 放行，
    但把它构造的 `GovernanceLayer` 绑定为探索态。
  - `run_shadow`：探索态放行（只观察，不产基线、不晋升）。
  - `run_ablation` / `run_full`：探索态**硬拒**——消融产出可证伪基线与晋升决策，
    探索态不得执行。
- 研究侧 `core/research_mode.py`：`trial_mode_for(mode)` 派生 trial mode
  （FORMAL → `production`，EXPLORATORY → `exploratory`），调用方不手写；
  `assert_formal(mode, what)` 供基线 / 晋升入口使用。
- `SearchBatchCounter.record`：`mode` 必须 ∈ `TRIAL_MODES`
  （`production` / `acceptance` / `stub` / `exploratory`），否则 `UnknownTrialModeError`
  ——堵住「拼错 → 静默不计入 N」。
- `GovernanceLayer(..., research_mode=None)`：绑定后 `record_trial` 的 mode 由绑定派生；
  调用方显式传与之冲突的 mode → `ResearchModeViolation`（不静默覆盖）。
  未绑定（LLM 编排路径）行为不变。

### 11.4 provenance 进版本身份

`derive_version(name, caliber, content_hash, builder_version, provenance)`：
provenance 进哈希。探索态与正式态**不可能共享版本号**；探索态产物无法原地转正
——要转正只能由生产侧重新产出正式产物（§5「提需求 → 生产侧产出新产物」）。

### 11.5 产物 catalog 与保留 / 回收（生产侧）

`quant_ingest/catalog.py`：

- `CatalogEntry`：`name` / `version` / `provenance` / `caliber` / `contract_hash` /
  `content_hash` / `builder_version` / 规模 / `size_bytes` / `created_at`。
- `ArtifactCatalog(layout, *, event_log)`：`scan()` / `entries(name)` /
  `get(name, version)`（缺失即 `ArtifactNotFound`）/
  `plan_reclaim(policy, pinned=(), now=None)` / `apply(plan, dry_run=True)`。
  缺 `event_log` 注入即 `TypeError`。
- `ArtifactRetentionPolicy(exploratory_days=30)`。

回收规则：

1. 只有**探索态**且 `created_at` 超过 `exploratory_days` 的产物进计划；
   **已发布产物永不进自动回收计划**（正式结果的可复现性不能被 GC 破坏）。
2. `pinned` 中的 `(name, version)` 即使探索态也硬拒（`ArtifactPinned`）。
3. `created_at` 缺失（历史产物）→ 不进计划（宁可不删，不猜时间）。
4. `dry_run=True` 是默认：只报告，不删、不写事件；`dry_run=False` 才删目录并写
   `ARTIFACT_RETIRED`（含 name / version / provenance / reason / policy_days / age_days）。
5. 回收后 `store.open` → `ArtifactNotFound`：不做 tombstone、不做软删除、不留回退路径。
6. catalog / 回收零 `quant_swarm` 依赖（延续 B1）；新事件名登记在 `quant_ingest.events`
   （延续 B5）；与主项目 `core/storage/retention.py`（L0/L1/L2 tier 策略）互不引用。

### 11.6 阶段 3 可失败断言（测试先行，必须先红）

| # | 断言 | 负向对照 |
|---|---|---|
| C1 | 四个研究入口 `mode` 为必填 keyword-only（无默认，省略即 `TypeError`） | 传裸字符串必须被拒 |
| C2 | FORMAL + 探索态面板 → `ExploratoryArtifactError` | EXPLORATORY + 探索态面板可跑通 |
| C3 | 无产物身份面板在两种模式下都硬拒（`AnonymousPanelError`） | — |
| C4 | 探索态运行的 trial 不计入 N（绑定派生 mode，`counted_in_n=False`、`get_n()==0`） | FORMAL 运行计入 N |
| C5 | 绑定探索态的治理层上显式传 `mode="production"` → `ResearchModeViolation`（不静默覆盖） | — |
| C6 | 未知 trial mode 字符串 → `UnknownTrialModeError` | — |
| C7 | 探索态不得建基线 / 晋升：`run_ablation` / `run_full` 探索态硬拒 | FORMAL 可跑 |
| C8 | provenance 进版本身份：同内容不同 provenance → 版本不同；探索态不可原地转正 | — |
| C9 | catalog 枚举全部产物（provenance / 口径 / 规模 / 字节 / 创建时间），可按 provenance 区分 | 不存在的名字返回空 |
| C10 | 回收计划只含超期探索态；已发布永不进计划；pinned 硬拒；缺 `created_at` 不进计划 | — |
| C11 | `dry_run` 默认不删不写事件；真删写 `ARTIFACT_RETIRED`；回收后 `open` → `ArtifactNotFound` | — |
| C12 | catalog / 回收零 `quant_swarm` 依赖 + 新事件名已登记 + 缺 `event_log` 注入即 `TypeError` | — |

### 11.7 代价与明确不做

代价：

- 入口新增必填参数（测试 / 脚本 / 内部调用全部要改）；
- 版本号字符串变化（provenance 进身份），已落盘产物仍按其记录的版本可打开；
- 历史产物缺 `created_at` → 不可回收（保守方向）。

明确不做：

- 不做探索态产物自动转正；
- 不做已发布产物的自动回收；
- 不做研究侧 catalog（研究侧不 import `quant_ingest`，选版本由组合根完成）；
- 不做 tombstone / 软删除 / 「回收后仍可读」的回退。

---

## 12. 阶段 4：多进程写入数据链的文件锁串行化底座

> 状态：已落地（断言 D1–D5 全绿）。

阶段 1/2/3 划定了「产物即接口」的边界、两个包的家与双态门控；但数据链上还有
一类**跨进程竞态**未闭合——它不在事件流事实源（SQLite 写事务已串行化），而在
「磁盘文件/目录的预检 → 原子 move/创建」这段非原子区间。

### 12.1 现状缺口（证据）

| 竞态 | 位置 | 后果 |
|---|---|---|
| parquet 分区提交竞态 | `atomic_replace._commit`：预检「目标分区不存在」与逐分区 `os.rename` 之间非原子 | 两进程同时 rename 到同一目标 → 静默覆盖 / 部分提交中间态 |
| append 增量竞态 | `parquet_source.append_partitioned`：`is_partition_committed` 判定与 `stage` 写入之间非原子 | 两进程同时判某分区不存在、同时写同一分区 |
| write-once TOCTOU | `artifact_store.write`：`target.exists()` 判定与 `mkdir(exist_ok=False)` 之间非原子 | 两进程同时写同一版本 → `FileExistsError` / 产物交错损坏 |

白纸设计 §2.1 已裁定**「单写者假设」**：链式结构 + 多写者本质矛盾，事实源唯一写口
靠写事务串行化。但数据链的**文件落盘**不是链式结构，是「判不存在 → 创建/move」的
非原子区间，SQLite 写事务覆盖不到，需要文件锁把这段区间收进临界区。

### 12.2 统一底座：`quant_ingest/file_lock.py`

`quant_ingest` 是零 `quant_swarm` 依赖的中立包（阶段 2 划定），不能 import 主项目
的 `concurrency.FileLock`，故独立复刻一份**语义对齐、物理自包含**的 `dir_lock`：

- **粒度**：一把锁对应一个目标目录（source 的 parquet 根、artifact 的 name 目录），
  同目录的提交/追加/写 once 串行化。
- **加锁**：`fcntl.flock(LOCK_EX)`（Unix）/ `msvcrt.locking`（Windows）。
- **锁文件**：`.file_lock` 锚点（空文件，不承载业务状态），`O_CREAT|O_EXCL` 原子
  独占创建（失败静默），后续进程 `open('rb')` 只读打开。
- **阻塞互斥**：跨进程各持各自 fd，互斥由内核保证；锁释放即失效。

### 12.3 Windows 文件锁的两处工程陷阱（实测暴露并修复）

多进程真并发测试（spawn）暴露两个此前从未被触发的 Windows 缺陷，均已修复：

1. **`msvcrt.locking(LK_LOCK)` 阻塞锁有 EDEADLK/PermissionError bug**：内置重试
   与并发 open 的共享模式冲突，多进程高并发下偶发 `OSError: [Errno 36] Resource
   deadlock avoided` 或 `PermissionError`。改为 `LK_NBLCK`（非阻塞）+ 手动重试循环
   （`EACCES`/`EDEADLK` 时 sleep 后重试），语义等价阻塞锁但绕开 CRT 缺陷。
2. **`os.open(O_RDWR)` 预创建请求写权限，与已持有字节锁冲突**：某进程已
   `open('rb')` + 锁字节后，另一进程 `os.open(O_RDWR)` 请求写权限被字节锁以
   `PermissionError` 拒绝。改为 `O_CREAT|O_EXCL`（只首次创建请求写权限，已存在则
   静默跳过），「创建（写）」与「打开（读）」彻底分离。

这两处是「此前无多进程共写、故沉睡」的缺口（对齐 `README:103`「真并发未跑」的
既有记录），本批用真并发测试把它们逼成活跃态并修复。

### 12.4 三个加锁点

| 加锁点 | 锁范围 | 语义 |
|---|---|---|
| `atomic_replace._commit` | `dir_lock(target_dir)` 包住「预检 + move」 | 提交串行化，预检与 rename 同临界区 |
| `parquet_source.append_partitioned` | `committer.lock()`（可重入）包住「判不存在 + stage + 提交」 | 增量追加的判定与写入原子化 |
| `artifact_store.write` | `dir_lock(root/name)` 包住「判版本不存在 + mkdir + 写文件」 | write-once 判定原子化 |

`AtomicFileCommitter.lock()` 是**进程内可重入**的文件锁（`threading.RLock` + 重入
计数）：`append_partitioned` 外层持锁、`_commit` 内层复用同一把锁，嵌套进入只计数
不加锁，避免「同进程新 fd 请求 LOCK_EX 自锁死」。

### 12.5 阶段 4 可失败断言（测试先行，必须先红）

| # | 断言 | 负向对照 |
|---|---|---|
| D1 | 多进程并发 `append_partitioned` 同一批分区 → 分区只提交一次、数据无重复 | 无锁时（D5）竞态必然发生 |
| D2 | 多进程并发写同一 artifact → 恰好一个成功，其余 `ArtifactImmutable` | 无锁时抛 `FileExistsError`（竞态撞车） |
| D3 | 多进程并发写不同 artifact → 锁粒度互不阻塞，各自成功 | — |
| D4 | `dir_lock` 跨进程互斥（两进程争同一把锁必须串行） | — |
| D5 | 确定性负向对照：patch 掉锁后用 `threading.Barrier` 强制并发 → 观察到 `FileExistsError`（TOCTOU 竞态信号） | — |

### 12.6 代价与明确不做

代价：

- 每个写入路径新增一次文件锁获取（`O_CREAT|O_EXCL` 创建 + `flock`/`locking`），
  对单进程单写者是零开销（锁文件已存在则直接只读打开）；
- 锁文件 `.file_lock` 会残留在目标目录（空文件，可忽略）。

明确不做：

- 不引入第三方文件锁库（`portalocker`/`filelock`），自包含复刻满足零依赖边界；
- 不改事件流事实源的并发语义（SQLite 写事务已是同步点，文件锁只管数据链文件落盘）；
- 不做跨目录的全局锁（锁粒度是目标目录，不放大）。
