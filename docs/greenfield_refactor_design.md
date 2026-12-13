# 双视角现状分析 × Greenfield 重构设计（2026-12-13）

> 状态：**设计稿（PROPOSED，未实施）**；§5.1 的两项边界已于 2026-12-13 由 Q87
> 单独实施（默认零行为变更），目标拓扑与 G0–G5 重装配仍未实施。
> 与既有文档的关系：`greenfield_architecture_layers.md`（v1，历史留档）与
> `greenfield_architecture_layers_v2.md`（v2，设计定稿）回答的是「白纸需要哪些图层、五件事
> 如何沉进结构」；本文回答的是「**按模块看当前项目由什么组成、按业务流程看它实际怎么跑、
> 从现状重装配成白纸目标要搬/改/删什么、每条设计为什么成立**」。v2 已裁定的结论
> （外键≠哈希链、口径进主键、checkpoint 是投影、裁判不产分数等）本文全部继承，不重新讨论。
> 出处约定：`路径:行号` 为当前工作树实测；`Q#` 为 `docs/discussion_ledger.md` 条目；
> 「代码事实 / 设计推断 / 待拍板」三类陈述严格分开，不把规划当已实现（项目讨论纪律）。
> 基线口径：`HEAD=6aba248`，CURRENT_BASELINE 1491 passed / 6 skipped / 0 failed
> （`README.md:414`、`docs/test_baseline.json`）。

---

## 0. 事实基线（先摆数据，再谈设计）

| 事实 | 实测口径 | 出处 |
|---|---|---|
| 生产包规模 | `core` 175 文件 / 21,489 行；`main_tier` 79 / 10,336；`orchestration` 6 / 2,312；`ablation` 13 / 1,694；`candidate_tier` 27 / 2,397 | 本机遍历 `src/**/*.py` 计数（2026-12-13） |
| 中立包规模 | `quant_ingest` 29 / 6,408；`quant_panel` 10 / 1,066；`quant_stats` 8 / 951 | 同上；三者**无任何 `from/import quant_swarm` 语句**（全量 grep 验证） |
| 测试与脚本 | `tests` 214 文件 / 25,595 行；`scripts` 48 个 `.py` / 7,132 行 | 同上 |
| 生产入口 | 唯一链 B 入口 `scripts/run_agent_cycle.py`；链 A 四入口已删除 | `scripts/` 目录实测；Q68（净删约 2056 行） |
| 主链 | 12 步 Saga，`SagaExecutor.execute()` 线性执行 + 逆序补偿 | `orchestration/orchestrator.py:455-481,144-210` |
| 事件词汇 | `ALL_EVENTS = 218`，与 `events.py` 模块内大写字符串常量数一致 | `core/events.py:341-347`；`python -c` 导入实测 |
| 事实源 | SQLite 四表 `events/decisions/scores/trials` + Effect 表达式 partial 唯一索引 | `core/event_log/sqlite_event_log.py:53-115,232-268` |
| Effect 层 | `core/effect/` 9 个文件（骨架 / LLM / N / 工具 / 状态写 / 聚合恢复） | 目录实测；Q79–Q85 |

**口径纠偏（有据，不改历史）**：v2 文档写「233 个事件常量」在写作时正确
（`git show ad73ab9:src/quant_swarm/core/events.py` = 233），但当前工作树是 **218**：
Q68 删链 A 从 219 降到 216（`4e8bc00^` → `4e8bc00`），随后 Effect 批次加回 2。
因此本文一律用 218，v2 的历史数字已就地标注为写作时快照。

---

## 1. 模块视角：项目现在由什么组成

### 1.1 物理分区与依赖方向

```
scripts/（48 个脚本，未打包；pyproject.toml:43-47 明确无 console_scripts）
   └─ run_agent_cycle.py  ← 唯一生产入口（链 B）
        └─ orchestration/（薄编排，2,312 行）
             ├─ main_tier/ L0–L7（10,336 行）：角色/治理/门控/技能/自进化
             ├─ core/（21,489 行，25 个子包）：事实源、LLM、工具、DSL、统计、记忆、
             │                               Effect 恢复、成本、血统、可观测
             └─ 中立包 quant_panel / quant_ingest / quant_stats（零 quant_swarm import）
```

`main_tier` 的九个角色包是 `l0_governance / l1_favor / l2_agents / l3_evolution /
l4_sandbox / l5_vag / l6_skillstore / l7_agent_evolution`（目录实测），与
`docs/architecture.md:41-52` 的分层定义一致；`core/` 则是横切基础设施
（25 个子包清单见目录实测）。`docs/architecture.md:39` 声明的依赖方向
`core ← main_tier ← candidate_tier ← ablation ← orchestration` 是**设计意图**，
当前代码的真实约束更弱：它靠 test/architecture 的静态守卫维持，而非 import 层物理禁止。

### 1.2 五个结构性症状（代码事实，不是推测）

1. **事件词汇单点膨胀，且缺 run 级作用域。** 218 个事件名收在 `core/events.py:343`；
   12 步的 `SAGA_STEP_*` 事件没有 run_id scope（Q56/Q84），只能靠 payload 字段辨认归属。
   Effect 元数据因此只能走 payload 保留键 `_scope` + `_effect`，因为 Event 顶层字段
   不进 `ChainVerifier.compute_hash`（Q79 落点决策）。**模块层的后果**：事件身份从
   「类型 + 哈希链」变成「类型 + 两套保留键 + 外部 fold 约定」。

2. **治理口径的写口分散，只能靠后加适配层收口。** `record_trial` 四处调用全经
   `GovernanceLayer` 门面（Q81，核查 `orchestrator.py` 4/5/6 步 + narrator），真相源在
   `SearchBatchCounter`/`TrialCounter` 的 `idx=len(trials)+1`，`trials` 表另有受限写口
   `TrialRecorder`（v2 §7.1）。于是有了 `core/effect/` 9 文件、四类 replay context
   与 `ReplayContexts` 聚合（`core/effect/recovery.py:43,85`）——它们解决的是
   「已经写出去的副作用怎么不重复」，不是「从源头就不允许重复」。

3. **模块清单与真实调用图不齐。** `ToolExecutor` 有三选一重放语义，但 12 步主链
   **不调用它**：L4 用 `sandbox.executor`（`orchestrator.py:1118-1137`），唯一的
   `execute()` 调用点 `runtime_engine.py` 已弃用（Q83）；`_l3_elite_pool`
   （`orchestrator.py:1810`）存在但未注册进 12 步（对比 `:455-481`）；
   `candidate_tier/` 27 个文件不在主链 import 路径中（grep 验证）。
   **结论**：包目录描述的是「研究能力目录」，不是「运行时调用图」。

4. **文档真相源漂移。** `README.md:336` 仍把 v5.9 文件锁写为现行写序列化点，而
   `core/event_log/sqlite_event_log.py:243-268` 已是 `BEGIN IMMEDIATE` 事务内回读
   （v2 §2.1/Q13 已裁定）；`docs/architecture.md:19-20` 仍列四个研究入口，而
   当前 `scripts/` 只有 `run_agent_cycle.py`。这类漂移正是 v2 H1「文档单一真相源」
   要治理的对象。

5. **入口与纪律接线错位。** 数据侧 48 个脚本承担 ETL/校验/迁移，生产研究只有 1 个
   入口；研究模式声明、双态门控、恢复装配的责任在 Q68 删链 A 后**全部压到**
   `run_agent_cycle.py:150-213`（`assert_mode_consistent` → `RunIdentity.create` →
   `enter_research_mode` → `ReplayContexts.from_event_log`）。入口脚本正在充当组合根、
   门控和恢复编排器三种角色。

---

## 2. 业务流程视角：项目实际怎么跑

### 2.1 入口链（可逐行核对）

`scripts/run_agent_cycle.py:122-231`：解析参数 → `_build_panel`（synthetic 或 fused 单表，
真实 fused **必须**显式给窗口，`:81-94`）→ `assert_mode_consistent`（`:171`）→
`RunIdentity.create`（`:177-187`，恢复时复用 run_id）→ `enter_research_mode`（`:188`）→
`--replay-mode != off` 时 fold 出 `ReplayContexts`（`:193-203`）→ `build_llm`
（`:97-119`，REAL/STUB 显式双态，不就绪即拒）→ `Orchestrator`（`:210-213`）→
`run_single_round`（`orchestration/run_single_round.py:56-69`：12 步 Saga + 轮末
`PromptGate.finalize` 扫描 pending learnings）。

### 2.2 12 步主链与副作用归类

| # | Saga 步骤（`orchestrator.py:455-481`） | 实际动作 | 非幂等副作用 / Effect 类 |
|---|---|---|---|
| 1 | `l0_freeze_and_invariants` | start_round、冻结评分阈值、注册配置版本（`:803-860`） | C 状态写（阈值/配置事件） |
| 2 | `l1_research_policy` | 由族计数/容量/衰减算研究配额（`:863-875`） | 无（纯计算） |
| 3 | `l1_narrator` | 回测前叙事预承诺（`:904`） | A LLM + C 承诺 |
| 4 | `l1_proxy_screen` | 代理粗筛 + `record_trial(PROXY_SCREENED)`（`:963-1017`） | C N 记账 + D 事件 |
| 5 | `l2_agent_coding` | 五 agent 网络跑每个叙事（`:1020-1072`） | A LLM（全汇聚 `AuditedLLMClient.complete()`，Q80）+ C N + 记忆 |
| 6 | `l4_sandbox_and_backtest` | DSL 检查 + FactorEvaluator 求值 + `record_trial`（`:1118-1162`） | C N + D 事件；`ToolExecutor` **不在此路径**（Q83） |
| 7 | `l5_invariant_referees` | 三票串行短路，只产判定（`:1209-1231`） | 无分数产出（裁判隔离纪律） |
| 8 | `l5_vag_gate` | 统计/边际/叙事门 + DSR/FDR（`:1234+`） | C N + D 事件 |
| 9 | `l5_ablation` | 稳健性消融对照（`:1347`） | 注入函数 `ablation_fn` 一律 UNREPLAYABLE（Q76） |
| 10 | `l6_shadow` | 消融不稳健即 RETRACTED，否则 FSM `start_shadow`（`:1414-1452`） | C FSM 状态写（Q85） |
| 11 | `l6_promotion` | skill draft/accept/commit（`:1455-1493`） | C skill 状态写（Q85） |
| 12 | `l7_evolution_tick` | grade → reflect → gate → apply → rebuild（`:1600-1710,1713`） | A LLM + C Learnings/记忆 + 锚点变更 |

`SagaExecutor.execute()` 线性 `for` + 失败逆序补偿是 Saga 语义，不是缺陷（Q69）；
真正的缺口是历史实现「无 checkpoint / 无 scope / 无行级恢复」（Q56/Q57），
已由 Q79–Q85 在 **Effect 粒度**逐类补上，而不是在步级补。

### 2.3 三条贯穿流

- **数据口径流**：fused 单表 → `load_fused_panel`（窗口/构建器版本/过滤口径必显式，
  `run_agent_cycle.py:81-94,150-171`）→ `Panel` → 回测事件带 `panel_contract_hash`
  与 `data_version_hash`（`orchestrator.py:1150-1158`）。口径字段升主键、切口径派生新
  `experiment_id`（v2 §3 分歧 3、`quant_panel/caliber_view.py`）。
- **事实→投影流**：append-only SQLite 事件（`sqlite_event_log.py:53-115`）→ 投影
  （FactorMemory / SessionManager / SkillStateTracker / `ExecutionState`，
  `core/effect/state.py:59,104`）→ 下一轮 prompt/决策。投影可丢、事件不可删
  （`README.md:328-334`）。
- **恢复流**：首跑写 `_effect` → 同 run_id 恢复时 `ReplayContexts.from_event_log`
  fold 一次 → 命中读回（LLM 快照 / TrialRecord / 工具 output / 状态写跳过），未命中
  RESUME 重做、READ_ONLY 抛停（Q80–Q85）。**当前边界**：READ_ONLY 只保证受管 Effect
  零 append，SAGA_STEP_* 等编排事件仍会写（Q84 明确登记）；恢复后
  `gov.get_trial_n()=0` 是读回不重复记账，FDR 分母以事件流为准（Q84 e2e）。

### 2.4 业务闭环的四个断点

1. STUB 世界产物不计 N、不 promotion（`run_agent_cycle.py:9-13,162-163`），所以
   「链跑通」不等于「研究有效」；真机仍需门控冒烟（README:429）。
2. 步级事件不带 run scope（Q56），「步完成」不能当 Effect 可跳过的判据（Q78 粒度修正）。
3. 自进化写 Learnings 会改下一轮 prompt/判定分布，必须切 `experiment_id` 评分段，
   否则分数变好可能只是锚点漂移（v2 §2.3；README:348-349）。
4. 数据 ETL（48 脚本）与研究入口（1 脚本）之间没有统一的「实验注册」动作：
   窗口与指纹在入口声明（`run_agent_cycle.py:165-191`），未在领域模型里成为一等实体。

---

## 3. Greenfield 重构设计

### 3.1 目标与不可谈判的红线

**目标**：把「纪律靠事后条款 + 可选 context 注入」改成「纪律在类型、写口与部署边界上不可表达地违反」，
并保持 12 步可证伪科研闭环。继承 v2 §8 与 README:433-437 的红线：不做技能市场/自动发现/
自动生成、不做涌现式蜂群、Agent 不得改契约层与工具白名单；事实源唯一、裁判不可进化、
N 由系统派生、补偿追加而非删除、用户内容进 `<untrusted_data>`、降级隔离、工具接缝纪律
（README:338-350）。**无兼容迁移**（Q74）：greenfield 不保留历史库双轨、不做 migration。

### 3.2 目标模块拓扑（按职责，不照搬当前目录）

| 目标模块 | 职责 | 当前可复用来源 | 处置 |
|---|---|---|---|
| `qdata`（ETL + 契约） | 拉数/融合/分区不可变/口径进主键；只产出已对齐制品 | `quant_ingest` 29 文件 + 48 脚本中的 ETL 部分 | 搬包，脚本收编为 CLI 子命令 |
| `qpanel`（面板 + 三态） | 强类型 Panel、`Some/Missing/Unavailable`、CaliberView | `quant_panel`（零依赖） | 原样搬，禁止反向依赖 |
| `qstats`（统计纯函数） | DSR/PBO/MP/NW/FDR；不绑 run | `quant_stats`（独立发包 + 7 项同一性测试） | 原样搬 |
| `qledger`（事实源） | SQLite events/decisions/scores/trials、content_hash、INSERT-only、Effect 唯一索引 | `core/event_log` + `core/effect/key,event_meta,state` | 搬机制，删 JSONL 生产残留 |
| `qkernel`（研究计算） | DSL→AST→沙箱、因子求值、组合与成本 | `core/dsl,executor,backtest,portfolio,cost` + `main_tier/l4` | 搬纯函数，重接执行边界 |
| `qagents`（角色） | L0 配额/L1 叙事/L2 编码/L7 反思；structured output 无 N 字段 | `main_tier/l0,l1,l2,l7` | 搬角色逻辑，剥离写口 |
| `qverdict`（裁判，独立进程） | 证据进、判定出，不产分数、不可被进化 | `core/invariant` + `IsolatedReferee` | 按部署边界重写装配 |
| `qorchestrator`（控制流） | 12 步 Saga、Effect 边界、cursor/补偿栈投影 | `orchestration/orchestrator.py` + `core/effect/recovery.py` | 重写装配；图框架只做控制流（v2 §3 分歧 1） |
| `qharness`（可信评测） | 四类假 LLM 桩 + 越权/PIT/污染/分布回归负向对照 | `core/llm/fake_llm_stubs.py` + e2e harness | 搬并提升为发布门禁 |
| `qops`（运维） | run 身份、模式门控、成本、trace、调度 | `core/runmode,run_identity,ops` + `run_agent_cycle.py` 顶层装配 | 组合根从脚本回收到包内 |

**依赖方向**：`qdata/qpanel/qstats → qledger → qkernel → {qagents, qverdict} →
qorchestrator → qops`，`qharness` 横切所有层（只读注入 + 负向对照）。
任何层不得 import 上层；用静态守卫测试断言，而不是只写在 README 里。

### 3.3 目标业务流程（八段式，每段一个可审计边界）

1. **数据提交**：ETL 产出带 `caliber/content_hash/builder_version` 的不可变面板；
   研究侧只能按显式窗口加载（`run_agent_cycle.py:81-94` 的现行门控升级为领域方法）。
2. **实验注册**：`experiment_id = H(数据版本, 代码版本, provider:实际 model, prompt/契约,
   阈值, seed)`（v2 §2.3）；没有锚点的分数在写口拒收。
3. **上下文装配**：从事件 fold 出 `ExecutionState`（cursor / effect 表 / 补偿栈），
   checkpoint 只做加速（`core/effect/state.py:59,104`；v2 §4.2）。
4. **角色执行**：每个不确定性动作先算 Effect 键（内容寻址、**不含步号**）；命中读回，
   未命中才执行。LLM 用请求指纹预判定（Q80），N 在记账写口判定（Q81），
   工具走 pure/idempotent-key/executed-record/unreplayable 三选一（Q83）。
5. **裁判判定**：独立进程读证据，写 `decisions` 判定行并引用 `score_id`；
   `scores.producer` 永远是进化侧，不是裁判（v2 §4.1 修正）。
6. **晋升**：shadow → promotion 的状态写走 C 类 Effect 边界，命中即跳过 append
   （Q85）；注入函数一律 UNREPLAYABLE（Q76）。
7. **反馈**：L7 写 Learnings 必须显式声明锚点变化，评分跨段不可比（v2 §3 分歧 3 联动）。
8. **恢复**：RESUME 与 READ_ONLY 共用同一 fold 方法，唯一分叉是未命中时
   「执行+落事件」还是「抛停+零 append」（Q78 ③）。

### 3.4 五件事如何落进新结构（继承 v2，落到本文模块）

- SQLite 事实源 + 哈希链 + partial 唯一索引 → `qledger`；写口只暴露 `insert()`，
  进化侧只读连接（`sqlite_event_log.py:110,232-268`）。
- N 由系统派生 → LLM 契约 schema **没有 N 字段**；`qledger.trials` 只经
  `TrialRecorder` 写入（v2 §2.2，Q81 验证门面层是有效落点）。
- 评估锚点一等键 → `qledger.scores.experiment_id` 必填，跨锚点比较在类型层抛错。
- 裁判物理隔离 → `qverdict` 独立进程/权限/import，不共享进化侧符号。
- 三态语义 → `qpanel` 的 `Some/Missing/Unavailable` 贯穿数据、回测与成本
  （v2 §2.5；`quant_panel/tristate.py`）。

### 3.5 搬迁矩阵（从现状到目标）

| 现状 | 目标 | 动作 | 理由（出处） |
|---|---|---|---|
| `quant_panel` / `quant_ingest` / `quant_stats` | qpanel/qdata/qstats | **整包搬** | 已零反向依赖，7+ 项独立性断言（README:113,406）；白纸不重写已正确部分 |
| `core/event_log` JSONL 备份读取器 | 不进 qledger | **删** | 生产 DI 目标已改 SQLite，JSONL 仅兼容夹具（v2 §7.1） |
| `core/effect/{key,event_meta,state,llm_replay,trial_replay,tool_replay,state_replay,recovery}` | qledger + qorchestrator 的 Effect 子系统 | **搬并上升为必填装配** | 四批实测同源 fold 成立（Q80–Q85）；当前可选注入是过渡缝 |
| `orchestration/orchestrator.py` 12 步 action | qorchestrator 步骤定义 | **保留顺序与因果，重写 ctx 装配** | 12 步线性是 Saga 语义（Q69）；ctx 里 panel/llm 等服务对象应由组合根注入，不进 state（Q78） |
| `main_tier/l3_evolution`、`candidate_tier/` | qkernel 的候选/精英能力 | **显式登记为阶段或删除死链** | 当前不在 12 步调用图（`orchestrator.py:455-481` vs `:1810`），保留会造成「模块存在=能力在用」的误读 |
| `scripts/` 48 个 ETL 脚本 | qdata CLI | **收编** | 脚本不属于包（pyproject.toml:43-47），无法随版本发布与核验 |
| `README.md:336` 等过时描述 | ADR + 单一真相源 | **改** | 现行写口已是 SQLite 事务（Q13/v2 §2.1），漂移本身就是 H1 要消除的风险 |

### 3.6 路线与每阶段判据（greenfield 无兼容）

| 阶段 | 内容 | 出口判据（可失败断言） |
|---|---|---|
| G0 地基 | qledger 四表 + Effect 唯一索引 + 三态 + 锚点 + 口径主键 | 重复 Effect 硬失败；无锚点分数拒收；删投影可从事件全量重建 |
| G1 纯函数 | 搬 qstats/qpanel；DSR/PBO/FDR/MP 独立发包 | 与旧实现同一性测试；零 `quant_swarm` import |
| G2 Effect 执行边界 | LLM/N/工具/状态写四类统一写口；注入函数 UNREPLAYABLE | 四类桩各有负向对照；READ_ONLY 命中零 append、未命中抛停 |
| G3 编排与角色 | 12 步按新装配重建；裁判独立进程 | 同 run_id 重跑 Effect 零重复；跨 run 严格隔离；裁判符号不可见 |
| G4 harness 门禁 | 四类假 LLM 桩进 CI 必跑 | 越权/未来函数/污染/分布回归四类各至少 1 条可失败断言 |
| G5 真机与运维 | STUB→REAL 显式切换、成本/trace、调度 | REAL 无密钥拒、STUB 产物不计 N/不晋升；锚点漂移可复现 |

**投入配比**（继承 v2 §6，按现状修正）：地基外包给 SQLite/DuckDB/pytest 后，
主要新增投入应落在 G2/G4（Effect 边界与 harness），而不是继续堆存储层补丁。
v2 §6 写作时「存储 ~90%」是历史快照；当前存储已落地 4 表 + 唯一索引
（`sqlite_event_log.py:53-115`），边际收益已转移到控制流与可信层——这是**设计推断**，
依据是 Q79–Q85 八批新增全在 Effect/编排接线，而非存储机制本身。

---

## 4. 设计理由追溯表（每条结论都能反查）

| 设计决定 | 证据（代码事实 / 已拍板结论） | 机制 | 要守住的不变量 | 代价 / 边界 |
|---|---|---|---|---|
| 事实源用 SQLite，checkpoint 只加速 | `sqlite_event_log.py:53-115,243-268`；v2 §2.1；Q13 | 事务内回读链尾 + content_hash + 视图触发器 | 事实唯一；删投影可重建 | 需固定写事务语义；不做多主复制 |
| Effect 键内容寻址、不含步号 | Q73/Q79；`core/effect/key.py` | 同操作同键，步序变化不换键 | 恢复/新跑同源；步级跳过不误伤 Effect | 注入函数必须声明身份，否则停（Q76） |
| N 拦截放记账门面而非 TrialCounter | Q81：四处调用经同一门面；`idx=len(trials)+1` | 命中时压根不记账 | N 语义不变；FDR 分母不可倒退 | 门面成为唯一入口，绕过即违规，靠权限/测试守 |
| `_effect` 与结果同一次 append | Q81/Q83 原子性决策 | 不拆「记账→补元数据」两步 | 无「记了账没 Effect」的崩溃窗口 | 事件 payload 多保留键，查询需知道约定 |
| 唯一索引只索引 primary | Q82：`replayed=true` 审计事件复用同键 | partial 表达式索引 | 命中读回不被自己的审计事件阻断 | 依赖 SQLite JSON 表达式索引能力（已实测） |
| LLM 判定放客户端层 | Q80：L2 五 agent 全汇聚 `complete()` | 一处覆盖 5 agent + L7 + L1 | 请求指纹调用前可算，恢复能预判定 | 响应未落盘窗口按 Q75 重做 + 重复计费 + 留痕 |
| 裁判不产分数、物理隔离 | v2 §4.1；`README.md:343`；ADR 0002 | 独立进程，证据进/判定出 | 分数生产与判定不可混淆 | 多一次进程边界；判定延迟上升 |
| 口径字段进主键 + 切口径换锚点 | v2 §3 分歧 3；`quant_panel/caliber_view.py` | 激活口径是显式事件，进 data_version | 「切 hfq 后分数变好」不误读为进化 | 视图切换必须写事件，不能隐式环境态 |
| 12 步保持线性 | Q69：FDR 口径与补偿链有因果依赖 | 顺序 for + 逆序补偿 | 统计口径与补偿语义自洽 | 不为并行性牺牲可证伪性 |
| 文档数字就地纠偏 | 当前 `ALL_EVENTS=218` vs v2 的 233（`ad73ab9`） | 单一真相源 + 可复算命令 | 基线/事件口径不漂移 | 历史数字保留为「写作时快照」，不抹掉 |

---

## 5. 边界、未决与不做

### 5.1 两项边界已闭合（Q87，2026-12-13，默认零行为变更）

- **`SAGA_STEP_*` 的 run scope 与 READ_ONLY 语义**：`SagaExecutor` 与 `Orchestrator`
  各增一个 `_append_flow` 唯一写口：注入 `ReplayContexts` 后所有编排审计事件
  （步骤/边/补偿/阶段）带 `run_id` scope，READ_ONLY 下统一不 append。
  **顺带修掉一个隐藏缺口**：`ExecutionState.from_events` 只 fold 有 run scope 的事件
  （`core/effect/state.py:116-127`），此前主链步骤事件无 scope，progress/补偿栈
  在真实运行里一直是空的（只有测试手工加 scope 才验证过）；现在能拿到本 run 的步骤事实。
- **`FACTOR_WEIGHT_UPDATED`**：不给无稳定身份的纯降权造 Effect 键（Q85 结论不变），
  改由 `FactorLifecycleManager._emit_weight_update` 在 READ_ONLY 下抑制 append；
  RESUME/off 事件形状不变。
- **组件级事件的全链零 append**：Q84 只保证四类受管 Effect；实测 READ_ONLY 仍有
  281 条 `agent_trace`/`llm_call_*`/`narrative_*`/`skill_graded` 等组件事件落库。
  逐组件补抑制必漏，故在组合根 `run_agent_cycle.py` 装配一次 **写屏障**
  `core/effect/read_only_log.py::ReadOnlyEventLog`：`append` 只返回 detached Event
  （哈希带 `ro_detached:` 前缀，不落库、不得当权威 event_ref），其余读方法委托事实源。
- **验证**：14 项定向断言（含 off/RESUME 负向对照、跨 run 隔离、detached 哈希前缀、
  写口 scope 兼容与双签名静态守卫）+ 端到端断言「READ_ONLY 跑完整 12 步 Saga 后
  事件总数与类型分布完全不变」；全量 1506 passed / 6 skipped / 0 failed。
  批次内曾由全局替换引入一处回归：带 `scope=` 的 session_memory 探针被换成无 scope
  形参的写口，`TypeError` 被 network 吞掉致记忆回流静默失效；已修复并补 2 条守卫。

### 5.2 未决：是否启动 G0–G5 重装配（Q59 仍 `PARTIAL`，需用户拍板）

决策清单（按代价从低到高）：

1. **暂不启动，把本文当目标态留档**：Q79–Q87 九批已证明同类纪律能增量落地，
   generator 化要动消融基线（Q59 已记代价），边际收益递减。
2. **只做 G0–G2 的「重装配」**：把已落地的 Effect/事实源整包搬成目标拓扑，
   不改研究行为；风险最低但仍是大面积 import 与测试迁移。
3. **完整 generator 化**：引入 Durable Runtime（Q53 的 Temporal 路线），
   需重做 12 步协议与消融基线；本文不推荐在当下启动。

**本文建议**：选项 1，直到出现「Effect 逐点接线仍漏」的实测证据再升级到 2/3；
该建议未替代用户拍板。

### 5.3 不做的与不承诺的

- **不做**：技能市场/自动发现/自动生成、涌现式蜂群、Agent 改契约层与工具白名单
  （README:433-437；v2 §8）。
- **不承诺兼容**：Q74 已裁定 greenfield 无存量库兼容，不做迁移双轨；历史 JSONL 仅留档。
- **写屏障的边界**：detached Event 只在 READ_ONLY 的一次性重建中供内存投影续用，
  不得写库、不得作为事实引用；off/RESUME 完全不经过该层。
