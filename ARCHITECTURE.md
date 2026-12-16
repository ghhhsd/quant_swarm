# ARCHITECTURE.md — 当前代码地图

> **定位**：这份文档回答“代码在哪、谁调谁、改哪里”。它是**代码地图**，不是设计白皮书，也不记录迁移史。
>
> **事实优先级**（冲突时从高到低）：
> 1. `src/q*/` 中的实现本身——唯一真相源；
> 2. `src/tests/`（测试宿主）、`src/skills/`（6 角色契约数据）、`src/qcommon/version.py`（版本号真相源）；
> 3. `docs/greenfield_refactor_design.md` + `docs/greenfield_architecture_layers_v2.md`（为什么这样拆）；
> 4. `README.md`（运行/基线口径）、`docs/architecture.md`（历史设计映射，非当前实现）。
>
> 本文只描述**当前代码怎么组织**；设计理念与取舍理由回到上述设计文档。

---

## 0. 一分钟看懂

这个项目做一件事：**让受治理的多 Agent 从 A 股面板数据里挖因子，并用可重放、可证伪的流水线阻止自欺欺人**。

它有两条独立的路：

| | 数据准备路（离线） | 研究执行路（在线） |
|---|---|---|
| 入口 | `scripts/fetch_*.py` / `scripts/build_*.py` | `python scripts/run_agent_cycle.py ...` |
| LLM | 不调用 | STUB 或 REAL 显式二选一 |
| 产物 | `D:/quant_data/raw/`、`D:/quant_data/parquet/fused_all/`（生产默认全量；fused/ 30 只可回退） | SQLite 事件库 + 因子/会话/技能投影 |
| 真相源 | 数据契约 + 窗口内源分区指纹（fused_all/fused 按 source_id 各自独立） | `qledger` 的 append-only SQLite 事实源 |

**三个必须记住的点**：

1. **事实源是 SQLite，不是根目录 JSONL。** 事件参数名仍叫 `--event-log`，但 `create_event_log()` 建的是 `qledger` 的 WAL + INSERT-only + 哈希链库（四表 `events` / `decisions` / `scores` / `trials`）。根目录 `.jsonl` 是旧备份/审计留档。
2. **生产代码 100% 在 `q*` 包，零转发层。** 所有代码直接 import `qledger` / `qkernel` / `qagents` / `qorchestrator` / `qops`；不存在 re-export shim，也不存在第二实现。
3. **“落库” = 写事件/决策/评分/试验 + 更新投影。** 没有 MySQL/PostgreSQL 业务库；因子状态、会话记忆、技能状态都能从事件流重算。

---

## 1. 总体运行图

```text
[离线数据路]
scripts/fetch_*.py ──▶ D:/quant_data/raw/
scripts/build_*.py  ──▶ D:/quant_data/parquet/fused_all/   ← 生产默认（全市场 ~5576 只）
                              │                          （fused/ 30 只可由 --source-id fused 回退）
                              ▼
                     qdata.load_fused_panel(root, window, source_id)
                     qpanel.Panel（三态 + provenance + artifact_id）
                              │
                              ▼
[在线研究路]
scripts/run_agent_cycle.py  ← 入口
        │
        ▼
qops.composition_root.main()
   ├─ qledger.create_event_log()          # SQLite 事实源
   ├─ qops.RunIdentity / research_mode    # 窗口、指纹、run_id、FORMAL/EXPLORATORY
   ├─ qledger.ReplayContexts              # off / RESUME / READ_ONLY
   ├─ qops.RunContext / RunCheckpoint     # 成本、trace、阶段恢复点
   ├─ build_llm()                         # StubLLMClient 或 AuditedLLMClient
   ├─ qagents.skill.SkillLoader           # 从 src/skills 加载 6 角色契约
   └─ qorchestrator.Orchestrator          # 12 步 Saga
              │
              ├──▶ qagents（L0/L1/L2/L7 + l5_vag + l6_skillstore + ablation 编排）  调 LLM，产出假设/编码/反思
              ├──▶ qkernel（DSL/沙箱/回测/成本/组合 + 统计/研究策略纯原语）确定性执行
              ├──▶ qverdict（裁判、漂移、血统、不变量）独立判定，不产分数
              └──▶ qledger 写事件/决策/评分/试验
                       │
                       ▼
              qledger.memory / qledger.session / qagents.l7.skill_state_tracker
              （投影视图，可删、可从事件流重建）
```

### 1.1 生产入口

```bash
# STUB：默认，真跑 12 步但不发 HTTP；STUB 产物不计 N、不晋升
python scripts/run_agent_cycle.py --synthetic --rounds 1

# 真实 fused + STUB 后端：窗口必填
python scripts/run_agent_cycle.py --data-root D:/quant_data \
  --start-date 2025-01-02 --end-date 2025-06-30 --rounds 1

# 真机 LLM：需 .env 中 provider 密钥，未就绪直接拒，不降级
python scripts/run_agent_cycle.py --real ...

# 只读重建 / 续跑
python scripts/run_agent_cycle.py --replay-mode RESUME --resume-run-id <id> ...
python scripts/run_agent_cycle.py --replay-mode READ_ONLY --resume-run-id <id> ...
```

`python -m qops.composition_root` 与脚本入口等价。

### 1.2 12 步 Saga（`src/qorchestrator/orchestrator.py`）

| # | 阶段 | 当前真相源落点 | 作用 |
|---|---|---|---|
| 1 | `l0_freeze_and_invariants` | `qagents.l7_agent_evolution.frozen_params` + `qledger.config/threshold_commit` + `qverdict` | 冻结阈值/不变量，开局定规矩 |
| 2 | `l1_research_policy` | `qkernel.research.research_policy` | 确定性方向打分，不调 LLM |
| 3 | `l1_narrator` | `qagents.Narrator` + `qledger.intake` | 把方向变成可证伪叙事，写预承诺哈希 |
| 4 | `l1_proxy_screen` | `qagents.l5_vag.proxy_screener` + `qledger.trial_counter` | 便宜代理打分，先粗筛并计 N |
| 5 | `l2_agent_coding` | `qagents.MultiAgentNetwork`（analyst → debate → plan → codegen） | 产出受限 DSL 表达式 |
| 6 | `l4_sandbox_and_backtest` | `qkernel.l4_sandbox.sandbox` + `qkernel.FactorEvaluator` + `qkernel.backtest` | AST/语义/契约检查 → 沙箱求值 → 指标 |
| 7 | `l5_invariant_referees` | `qverdict.InvariantRefereePanel` / `referee_isolate` | 裁判三票，子进程判定，不产分数 |
| 8 | `l5_vag_gate` | `qagents.l5_vag.gate` + `qkernel.PortfolioBuilder` | BH-FDR / DSR / NW / 经济性 / 多样性 |
| 9 | `l5_ablation` | `qagents.ablation.runner` + `qkernel.ablation.efficacy_budget` | 消融对照，判断机制是否真有用 |
| 10 | `l6_shadow` | `qagents.l6_skillstore.skill_store` + `qagents.skill.loader` | 影子观察，只写不读 |
| 11 | `l6_promotion` | `qagents.l6_skillstore.factor_lifecycle` + `qledger.memory.factor_memory` + `qverdict.LineageGraph` | CANDIDATE→SHADOW→ACTIVE 状态机 |
| 12 | `l7_evolution_tick` | `qagents.NightlyGrader` / `QuarterlyReflector` + `qagents.l7_agent_evolution` | 夜间评分/反思/提示词门控，写 Learnings |

`qagents.l3_evolution` 不是第 13 步；它是被 L5/L6 调用的能力库。

---

## 2. 包地图：12 个 q* 真相源包

| 包 | 职责 | 关键文件 |
|---|---|---|
| **`qstats`** | 纯统计函数，零上层依赖 | `bh_fdr.py`、`deflated_sharpe.py`、`pbo.py`、`newey_west.py`、`denoise.py`、`pvalue.py` |
| **`qpanel`** | 强类型 Panel、三态、口径视图、研究模式 | `panel.py`、`tristate.py`、`caliber_view.py`、`research_mode.py`、`reader.py`、`artifact.py` |
| **`qdata`** | 数据接入、落盘布局、fused 单表读取 | `layout.py`、`registry.py`、`fused_panel.py`、`ingest.py`、`*_source.py`、`atomic_replace.py`、`file_lock.py` |
| **`qledger`** | 唯一事实源 + Effect 记账 + 投影 | `event_log/sqlite_event_log.py`、`effect/{key,state,recovery,llm_replay,trial_replay,tool_replay}.py`、`events.py`、`trial_counter.py`、`trial_recorder.py`、`memory/`、`session/`、`intake/`、`config/`、`threshold_commit/`、`taxonomy/`、`stats/`、`observability/` |
| **`qkernel`** | DSL、沙箱、回测、成本、组合、统计/研究纯原语 | `dsl/{functions,ast_layer,dsl_checker}.py`、`executor/`、`backtest/`、`cost/`、`portfolio/`、`l4_sandbox/sandbox.py`、`features/`、`research/research_policy.py`、`ablation/` |
| **`qagents`** | L0 配额、L1 叙事、L2 编码、L7 反思、L5 门控、L6 生命周期、消融编排 | `l0_governance/`、`l1_favor/narrator.py`、`l2_agents/{network,analyst,debate,plan,codegen,schema,base_agent}.py`、`l7_agent_evolution/`、`l5_vag/`、`l6_skillstore/`、`ablation/`、`skill/`、`tool/`、`l3_evolution/` |
| **`qverdict`** | 裁判、不变量、漂移、血统；不产分数 | `referee_panel.py`、`referee_isolate.py`、`judge_lineage.py`、`invariant/`、`drift/sentinel.py`、`lineage/` |
| **`qorchestrator`** | 控制流：12 步 Saga、契约、单轮入口 | `orchestrator.py`、`contract.py`、`run_single_round.py` |
| **`qharness`** | 四类假 LLM 桩 + 负向对照门禁 | `stubs.py`（测试专用，不进生产依赖图） |
| **`qcommon`** | 跨层中立领域类型 + 版本号 | `role_taxonomy.py`、`version.py` |
| **`qllm`** | LLM 调用统一收口：路由、限流、成本、快照、防御性解析、审计客户端 | `audited_client.py`、`routing.py`、`defensive_parser.py`、`cost_tracker.py`、`rate_limiter.py`、`config.py` |
| **`qops`** | 运维门面与生产组合根 | `composition_root.py`、`runmode.py`、`run_identity.py`、`research_mode.py`、`ops/{run_context,run_lifecycle,cost_benefit_feedback}.py` |

**依赖方向**：

```text
qcommon / qstats / qpanel / qdata
          │
          ▼
       qledger
          │
          ├──▶ qllm ──▶ qagents
          │
          ▼
       qkernel
          │
          ├──▶ qverdict
          │
          ▼
     qorchestrator
          │
          ▼
         qops
qharness 横切（只读注入 + 负向对照，不进生产依赖图）
```

方向由 `src/tests/architecture/test_q*_topology.py` 与 `test_layer_dependencies.py` 静态守卫；新增反向 import 会红，修复既有例外要显式改清单。跨层业务耦合（如 `qkernel.l4_sandbox → qops.runmode`、`qagents.l0 → qops.research_mode`）按既有“受控例外登记”机制显式登记在对应拓扑守卫。

---

## 3. 事实源、Effect 与重放

```text
qledger.event_log.SqliteEventLog
  ├─ events      append-only；content_hash + prev_id 哈希链；events_view + INSTEAD OF 触发器保证 INSERT-only
  ├─ decisions   裁判判定，引用 score_id；生产者不是进化侧
  ├─ scores      评分，experiment_id 必填（无锚点拒收）
  └─ trials      N 的唯一记数表，只经 TrialRecorder 受限写口

checkpoint / FactorMemory / SessionManager / SkillStateTracker
  └─ 都是投影：可删、可从事件流 fold 重建、位点可验
```

**Effect 统一语义**：每个不确定性动作先算内容寻址 `effect_key`（不含步号）。命中读回，未命中才执行并落事件。

| 种类 | 落点 | 判定位置 |
|---|---|---|
| LLM | `qledger.effect.llm_replay` | `AuditedLLMClient.complete()` 调用前，按请求指纹预判定 |
| N / trial | `qledger.effect.trial_replay` | 记账门面，命中即不记账，FDR 分母不可倒退 |
| Tool | `qledger.effect.tool_replay` | pure / idempotent-key / executed-record / unreplayable 三选一 |
| 状态写 | `qledger.effect.state_replay` | FSM / skill / memory 写口命中跳过 append |

`RESUME` 与 `READ_ONLY` 共用 `ReplayContexts.from_event_log()` 的同一 fold；区别只在未命中时“执行+落事件”还是“抛停+零 append”。`READ_ONLY` 在组合根装 `ReadOnlyEventLog` 写屏障，闭合 Saga 审计事件绕过四类 context 的缺口。

---

## 4. LLM 调用与约束传达链

所有 LLM 调用走 `qllm.AuditedLLMClient`，一处收口：冻结角色路由、限流、熔断、成本闸门、请求/响应快照、防御性解析、实验锚点血统。

### 4.1 约束的单一真相源

```text
schema（qagents.l2_agents.schema）
  ├─ DefensiveParser / validate_schema 用它本地校验
  └─ schema_contract_text(schema) → BaseAgent._system_contract() → system message

DSL 白名单（qkernel.dsl.functions）
  ├─ ALLOWED_FUNCS / ALLOWED_FIELDS / EXTENDED_ALLOWED_FIELDS 供 AST 校验
  └─ dsl_contract_text() → CodegenAgent._system_contract() → system message
```

- `qagents/l2_agents/base_agent.py`：`_system_contract(schema)` 把 enum/type/range/minItems 文本化进 system；用户内容仍包在 `<untrusted_data>` 内。
- `qagents/l2_agents/codegen.py`：覆盖 `_system_contract` 追加 DSL 符号全集；AST 拒绝后把错误原因 + 符号全集回灌重试一次；`max_tokens=1024`。
- `qagents/l2_agents/debate.py`：`max_tokens=2048`，避免结构化输出在 token 预算处截断。
- `qkernel/dsl/functions.py::dsl_contract_text()`：从白名单常量生成确定性文本；排序固定，保证请求指纹与 replay 幂等。
- `qagents/l2_agents/schema.py`：可选字段 `null` 与缺省等价；必填字段仍严格拒绝。
- `qllm/defensive_parser.py`：与 schema 侧同口径归一化，只做有限容错。

校验器接受的符号集合与模型看到的清单同源。`CODEGEN_FAILED` 事件的完整语义与失败分类见本文 §6 与 `docs/discussion_ledger.md`。

### 4.2 成本闸门

`AuditedLLMClient.complete()` 在真实 HTTP 前调用 `CostTracker.check()`；超限写 `COST_BUDGET_EXCEEDED` 并拒发，不降级、不切 provider。`scripts/smoke_connectivity.py` 的探测模型与生产 pinned model 对齐，避免“探测通过、生产失败”。

---

## 5. 依赖纪律

- **唯一真相源，零 shim**：所有生产代码只在 q* 包；禁止以“兼容”名义恢复转发层。
- **新代码禁止反向 import 上层**：静态守卫锁定当前例外清单；新增反向边会红。
- **stub 不产真账**：`RunMode.STUB` 下成本标 `Unavailable`、不计 N、不 promotion；`--real` 无密钥直接拒。
- **事件名不改字面量**：新增事件类型登记到 `qledger.events`，避免“字符串分裂”。
- **Skill 契约受保护**：`src/skills/<role>/{SKILL.md,spec.yaml,golden_cases.yaml}` 只能人工改；自动机制只能改 Learnings。

---

## 6. `CODEGEN_FAILED` 的语义与失败分类

`qorchestrator/orchestrator.py::_l2_agent_coding` 把 `qagents.MultiAgentNetwork.run()` 抛出的**任何异常**统一记为 `CODEGEN_FAILED`，并写一条 0 分 trial（`consume_backtest=False`），事件 payload 带 `error` 与 `traceback`（末 2000 字符）。因此该事件名是**宽口径失败桶**，不是单一根因。

事件名保持单一（避免字符串分裂）；`qkernel.failure.classify_codegen_failure()` 是纯函数，从 error 文本派生 `failure_category` 标签写进同一 payload，不改控制流、不触达 provider。真机取证（见 `docs/discussion_ledger.md`）分为四类 + unknown 兜底：

| `failure_category` | 典型 error 文本 | 来源层级 | 现有机制 |
|---|---|---|---|
| `provider_transport` | `LLM 调用失败: call failed after retries` | `qllm` 重试耗尽，拒 fallback | 无 Agent 层重试；候选挂起 |
| `schema_validation` | `schema 校验失败: view.'…' 不在枚举 […]`、`evidence.期望 array，实际 str` | `qllm.DefensiveParser` + `qagents.schema` 双层校验 | 已注入 schema 文本 + null 归一化；校验失败不重试 |
| `dsl_whitelist` | `LLM 生成的表达式未通过 AST 白名单（重试后仍失败）: 未声明字段: …` | `qkernel.dsl.ast_layer` | `CodegenAgent` 已回灌错误 + 符号全集重试一次 |
| `budget_exceeded` | `Token 配额不足`、`COST_BUDGET_EXCEEDED` | `qagents.l0_governance` / `qllm` 成本闸门 | 拒发，不降级 |
| `unknown` | 未命中上述规则的文本 | — | 不臆测根因，留 `traceback` 供复盘 |

分类规则见 `src/qkernel/failure.py::_CODEGEN_FAILURE_RULES`，守卫见 `src/tests/core/test_codegen_failure_taxonomy.py`。

### 6.1 L6 跨轮观察锚点（observation_ref）

`FactorLifecycleManager.update_state()` 驱动 `ACTIVE→WATCH→DECAYING→DOWNWEIGHT→RETIRED`（判据为样本外 Sharpe/IC），其事件 `FACTOR_STATE_TRANSITION` 的 payload 可携带 `observation_ref`——指向一条 `factor_oos_observation` 事件的 id，承担**跨 run 的业务观察窗去重**。

两层幂等严格分离，不要混：

| 层 | 键 | 职责 | 位置 |
|---|---|---|---|
| Effect replay | `run_id + fid + to_state`（`STATE_PARAM_NOISE` 剔除观测值） | 单 run 崩溃恢复命中即跳过写口 | `qledger/effect/state_replay.py` |
| 业务去重 | payload `observation_ref` | 跨 run 观察窗去重：同 ref 不迁移、换 ref 正常迁移 | `qagents/l6_skillstore/oos_observation.py`（纯函数） |

护栏：`observation_ref=None` 时零行为变更；一个 run_id 只允许绑定一个 observation_ref（否则撞 Effect 键）；`observation_ref` 不进 effect_key（避免"换理由换键"令恢复永不命中）。相关守卫见 `src/tests/core/test_oos_observation_ref.py`。

**IC 数据源就绪守卫（Q110 方案 C）**：`update_state(oos_ic=None)` 表示样本外 IC 数据未就绪（真机链路无真实前瞻收益，`metrics.ic` 是 `nanmean(arr−rowmean)≈0` 的伪值，见台账 Q110），此时 IC 判据整条禁用、只用 oos_sharpe 判衰减——绝不把缺数据当 0（否则 `0<0.02` 会把全池判 WATCH）。迁移事件 payload 带 `oos_ic_available` 标志供审计。显式传 float 时判据与旧版一致。

**治理入口（Q110，独立于挖掘 Saga）**：`qagents/l6_skillstore/lifecycle_review.py` 提供 `review_cycle()`——从事件流重建在池因子清单（`FactorLifecycleManager._states` 无 rebuild）、按确定性 `observation_key=fid|window_start|window_end|panel_fingerprint` 去重、写 `FACTOR_OOS_OBSERVATION` 事件后调 `update_state()`。触发由外部调度决定，不塞成 Saga 第 13 步。数据源（oos_sharpe）由调用方喂，入口不伪造。守卫见 `src/tests/core/test_lifecycle_review.py`。

**真实 OOS 数据源旁路（Q111 P0）**：`qagents/l6_skillstore/oos_metrics.py` 是治理专用的只读旁路，从面板 `close` 构造前瞻收益（`fwd[t]=close[t+1]/close[t]-1`，与分层回测对齐），用 `FactorEvaluator` 求值 PROMOTED 事件的 expression，复用 `l5_vag.oos.walk_forward_split` 窗口，在每个 OOS 窗算截面 Spearman rank IC + 多空组合年化 Sharpe。它**不写 VAG_DECISION、不改 trial verdict、不碰 effect_key**——与 VAG 核心口径严格隔离。`build_observations_from_panel()`（`lifecycle_review.py`）从事件流重建在池因子 + expression，产出真实观察输入，闭合了 Q110 的 IC 硬前置。

**空切片警告抑制（Q114）**：真实面板的停牌/无数据日产生全 NaN 截面行，`nanmean`/`nanstd` 会发 `Mean of empty slice` / `Degrees of freedom <= 0 for slice` 两条 `RuntimeWarning`（numpy `warnings.warn` 发出，`np.errstate` 管不到）。`qkernel/backtest/factor_eval.py::suppress_empty_slice_warnings()` 是 evaluator 层的单一抑制工具，只 filter 这两条精确消息、不改数值（全 NaN 行仍为 NaN），`positions.py` 的建仓口径复用同一工具——治理旁路的求值+建仓两处噪声同源于此一并收口；其它警告不受影响，作用域仅限 `with` 块。守卫见 `src/tests/core/test_evaluator_warning_suppression.py`。

**全量口径数据入口（Q115）**：生产装配 `qops/composition_root.py::_build_panel` 默认读 `parquet/fused_all`（全市场 ~5576 只，扫描 2016-12 起 2428 分区），30 只主线表 `parquet/fused` 改为 `--source-id fused` 显式回退；`load_fused_panel(..., source_id="fused")` 函数级默认仍是 fused，保证既有测试/重放零行为变更。指纹与 builder_version 按源隔离——`compute_fused_fingerprint` 接收源目录参数，fused_all 用独立 `FUSED_ALL_PANEL_BUILDER_VERSION="fused-all-panel-1"`，跨源混用抛 `DataChangedError`。挖掘主链与治理旁路共用该装配，故默认都跑全量；观测指纹随源切换，观察事件可追溯产物身份。注意 fused_all 深度列覆盖低、最新分区落后 fused（见台账 Q113），价量列（close/returns/volume）覆盖正常。守卫见 `src/tests/core/test_fused_all_source.py`。

**可运行入口（Q111 P1/P2）**：`scripts/run_l6_lifecycle_review.py`（装配组合根 + 独立 run_id，调 `run_review()` 纯编排）与 `scripts/run_l7_reflect.py`（L7 条数门槛独立命令）均与挖掘 Saga 解耦，触发交给外部调度。L7 门控 `qagents/l7_agent_evolution/reflect_gate.py` 用 `L7_REFLECT_COMPLETED` 锚点事件实现"距上次新增 `skill_graded` ≥ N"条数语义（不引入 wall-clock / round_idx 触发），执行 reflect 后写锚点可从事件流 replay。守卫见 `src/tests/core/test_oos_metrics.py`、`test_l6_review_cli.py`、`test_l7_reflect_gate.py`。

---

## 7. “我想改 X，去哪”

| 目标 | 文件 / 位置 |
|---|---|
| 换 provider / 模型 | `qllm/routing.py`、`qllm/config.py`、`.env` 画像覆盖；不要在 Agent 里直传 |
| 改 LLM 硬约束 / schema | `qagents/l2_agents/schema.py`（system 文本自动生成） |
| 加 DSL 函数 / 字段 | `qkernel/dsl/functions.py` + `ast_layer.py`；契约文本自动同步 |
| 改 Agent 输出纠错 | `qagents/l2_agents/codegen.py::_repair_prompt()` |
| 加/改 Saga 阶段 | `qorchestrator/orchestrator.py` 的 `saga.add_step()` 与对应 `_lX_*` |
| 改裁判判定 | `qverdict/`；裁判不得产出分数，也不得被进化侧 import |
| 改回测 / 成本 / 组合 | `qkernel/{backtest,cost,portfolio}/` |
| 改统计门 | `qstats/`（纯函数）+ `qagents/l5_vag/`（接线） |
| 改事件 / 重放语义 | `qledger/events.py`、`qledger/effect/`、`qorchestrator/orchestrator.py` |
| 改数据布局 / 数据源 | `qdata/`，研究侧只吃 `qpanel.Panel` |
| 改运行时模式 / 成本 / trace | `qops/`；组合根入口在 `qops/composition_root.py` |
| 改 Agent 作业指导书 | `src/skills/<role>/SKILL.md`，必须手改 |

---

## 8. 验证入口

```bash
# 全量回归（基线见 docs/test_baseline.json）
.venv/Scripts/python -m pytest -q

# C 盘临时目录易满时可改到 D 盘
TEMP='D:\qs_tmp' TMP='D:\qs_tmp' TMPDIR='D:\qs_tmp' \
  .venv/Scripts/python -m pytest -q --basetemp=/d/qs_tmp/pytest

# 架构守卫单独跑
.venv/Scripts/python -m pytest -q src/tests/architecture
```

基线真相源是 `docs/test_baseline.json`，由 `src/tests/core/test_doc_baseline.py` 断言防漂移。真机 LLM 冒烟默认不跑，需 `REAL_LLM_SMOKE=1` 且 `.env` 密钥就绪。

---

## 9. 明确不做

- 不引入 Durable Runtime / Temporal 式 generator 化：维持自研 Saga。
- 不把 `scripts/` 的 ETL/补数/冒烟脚本收编为 `qdata` CLI：多数钉死 `D:/quant_data`、外部 API 与真机环境，无法用 STUB 证明零行为变更。
- 不做涌现式蜂群、技能市场、Agent 自动改契约层或工具白名单。
- 不宣称沙箱“100% 安全”，只报逃逸面测试通过率。
- 不把 JSONL 事件日志恢复为生产事实源；它只是旧备份格式读取器。

---

*本文是代码地图。设计理由读 `docs/greenfield_refactor_design.md` 与 `docs/greenfield_architecture_layers_v2.md`；版本与运行口径读 `README.md`。*
