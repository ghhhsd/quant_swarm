# 双视角现状分析 × Greenfield 重构设计（2026-12-13）

> 状态：**设计稿（PROPOSED，部分实施）**；§5.1 的两项边界已于 2026-12-13 由 Q87
> 单独实施（默认零行为变更）；2026-12-14 Q59 按 §5.2 选项 1 完成删档两批：首档删 9 个
> 零测试引用死代码文件（1,153 行），第二档先迁测试再删——44 个测试文件归档到
> `archive/q59_dead_code_tests/`（主套件保留 69 个不依赖死模块的用例），再删余下
> 55 个文件（6,344 行）。静态删除守卫扩至 8 项（§3.5 第 1 条）；随后补上
> 分层依赖守卫（`tests/architecture/test_layer_dependencies.py`，2 项：冻结 10 条
> 现存反向边 + 合成违规负向对照）；第三批把删除的 6 个模块从 git 历史恢复并
> 真正接进写口：锚点→scores、裁判子进程判定→decisions、运维门面→组合根。
> 选项 1 三步全部完成。**2026-12-15 用户追加指令「启动 G0–G5，分批落地并逐批测试」（Q89），
> 推翻 Q53「不启动」部分——G0–G5 目标拓扑重装配已启动，按 strangler 渐进式逐批实施中
> （见 §5.2 末尾实施进度）；本文 §3.2/§3.6 为实施蓝图。**
> 与既有文档的关系：`greenfield_architecture_layers.md`（v1，历史留档）与
> `greenfield_architecture_layers_v2.md`（v2，设计定稿）回答的是「白纸需要哪些图层、五件事
> 如何沉进结构」；本文回答的是「**按模块看当前项目由什么组成、按业务流程看它实际怎么跑、
> 从现状重装配成白纸目标要搬/改/删什么、每条设计为什么成立**」。v2 已裁定的结论
> （外键≠哈希链、口径进主键、checkpoint 是投影、裁判不产分数等）本文全部继承，不重新讨论。
> 出处约定：`路径:行号` 为当前工作树实测；`Q#` 为 `docs/discussion_ledger.md` 条目；
> 「代码事实 / 设计推断 / 待拍板」三类陈述严格分开，不把规划当已实现（项目讨论纪律）。
> 基线口径：设计基线写于 `HEAD=6aba248`（Q86 时点）；Q59 两批删档后当前基线
> `CURRENT_BASELINE: 1592 passed / 5 skipped / 0 failed`（`README.md:232`、
> `docs/test_baseline.json`，受 `test_doc_baseline.py` 守卫）= 1513 − 229（Q59 第二档
> 44 测试文件归档净降，守卫 7→8 已计入）+ 2 分层依赖守卫 + 66（第三批迁回 5 文件
> 共 54 用例 + 12 接线守卫）= 1352；5 skip = 1 lightgbm + 4 真机门控。
> §0 的表内数字为 2026-12-14 Q59 三步（删档/守卫/接线）全部完成后的实测，已含 Q87/Q59 变更；其中「生产可达性」一行经 2026-12-14 重算，
> **Q88 初稿的 103f/11,194L/29.2% 已作废**（漏解析三类 import，且把活代码
> `l1_favor/narrator.py` 列入删除清单），纠偏依据见 §0 口径纠偏，复算脚本见 §6。

---

## 0. 事实基线（先摆数据，再谈设计）

| 事实 | 实测口径 | 出处 |
|---|---|---|
| 生产包规模（物理） | `core` 159 文件 / 19,250 行；`main_tier` 68 / 9,001；`orchestration` 4 / 2,072；`ablation` 12 / 1,610；`candidate_tier` 0 / 0（整包删）；合计 244 文件 / 31,948 行（含顶层 `__init__.py`） | `git ls-tree -r HEAD` + `git show` 逐文件计数（第三批 `559d834` 时点；含 Q59 恢复接线 6 模块 + Q87 `read_only_log.py`） |
| **生产可达性（关键维度）** | Q59 删除前：生产包 302f/38,394L，可达 237f/30,711L，死代码 64f/7,497L=19.5%；首档删 9f/1,153L；第二档先迁测试再删 55f/6,344L。删档两批后 238f/30,894L、可达 237f/30,708L（删的全是不可达文件，可达集未变）；第三批恢复 6 模块并接线后**当前生产包 244f/31,948L、可达 243f/31,762L、死代码 0f**（另 1f `core/executor/sandbox_runner.py` 为子进程沙箱入口，静态闭包排除），可达集 237→243。逐组清单见 §3.5 | 2026-12-14 本机 AST import 闭包实测，唯一入口 `scripts/run_agent_cycle.py`；**闭包必须解析四类**见 §6；守卫测试 `tests/architecture/test_dead_code_guard.py`（8 项，含 narrator 负向对照）固化该口径。Q88 初稿 103f/29.2% 已作废；当前生产包 244f 含顶层 `quant_swarm/__init__.py`，五个子包合计 243f（其中 243f 可达、1f 沙箱入口按子进程排除） |
| 中立包规模 | `quant_ingest` 29 / 6,408；`quant_panel` 10 / 1,066；`quant_stats` 8 / 951 | 同上；三者**无任何 `from/import quant_swarm` 语句**（全量 grep 验证） |
| 测试与脚本 | 主套件 `tests` 196 文件 / 23,872 行；归档 `archive/q59_dead_code_tests` 39 文件 / 4,224 行（44 归档后第三批接线迁回 5 文件）；`scripts` 48 个 `.py` / 7,137 行 | `git ls-tree -r HEAD` + `git show` 逐文件计数（第三批 `559d834` 时点）；归档目录不在 pytest `testpaths` 内，由守卫 `test_archived_tests_are_outside_active_suite` 锁定 |
| 生产入口 | 唯一链 B 入口 `scripts/run_agent_cycle.py`；链 A 四入口已删除 | `scripts/` 目录实测；Q68（净删约 2056 行） |
| 主链 | 12 步 Saga，`SagaExecutor.execute()` 线性执行 + 逆序补偿 | `orchestration/orchestrator.py:455-481,144-210` |
| 事件词汇 | `ALL_EVENTS = 218`，与 `events.py` 模块内大写字符串常量数一致 | `qledger/events.py`（G0b 迁入，旧 `core/events.py` 留转发 shim）；`python -c` 导入实测 |
| 事实源 | SQLite 四表 `events/decisions/scores/trials` + Effect 表达式 partial 唯一索引 | `core/event_log/sqlite_event_log.py:53-115,232-268` |
| Effect 层 | `core/effect/` 9 个文件（骨架 / LLM / N / 工具 / 状态写 / 聚合恢复）；Q87 又加 `read_only_log.py`（写屏障），共 10 文件 | 目录实测；Q79–Q85、Q87 |
| **Q59 第三批已接线（原「已落地未接线」）** | 恢复 6 模块：`core/experiment_anchor.py` 150L、`core/invariant/referee_isolate.py` 177L、`core/ops/` 4f/669L；锚点由组合根构造并进 `NightlyGrader.grade(anchor=)` 落 `scores`，裁判子进程三票判定落 `decisions(referee,score_id)`，`RunContext`/`RunCheckpoint`/`CostBenefitFeedback` 接进 `run_agent_cycle.py` 写口。原第二档删档事实保留在 §3.5 | 2026-12-14 本机接线 + 12 项守卫（`test_anchor_wiring.py` 6、`test_referee_wiring.py` 3、`test_ops_wiring.py` 3）；全量 1352/5/0 |

**口径纠偏（有据，不改历史）**：v2 文档写「233 个事件常量」在写作时正确
（`git show ad73ab9:src/quant_swarm/core/events.py` = 233），但当前工作树是 **218**：
Q68 删链 A 从 219 降到 216（`4e8bc00^` → `4e8bc00`），随后 Effect 批次加回 2。
因此本文一律用 218，v2 的历史数字已就地标注为写作时快照。

**可达性口径纠偏（2026-12-14，Q88 初稿作废）**：Q88 初稿写「不可达 103 文件 /
11,194 行 = 29.2%」，该数字由闭包漏解析三类 import 造成，**已作废**，改用上表
的 65f/7,683L（死代码 64f/7,497L）。三处漏解析各自的代码事实：

1. **PEP 562 `_LAZY` 表**（`l1_favor/__init__.py:26-32` 用 `importlib.import_module`
   取模块，模块名是变量而非字面量）：初稿据此把 `l1_favor/narrator.py`（199L）判为
   不可达，而 `orchestrator.py:604-606` 正在构造它——12 步 Saga 第 3 步 `l1_narrator`
   的唯一实现。**按初稿清单删除会打断生产主链**，这是本次纠偏最要紧的一条。
2. **相对 import**（`from .factor import Factor` 未解析）：使 `main_tier/l3_evolution`
   整片误判——初稿记 10f/1,183L，实测 12 个文件里 11 个可达（经
   `l6_skillstore/fast_loop.py:8`、`l5_vag/diversity_gate.py:82`），仅
   `subset_selector` 140L 不可达；`ablation` 同理——初稿记 10f/1,258L，实测 13 个
   文件里 12 个可达（`ablation/__init__.py` 急切导入全部子模块），仅
   `research_policy_ablation` 84L 不可达。
3. **祖先包 `__init__`**（import 子模块会执行父包 `__init__`）：初稿把
   `core/observability/__init__.py` 记为不可达，而
   `main_tier/l2_agents/network.py:21` 的 import 会执行它。

四组合计多算 2,420 行（占初稿 11,194 的 21.6%）。另：初稿口径声明称 103 是
「保守下界」、把 65f/7,683L 称为「宽口径」，方向说反——把 48 个 ETL 脚本与 `tests/`
当入口会让可达集更大、死代码更少，故 103 是死代码的**上界**而非下界。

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

1. **事件词汇单点膨胀，且缺 run 级作用域。** 218 个事件名收在 `qledger/events.py`（G0b 迁自 `core/events.py`）；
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
   当前 `scripts/` 只有 `run_agent_cycle.py`。**更硬的三处是路径已不存在**：
   `README.md:270-275` 的 `core/data/` 目录树（文件实已迁至 `src/quant_ingest/`，
   Q68 阶段 2）、`README.md:408-409` 的 `scripts/run_research.py`（组合根已收进
   `run_agent_cycle.py`）、`README.md:413` 的 `core/replay/`（Q62 实施时用的是
   `core/effect/state.py`/`ExecutionJournal`，本文 §0 实测三个路径均不存在）。
   这类漂移正是 v2 H1「文档单一真相源」要治理的对象——注意本文自身 §0 的数字
   也必须随代码提交刷新（Q87 已让 core 规模从 175/21,489 变为 176/21,557）。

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
| `qkernel`（研究计算） | DSL→AST→沙箱、因子求值、组合与成本 | `core/dsl,executor,backtest,portfolio,cost` + `main_tier/l4` | **G2 已落地 2026-12-15（两段）**：首段 `core/cost` 6 文件（零外部依赖）；次段 backtest(9)/portfolio(8)/dsl(9)/executor(11)/`main_tier/l1_favor/failure.py` 共 38 文件一次性迁入 `src/qkernel/`（AST 实证搬迁集对组外零依赖、闭环），旧路径 38 shim（包级+子模块+失败类型）。**反向边消除**：原 5 条 `core.dsl/executor → l1_favor.failure` 跨层反向边随 failure 下沉同包而消除，分层守卫冻结清单同步删 5 条（新增/修复均须显式改清单）。守卫 `test_qkernel_topology.py` 4 项 + 收尾批 `test_qkernel_l4_sandbox_topology.py` 4 项（7 子模块非空壳/过渡态例外显式登记 + 合成上层 import 负向对照/40 shim 同一含私有 `_pit_check` + 沙箱 PIT 判据），全量 1404/5/0。**收尾批（2026-12-15）**：`main_tier/l4_sandbox` 2 文件迁入 `qkernel/l4_sandbox`，内部 dsl/executor/failure 改直引 qkernel 真相源；`core.runmode`（qops 上层旧 shim）与 `ablation.regime_split`（函数内横切）作为两处显式过渡态例外登记在守卫，**不直接 import qops 真相源**（设计稿 §3.2 依赖方向）。冷启动实测 `qkernel.l4_sandbox → core.runmode shim → qops.runmode` 触发 `qops.ops → core.llm → core.runmode` 部分初始化环，按先例把 `qops/__init__.py` 改纯惰性 PEP 562 聚合（静态 `__all__` + 子模块名解析）破环，符号同一性不变 |
| `qagents`（角色） | L0 配额/L1 叙事/L2 编码/L7 反思；structured output 无 N 字段 | `main_tier/l0,l1,l2,l7` | **G3 已落地 2026-12-15**：4 角色子包 33 文件迁入 `src/qagents/`，旧路径 33 shim；**关键坑（实测）**：qagents 顶层急切反射子模块触发 `l1_favor → core.research → ablation → l5_vag → l1_favor shim → qagents.l1_favor` import 时循环，改纯惰性 + 静态 `__all__` 破环（qkernel 顶层同类修复）；`core.stats` 混合包不整体改真相源（保留 shim 引用）避免路径错误；守卫 `test_qagents_topology.py` 4 项（含 l1_favor PEP 562 `_LAZY` 经 shim 同一 + orchestrator 生产链），全量 1400/5/0；静可达口径下 `core.observability` 被判死（调用方迁独立包穿不透 shim），登记 DEFERRED_DEAD 并由子进程同一性覆盖 |
| `qverdict`（裁判，独立进程） | 证据进、判定出，不产分数、不可被进化 | `core/invariant` + `IsolatedReferee` | **G3 首段已落地 2026-12-15**：6 裁判/血统文件（referee_isolate/referee_panel/judge_lineage/drift×2/lineage×2）迁入 `src/qverdict/`，旧路径 7 shim；judge_lineage 顶层依赖 `core.config` 与 `core/__init__` 急切 re-export 成 import 时循环（实测 `import qverdict` 报 JudgeLineage ImportError），以 `TYPE_CHECKING` + PEP 562 惰性聚合 + core 侧惰性 shim 破环（零行为变更，`FrozenThresholds` 仅类型注解）；守卫 `test_qverdict_topology.py` 4 项（含两种冷启动顺序 + G3 判据裁判无分数字段/跨段比较拒绝 + 负向对照），全量 1392/5/0。**invariant 收尾（2026-12-15）**：`core/invariant/{diff,violation,version,registry}` 4 文件迁入 `qverdict/invariant/`（hash 原语早在 G0a 归 qledger，不重复承载），旧路径 4 shim + 聚合转发；registry 的 `core.config.INVARIANT_CORE` 改缺省时函数内延迟导入破 import 环；`core.invariant/diff` 同名函数用显式 re-export 防被子模块对象遮蔽（有子进程实测）。守卫 `test_qverdict_invariant_topology.py` 4 项 + qverdict 边界例外显式登记，全量 1412/5/0 |
| `qorchestrator`（控制流） | 12 步 Saga、Effect 边界、cursor/补偿栈投影 | `orchestration/orchestrator.py` + `core/effect/recovery.py` | **G3 收尾已落地 2026-12-15**：4 文件（`__init__`/`contract`/`orchestrator`/`run_single_round`）迁入 `src/qorchestrator/`，旧路径 4 shim；模块级/函数内导入改 qledger（events/event_log/REPLAY 常量）、qagents（L0/L1/L2/L7）、qkernel（sandbox/backtest/portfolio/failure）、qverdict（裁判/漂移/血统）真相源；`run_single_round` 与子模块同名，包顶层保持显式 re-export（惰性会被子模块属性遮蔽，改变 API，有子进程实测）。12 步 `saga.add_step` 注册数由守卫锁定；守卫 `test_qorchestrator_topology.py` 4 项（真相源/边界/合成负向对照/两冷启动顺序 shim 同一 + 契约拒未知字段、裸 Panel 不伪造 hash），全量 1408/5/0。`core/effect/recovery.py` 早在 G0b 已是 `qledger.effect.recovery` 的 shim（一次 fold 三处读回），按真相源唯一原则不重复搬迁。图框架仍不引入，只做控制流（v2 §3 分歧 1） |
| `qharness`（可信评测） | 四类假 LLM 桩 + 越权/PIT/污染/分布回归负向对照 | 原 `core/llm/fake_llm_stubs.py`（Q59 已删）| **G4 已落地 2026-12-15**：从 git 历史 `9fae95d^` 恢复至 `src/qharness/stubs.py`（原文照搬，测试工具生产零 import 不建 shim），守卫 `test_qharness_gate.py` 10 项（四类桩能力 + 四类护栏可失败断言 + 四类负向对照 + 零生产 import），在 `testpaths` 内 CI 必跑，全量 1384/5/0 |
| `qops`（运维） | run 身份、模式门控、成本、trace、调度 | `core/runmode,run_identity,ops` + `run_agent_cycle.py` 顶层装配 | **G5 已落地 2026-12-15**：7 文件（runmode/run_identity/research_mode + ops/{run_context,run_lifecycle,cost_benefit_feedback}）迁入 `src/qops/`，旧路径 7 shim 动态转发（`__getattr__` + `__dict__` 镜像），子进程验证对象同一 + core.llm 反向 import 解析到真相源；守卫 `test_qops_topology.py` 4 项（真相源非空壳/零上层 q* import/合成反向 import 负向对照/G5 判据 STUB 成本 Unavailable + 模式门控拒），全量 1388/5/0。过渡态保留对 `core.llm.cost_tracker`/`core.observability.tracer` 两处横切辅助的向下依赖（不属任何 q* 层、被 LLM/网络层共享，纳入包会引入新循环）；**Q91 组合根已收编 2026-12-15**：`scripts/run_agent_cycle.py` 实现迁入 `src/qops/composition_root.py`，脚本降为 sys.path 引导 + 显式 re-export shim；内部改直引 qledger/qops/qagents/qorchestrator 真相源，入口层作为 qops「零上层 q* import」的唯一按文件名钉死例外；4 项组合根守卫 + 两冷启动顺序验证，全量 1416/5/0 |

**依赖方向**：`qdata/qpanel/qstats → qledger → qkernel → {qagents, qverdict} →
qorchestrator → qops`，`qharness` 横切所有层（只读注入 + 负向对照）。
任何层不得 import 上层，不能只写在 README 里。原设计稿时点这条守卫不存在，
生产代码有 8 处 core→main_tier 反向 import（`core/dsl/dsl_checker.py:16`、
`core/intake/narrative_intake.py:26,29`、`core/llm/fake_llm_stubs.py:38` 等）。
**2026-12-14 已补**：新增 `tests/architecture/test_layer_dependencies.py`（2 项），
用与 §6 一致的四类解析扫描直接静态边，把 Q59 删除后的**实测 10 条反向边冻结为
受控例外**（新增即红、修复也须显式改清单；合成 `core → main_tier` 违规的负向对照
证明检测器不是恒真）。冻结清单构成：`FailureType` ×5（`core/dsl/dsl_checker.py:16`、
`core/dsl/result.py:12`、`core/executor/{docker_executor.py:39,result.py:12,
subprocess_executor.py:25}`）、`core/intake/narrative_intake.py:26,29` ×2、
`core/research/research_policy.py:15 → ablation/regime_split` ×1、
`main_tier/l4_sandbox/sandbox.py:202 → ablation/regime_split` ×1、
`main_tier/l7_agent_evolution/mde_provider.py:8 → ablation/efficacy_budget` ×1。
原记录的 `core/llm/fake_llm_stubs.py:38` 已随 Q59 第二档删除，不再是现存违规。
**本批不改这些反向边**：`FailureType`/`Narrative`/`MarketRegime`/`EfficacyBudgetRegistry`
是仍定义在高层、被低层引用的领域类型，迁回 core 会改 import 路径与调用方，
属 G0 目标态，不是低成本的零行为变更档。目标拓扑里的物理分层禁止仍是 G0 能力。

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
  进化侧只读连接（`sqlite_event_log.py:110,232-268`）。**库机制已落地，可搬。**
- N 由系统派生 → LLM 契约 schema **没有 N 字段**；`qledger.trials` 只经
  `TrialRecorder` 写入（v2 §2.2，Q81 验证门面层是有效落点）。**门面已落地，可搬。**
- 评估锚点一等键 → `qledger.scores.experiment_id` 必填，跨锚点比较在类型层抛错。
  **Q59 第三批已接线**：`core/experiment_anchor.py` 从 git 历史恢复，组合根
  `build_experiment_anchor()` 用数据指纹/包版本/provider+实际 model/冻结 prompt
  与阈值哈希/seed 构造，经契约白名单进 ctx，`orchestrator._l7_learning_write_cycle`
  传给 `NightlyGrader.grade(anchor=)`，只由锚点派生 `experiment_id` 写 `scores`。
  不传锚点的直接调用仍只写事件、不落派生表（负向对照）。
- 裁判物理隔离 → `qverdict` 独立进程/权限/import，不共享进化侧符号。
  **Q59 第三批已接线**：`core/invariant/referee_isolate.py` 恢复；编排器默认用
  `IsolatedReferee().run_in_subprocess()` 对叙事证据投票，判定 dict 传评分写口，
  以 `action=referee`/`referee=角色`/`verdict=admitted|rejected`/`score_id` 写
  `decisions`；判定类型无分数字段且不参与分数合成（负向对照锁死）。
- 三态语义 → `qpanel` 的 `Some/Missing/Unavailable` 贯穿数据、回测与成本
  （v2 §2.5；`quant_panel/tristate.py`）。**中立包已落地，可搬。**
- 运维门面（run 身份 / 模式门控 / 成本 / trace）→ `qops` 组合根从脚本回收到包内。
  **Q59 第三批已接线**：`core/ops/` 4f/669L 恢复并把 `quant_swarm.core.tristate`
  import 改到中立包；组合根构造 `RunContext`（close 写运行摘要）、每轮用
  `RunCheckpoint(FULL_RUN_STAGES)` 落 MINE→GRADE→PROMOTE 恢复点、
  `CostBenefitFeedback.evaluate()` 写成本收益决策。门面必须在 READ_ONLY 写屏障
  之后构造——此前顺序错误导致零 append 回归 +2 条事件，已加静态守卫。

> **Q59 第二档现场更新（2026-12-14）**：上述 `experiment_anchor.py`、
> `referee_isolate.py`、`core/ops/` 三项已被判定生产不可达，测试迁至
> `archive/q59_dead_code_tests/` 后从源码树删除。以上文字保留为**删除前诊断**；
> 目标态不变，但 G0/G3/G5 的接线改为**从零重建组件**，不再是"把已有文件接进写口"。
> 中立包 `quant_panel/tristate.py` 不在删除清单，仍可搬。

### 3.5 搬迁矩阵（从现状到目标）

**动作排序原则**（据 2026-12-14 三方评估复核，Q88）：按「可证明零行为变更」程度降序——
删零引用死链 > 改文档 > 整包搬（改 import + 迁测试）> 从零接线。删死代码之所以
排第一，是因为没有任何生产路径能到达它，风险可被静态闭包证明为零；把它放到最后
会让「模块目录存在 = 能力在用」的误读贯穿整个重装配过程。

| 现状 | 目标 | 动作 | 理由（出处） |
|---|---|---|---|
| **①a 已删（2026-12-14 Q59 首档）：9 文件 / 1,153 行** | 不进任何目标包 | **删（已完成，零行为变更）** | 测试闭包（从全部 216 测试文件出发的传递 import）判定零引用，是 64f 中唯一可安全直删的子集：`ablation/research_policy_ablation` 84L、`core/portfolio/regime_aware_weighting` 138L、`l2_agents/{agent_registry 49,output_governor 105,runtime_engine 203,tool_layer 98}`、`l3_evolution/subset_selector` 140L、`orchestration/{factor_yield_pipeline 197,paper_trading_stub 139}`。守卫 `test_dead_code_guard.py` 7 项全绿（含 narrator 负向对照）；STUB 12 步 Saga exit=0；全量 1513/6/0 零回归 |
| **①b 已删（2026-12-14 Q59 第二档）：55 文件 / 6,344 行** | 不进任何目标包 | **先迁测试，再删（已完成）** | 生产入口不可达，但 44 个测试文件（函数级实测 300 个 test* 函数）经传递 import 触达全部 55 模块。按「拆分后归档」口径：28 个纯死代码测试整档 `git mv`；16 个混合文件归档原稿后从主套件删掉 44 个死依赖用例、保留 69 个不依赖死模块的用例（定向 68 passed / 1 skipped）。再 `git rm` 55 文件；`archive/q59_dead_code_tests/` 不在 pytest `testpaths` 内，守卫锁定主套件零引用。原 `DEFERRED_DEAD` 声明并入删除清单 |
| `core/event_log` JSONL 备份读取器 | 不进 qledger | **删** | 生产 DI 目标已改 SQLite，JSONL 仅兼容夹具（v2 §7.1） |
| `README.md:270/336/408/409/413` 等过时描述 | ADR + 单一真相源 | **② 改** | 三个路径已不存在 + 文件锁口径过时（§1.2 症状 4）；漂移本身就是 H1 要消除的风险 |
| `quant_panel` / `quant_ingest` / `quant_stats` | qpanel/qdata/qstats | **③ 整包搬**（G1a qstats、G1b qpanel、G1c qdata 已完成 2026-12-15） | 已零反向依赖，7+ 项独立性断言（README:113,406）；白纸不重写已正确部分。**G1a**：`quant_stats`→`qstats`（8 文件真相源 + 旧薄 shim + core/stats 7 shim 改指 qstats），守卫 `test_qstats_topology.py` 5 项；**G1b**：`quant_panel`→`qpanel`（10 文件真相源 + 旧薄 shim），守卫 `test_qpanel_topology.py` 4 项；**G1c**：`quant_ingest`→`qdata`（29 文件真相源 + 旧薄 shim，内部依赖改 qpanel），守卫 `test_qdata_topology.py` 5 项，全量 1366/5/0 零回归；**G0a**：qledger 地基 hash+锚点 2 模块迁入（4 守卫），全量 1370/5/0；**G0b**：event_log(9)+effect(10)+events+trial_counter+trial_recorder 迁入 qledger 子包（3 守卫，qledger 可独立 import），全量 1373/5/0；G0b 同时把 events 真相源迁入 qledger 闭合依赖环（否则 qledger 无法独立 import），core/events 留 shim；死代码守卫 `ALL` 保持仅 quant_swarm（扩展 q* 会误判 39 模块），11 个 strangler 兼容 shim 登记白名单 + 防漂移守卫（+1），全量 1374/5/0；G0 地基完成 |
| `core/effect/{key,event_meta,state,llm_replay,trial_replay,tool_replay,state_replay,recovery}` | qledger + qorchestrator 的 Effect 子系统 | **搬并上升为必填装配** | 四批实测同源 fold 成立（Q80–Q85、Q87）；当前可选注入是过渡缝 |
| `orchestration/orchestrator.py` 12 步 action | qorchestrator 步骤定义 | **保留顺序与因果，重写 ctx 装配** | 12 步线性是 Saga 语义（Q69）；ctx 里 panel/llm 等服务对象应由组合根注入，不进 state（Q78） |
| `scripts/` 48 个 ETL 脚本 | qdata CLI | **不收编（Q93 实测结论；Q92 曾列条件项）** | Q93 补齐脚本级测试 5 守卫（结构/--help 冒烟 38 个/路径自举/生产隔离/负向对照，全量 +5 至 1421/5/0），消除了 Q92 的「零测试覆盖」阻塞。但实测确认更深阻塞不可解：48 脚本全是一次性数据迁移/真机补数/外部 API 冒烟/WSL2 校验工具，带硬编码 `D:/quant_data` 路径、API key、外部服务绑定，迁入包内仍**无法随版本发布**（原始收益不成立），且 29/48 `__file__` 路径语义 + 30/48 真机依赖使零行为变更无法证明。保持脚本在 `scripts/` 原位。非 argparse 的 6 个脚本中，Q93 曾记为「6 个自身 bug、真机环境 bug 不盲改」；**Q94 据实测纠正**：其中 `smoke_l7`/`smoke_llm_main` 的 `create_llm_client()` 缺必填 `event_log` 是无环境依赖的确定性 TypeError（已修，+守卫），`verify_gvisor_*` 是 docker 环境前提未守（已加前置断言，误跑给清晰指引而非 AttributeError），另 2 个非 argparse 脚本是设计如此非 bug。真机 API 调用仍不在本机冒充跑通。出处：台账 Q92/Q93/Q94 |
| **Q59 已接线项**（目标拓扑归 G0/G3/G5）：分层守卫、锚点进写口、裁判独立进程、`core/ops` 运维门面 | 当前拓扑已闭合；目标拓扑仍须重装配 | **④ 接线（已完成于当前拓扑）** | 六个模块从 git 历史恢复并接真实写口（§3.4），12 项接线守卫 + 静态删除/分层守卫；目标拓扑的物理分层禁止仍属 G0 |

**删除守卫（第 1、2 条都是守卫，缺一不可；第 3 条是连带清理）**——本节 ① 的
「可证明零行为变更」成立的前提；Q59 两批删档均已逐条落地：

1. **静态（已建成）**：`tests/architecture/test_dead_code_guard.py`（8 项）固化 §6
   四类解析闭包。含负向对照 `test_naive_closure_would_kill_narrator`——只用初稿两类
   解析必然把活代码 `narrator.py` 判死，证明守卫能抓住 Q88 初稿的错误；
   `test_declared_dead_modules_are_proven_unreachable` 对两批 64 模块（第三批恢复
   6 个后声明 58 个）逐个验证生产不可达；`test_no_production_import_of_deleted`
   删除后防复活引用；`test_no_active_test_imports_deleted`（主套件 import 闭包
   不得触达已删模块）与 `test_archived_tests_are_outside_active_suite`（归档
   39 文件留在 `testpaths` 外，第三批迁回 5 个测试文件）。
   第二档删除前 7 passed / 1 预期红（`test_no_deleted_module_present` 检出 55 文件仍在），
   删除后 8 passed。分层守卫另见 `tests/architecture/test_layer_dependencies.py`（2 项，
   §3.2）：冻结 10 条现存反向边，新增/修复均须显式改清单，合成违规负向对照；
   冻结而非消除的理由是领域类型归属属 G0 目标态（本批零生产变更）。
2. **动态（已跑通）**：删后与接线后 STUB 12 步 Saga `--synthetic --rounds 1` 均
   exit=0（N=9）；全量 pytest **1352 passed / 5 skipped / 0 failed** =
   1513 − 231 迁出用例 + 1 删除守卫 + 2 分层守卫 + 54 迁回用例 + 12 接线守卫。
   中途真实捕获并修复一次回归：运维门面在 READ_ONLY 写屏障之前构造，
   `close/evaluate` 绕过屏障追加 2 条事件；移到屏障后并加静态守卫。
3. **连带清理（第二档已处理）**：`main_tier/l1_favor/__init__.py` 的 PEP 562 `_LAZY`
   与 `__all__` 中 `FavorLayer/FactorGate/FavorResult` 已移除——它们指向已删模块；
   `core/config.py:376,382`、`core/role_taxonomy.py:42`、`llm_client.py:121`、
   `core/events.py:302-303` 中的 `"semantic_probe"` 是**角色名/事件名**而非模块引用
   （角色分类仍被存活的 `test_semantic_probe_reposition.py` 2 项断言保护），保持不动。

**归档代价（明示）**：随模块删除，其专用守卫退出默认套件共 231 用例；第三批
接线时已把 `experiment_anchor` 8 项、`referee_isolate` 7 项（原主套件留 1 项）、
`run_lifecycle` 18 项、`cost_benefit_feedback` 11 项、`run_context` 10 项迁回
主套件，归档余 39 文件。其余 `version_truth` 9、`projection_governance` 6、
`guardrail_integrity` 6、`governance_reachability` 7、`tristate` 12 等仍归档；
目标拓扑 G0/G3/G5 重建时必须**另写新守卫**，归档原文仅是历史规格，不构成
当前防漂移保护。这是用户选择「拆分后归档」而非「随代码迁进新包」的明确代价。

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

### 5.2 决策：是否启动 G0–G5 重装配（Q59 选项 1 三步已完成；选项 2 留档，3–4 未拍板）

决策清单（按代价从低到高；2026-12-14 据三方评估复核 Q88 补入选项 1——
原三选项是「不动 / 大面积搬 / 全量 generator 化」的假三分，漏了代价最低、
收益最确定的增量一档。用户 18:17「先按已确认的 19.5% 定下来，赶紧一步步实现代码」
→ 选项 1 的删档已启动，见下方状态）：

1. **删死代码 + 补守卫 + 接线三项（推荐先做，零/低行为变更）**：
   - 删：§0 实测的 64 文件 / 7,497 行生产不可达链，按 §3.5「删除守卫」两条
     （静态四类解析 + 动态 STUB Saga 与全量 pytest）逐组钉死后删除。
     Q88 初稿的 103f/11,194L 已作废（漏解析三类 import，含活代码
     `l1_favor/narrator.py`，见 §0 口径纠偏）；
   - 补守卫：已建 `core ← main_tier ← orchestration` 分层静态断言（§3.2，
     原 8 处反向 import 在盲区；现冻结删除后的 10 条实测反向边，含四类解析与
     合成违规负向对照；物理分层禁止仍属 G0）；
   - 接线（已完成）：从 git 历史恢复 `experiment_anchor.py`/`referee_isolate.py`/
     `core/ops/` 六个模块并**接进真实写口**（不是只恢复库）；锚点→scores、
     裁判子进程判定→decisions、运维门面→组合根。三件在目标拓扑里归 G0/G3/G5，
     但当前拓扑的纪律缺口已闭合；目标拓扑的物理分层仍属后续重装配。
   三步均可沿用 Q87 的「可选注入 + 负向对照 + 全量零回归」做法逐批收口，
   每步独立可回滚，不需要动消融基线。
   **进度（2026-12-14）**：三步全部完成——删档两批 64f/7,497L；补守卫（删除 8 项 +
   分层 2 项）；接线第三批恢复 6 模块 + 迁回 5 测试文件（54 用例）+ 新增 12 项接线守卫，
   全量 **1352 passed / 5 skipped / 0 failed**，STUB 12 步 Saga exit=0（N=9）。
   目标拓扑 G0–G5 未启动，按选项 2 留档。
2. **暂不启动重装配，把本文当目标态留档**：Q79–Q87 九批已证明同类纪律能增量落地，
   generator 化要动消融基线（Q59 已记代价），边际收益递减。此选项与选项 1
   不互斥——建议至少做选项 1 再留档。
3. **只做 G0–G2 的「重装配」**：把已落地的 Effect/事实源整包搬成目标拓扑，
   不改研究行为；风险最低但仍是大面积 import 与测试迁移。
4. **完整 generator 化**：引入 Durable Runtime（Q53 的 Temporal 路线），
   需重做 12 步协议与消融基线；本文不推荐在当下启动。

**本文建议（2026-12-14 时点，已由下文 Q89 推翻）**：选项 1 三步（删档 64f、
静态/分层守卫、三件接线）全部完成；当时建议按选项 2 把目标拓扑留档、不启动
3/4，只有出现「Effect 逐点接线仍漏」的实测证据才升级到 G0–G2 重装配或 generator
化。Q59 当时结论为「选项 1 完成并收口」。该时点台账 `docs/discussion_ledger.md`
Q1–Q88 全部闭合（含原 PARTIAL 的 Q53 按路线①「维持自研、中层语义债由
Q52/Q87/Q59 补齐」收口）——「全闭合」仅指当时边界内无未决项，不等于目标拓扑
已实现；G0–G5 重装配与 generator 化在该时点仍是未启动的目标态。

**实施进度（2026-12-15，Q89）**：用户明确「启动 G0–G5，分批落地并逐批测试」，
推翻本节的「暂不启动」建议。采用 strangler 渐进式——新 q* 包为真相源 + 旧路径
薄 shim 转发，按 §3.5 动作排序原则（可证明零行为变更降序）与依赖图从底到顶分批：
① G1a `qstats` → ② G1b `qpanel` → ③ G1c `qdata` → ④ G0 `qledger` →
⑤ G4 `qharness`（2026-12-15 完成：四类桩从历史恢复 + 10 门禁守卫 + CI 必跑，全量 1384/5/0）；⑥ G5 `qops`（2026-12-15 完成：7 运维文件迁入 + 7 旧路径 shim + 4 拓扑守卫，全量 1388/5/0；Q90 按依赖闭包择最低风险批次）；⑦ G3 `qverdict` 首段（2026-12-15 完成：6 裁判/血统文件迁入 + 7 旧 shim + 4 拓扑守卫，TYPE_CHECKING/惰性聚合破 core 急切 re-export 环，全量 1392/5/0）；⑧ G2 `qkernel`（2026-12-15 两段完成：cost 6 文件 + 38 文件闭包迁入，38 旧 shim + 4 拓扑守卫，5 条跨层反向边消除，全量 1396/5/0）；⑨ G3 `qagents`（2026-12-15 完成：4 角色子包 33 文件迁入 + 33 旧 shim + 4 拓扑守卫，顶层急切反射改 PEP 562 惰性聚合破 import 时环，全量 1400/5/0）；⑩ G2 收尾 `qkernel/l4_sandbox`（2026-12-15 完成：2 文件迁入 + 2 旧 shim + 4 拓扑守卫，惰性 `qops` 破冷启动环，全量 1404/5/0）；⑪ G3 收尾 `qorchestrator`（2026-12-15 完成：4 文件迁入 + 4 旧 shim + 4 拓扑守卫，静态 monkeypatch/路径扫描改指真相源，全量 1408/5/0）；⑫ `core/invariant`（2026-12-15 完成：hash 原语已在 qledger，diff/violation/version/registry 4 文件迁入 qverdict + 4 旧 shim + 4 拓扑守卫，registry 函数内延迟取 INVARIANT_CORE 破环，全量 1412/5/0）。⑬ `qops.composition_root`（2026-12-15 完成：Q91 把生产组合根从脚本收编到 qops 包内，脚本留 shim；入口层装配 qledger/qops/qagents/qorchestrator 四层，作为 qops 零反向依赖守卫的唯一显式例外；4 项拓扑守卫 + 两冷启动顺序 + CLI shim 判据，全量 1416/5/0）。至此 G0–G5 物理重装配与组合根收编全部落地；generator 化（选项 4 / Q53 Temporal
路线）按 Q53 路线①结论不启动（维持自研、不引入框架），仅当出现新的「Effect
逐点接线仍漏」实测证据才重开评估。`scripts/` 48 个 ETL 脚本收编 qdata CLI 按
Q92 决策暂不启动（29/48 钉死 `scripts/` 层级、30/48 依赖真机数据源、零测试覆盖，
无法用 STUB 证明零行为变更）；重开条件为先补 STUB 数据源与脚本级测试。
每批出口判据（§3.6）+ 物理依赖方向守卫 + 旧 shim 同一性 + 全量 pytest 零回归 +
STUB Saga exit=0 + commit。

**真实流程端到端验证（2026-12-15，Q95）**：重装配后首次用真实 fused 数据
（`D:/quant_data/parquet/fused/`，窗口 `2025-01-02 ~ 2025-06-30` 共 117 交易日、
估值/资金流齐全）+ 真机 LLM（DEEPSEEK/DASHSCOPE）跑通完整 12 步 Saga，exit=0。
这条路径暴露了合成数据/STUB 从不触发的 6 个生产 bug，均已据实测处置：两个
executor 的 `datetime64[D]`/date JSON 序列化、沙箱对非数值日期字段跳过、
`RateLimiter` 与 `httpx.AsyncClient` 跨 `asyncio.run` 事件循环重建（真机多轮
同步调用必现 `Event loop is closed`）、`CODEGEN_FAILED` 失败 traceback 可观测；
另给 4 个 agent prompt 补 schema 类型说明曾让首个真机因子跑通回测，但因改变
请求指纹、破坏 replay 幂等而不变量，按零行为变更纪律回退。最终保留 5 项修复
+ 7 项守卫，全量 1431/5/0。结论：真机 backtested=0 属模型结构化输出质量/
token 预算问题（非代码 bug），链路本身可用——Q95 已用 1 个合法因子证明端到端可达。

### 5.3 不做的与不承诺的

- **不做**：技能市场/自动发现/自动生成、涌现式蜂群、Agent 改契约层与工具白名单
  （README:433-437；v2 §8）。
- **不承诺兼容**：Q74 已裁定 greenfield 无存量库兼容，不做迁移双轨；历史 JSONL 仅留档。
- **写屏障的边界**：detached Event 只在 READ_ONLY 的一次性重建中供内存投影续用，
  不得写库、不得作为事实引用；off/RESUME 完全不经过该层。

---

## 6. 附录：可达性闭包复算脚本（§0 / §3.5 数字的真相源）

§0 的 302 / 237 / 65 / 64 与 §3.5 的逐组清单均由下述脚本产出。判据是「从唯一生产
入口 `scripts/run_agent_cycle.py` 出发的静态 import 闭包」，**解析四类**是本数字
区别于 Q88 初稿（103f/11,194L，已作废）的关键。运行方式：存为任意 `.py`，在仓库
根目录用 `.venv/Scripts/python.exe` 执行。行数口径为 `splitlines()`（与 §0 物理
规模一致；`cat | wc -l` 会少数无尾换行的文件，core 差 93 行）。

```python
"""生产可达性闭包复算。

判据：从唯一生产入口 scripts/run_agent_cycle.py 出发的静态 import 闭包。
解析四类：函数内惰性 import、相对 import、祖先包 __init__、
         PEP 562 _LAZY 表、importlib.import_module / __import__ 字面量。
"""
import ast
from pathlib import Path

SRC = Path("src")
ROOT = SRC / "quant_swarm"
ENTRY = Path("scripts/run_agent_cycle.py")
# 子进程调用（非 import 到达），静态闭包必然漏判，须人工排除
SUBPROCESS_INVOKED = {"quant_swarm.core.executor.sandbox_runner"}


def modname(p: Path) -> str:
    parts = list(p.relative_to(SRC).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


ALL = {modname(p): p for p in ROOT.rglob("*.py") if "tests" not in p.parts}


def lazy_table() -> dict:
    """抽各 __init__.py 的 _LAZY 映射 {("pkg", "Name"): "pkg.module"}。"""
    out = {}
    for m, p in ALL.items():
        if p.name != "__init__.py":
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for n in tree.body:
            if not (isinstance(n, ast.Assign)
                    and any(getattr(t, "id", "") == "_LAZY" for t in n.targets)):
                continue
            if not isinstance(n.value, ast.Dict):
                continue
            for k, v in zip(n.value.keys, n.value.values):
                if (isinstance(k, ast.Constant) and isinstance(v, ast.Tuple)
                        and len(v.elts) == 2
                        and all(isinstance(e, ast.Constant) for e in v.elts)):
                    out[(m, k.value)] = v.elts[0].value
    return out


LAZY = lazy_table()


def imports_of(p: Path) -> set:
    out = set()
    try:
        tree = ast.parse(p.read_text(encoding="utf-8"))
    except Exception:
        return out
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:                                  # 相对 import
                pkg = modname(p if p.name == "__init__.py" else p.parent)
                for _ in range(n.level - 1):
                    pkg = pkg.rsplit(".", 1)[0] if "." in pkg else pkg
                base = f"{pkg}.{base}" if base else pkg
            out.add(base)
            for a in n.names:
                out.add(f"{base}.{a.name}")
                if (base, a.name) in LAZY:              # PEP 562
                    out.add(LAZY[(base, a.name)])
        elif isinstance(n, ast.Call):                   # importlib 字面量
            name = getattr(n.func, "attr", getattr(n.func, "id", ""))
            if (name in ("import_module", "__import__") and n.args
                    and isinstance(n.args[0], ast.Constant)):
                out.add(n.args[0].value)
    return out


def resolve(name: str) -> set:
    """精确语义：只加存在的模块 + 祖先包（其 __init__ 会被执行），不加后代。"""
    hits = {name} if name in ALL else set()
    parts = name.split(".")
    for i in range(1, len(parts)):
        anc = ".".join(parts[:i])
        if anc in ALL:
            hits.add(anc)
    return hits


seen, stack = set(), []
for imp in imports_of(ENTRY):
    for m in resolve(imp):
        if m not in seen:
            seen.add(m)
            stack.append(m)
while stack:
    p = ALL.get(stack.pop())
    if p is None:
        continue
    for imp in imports_of(p):
        for m in resolve(imp):
            if m not in seen:
                seen.add(m)
                stack.append(m)


def sl(p: Path) -> int:
    return len(p.read_text(encoding="utf-8", errors="ignore").splitlines())


total = sum(sl(p) for p in ALL.values())
unreach = sorted(set(ALL) - seen)
unreach_lines = sum(sl(ALL[m]) for m in unreach)
dead = [m for m in unreach if m not in SUBPROCESS_INVOKED]
dead_lines = sum(sl(ALL[m]) for m in dead)

print(f"非测试 {len(ALL)}f / {total}L")
print(f"可达   {len(seen)}f / {total - unreach_lines}L")
print(f"不可达 {len(unreach)}f / {unreach_lines}L")
print(f"死代码 {len(dead)}f / {dead_lines}L = {dead_lines / total * 100:.1f}%")
for m in dead:
    print(f"  {sl(ALL[m]):5d}L  {m}")
```

**本脚本的已知边界（不要用它做超出判据的结论）**：

- 只覆盖静态 import；子进程/外部进程调用须人工排除（已排除 `sandbox_runner.py`）。
- `importlib.import_module(变量)` 只在变量来自 `_LAZY` 字面量表时才解析；其它动态
  形态仍会漏判——所以 §3.5「删除守卫」第 2 条（动态跑 Saga + 全量 pytest）不可省。
- 入口只取 `scripts/run_agent_cycle.py`；把 48 个 ETL 脚本或 `tests/` 当入口会让
  可达集更大、死代码更少，即本数字是死代码的**上界**。

