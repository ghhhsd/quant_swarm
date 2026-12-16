# ARCHITECTURE.md — 当前实现代码地图

> **定位**：这份文档回答“代码在哪、谁调谁、改哪里”。它是**代码地图**，不是设计白皮书。
> **时点**：Q99 完成（`quant_swarm` 包已整体删除：版本真相源迁 `qcommon/version.py`、`skills/` 迁 `src/skills/`、测试迁 `src/tests/`；生产代码 100% 在 `q*` 包，零 re-export 转发），测试基线 `1453 passed / 5 skipped / 0 failed`，真机 exit=0 / N=9 / backtested=6 / 6 角色契约从新路径加载成功。
>
> **事实优先级**（冲突时从高到低）：
> 1. `src/q*/` 中的**实现本身**（G0–G5 重装配后的唯一真相源）；
> 2. `src/tests/` 是测试宿主、`src/skills/` 是 6 角色契约数据、`src/qcommon/version.py` 是版本号真相源；`src/quant_swarm/` 已不存在（Q99 物理删除）；
> 3. `docs/greenfield_refactor_design.md` + `docs/greenfield_architecture_layers_v2.md`（为什么这样拆）；
> 4. `docs/architecture.md`（v3.1 历史设计映射）、`README.md`（版本/基线/运维口径）。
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
| 产物 | `D:\quant_data\raw/`、`D:\quant_data\parquet/fused/` | SQLite 事件库 + 因子/会话/技能投影 |
| 真相源 | 数据契约 + 窗口内 fused 指纹 | `qledger` 的 append-only SQLite 事实源 |

**三个必须记住的点**：

1. **当前生产事实源是 SQLite，不是根目录 JSONL。** `--event-log` 只是历史参数名；`create_event_log()` 建的是 `qledger` 的 WAL + INSERT-only + 哈希链库（四表 `events` / `decisions` / `scores` / `trials`）。根目录 `.jsonl` 文件是旧备份/审计留档。
2. **`q*` 包是唯一真相源，旧路径已物理删除。** 所有代码直接 import `qledger` / `qkernel` / `qagents` / `qorchestrator` / `qops`；不存在 re-export 转发层。
3. **“落库”= 写事件/决策/评分/试验 + 更新投影**。没有 MySQL/PostgreSQL 业务库；因子状态、会话记忆、技能状态都能从事件流重算。

---

## 1. 总体运行图

```text
[离线数据路]
scripts/fetch_*.py ──▶ D:/quant_data/raw/
scripts/build_*.py  ──▶ D:/quant_data/parquet/fused/
                              │
                              ▼
                     qdata.load_fused_panel(root, window)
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
   └─ qorchestrator.Orchestrator          # 12 步 Saga
              │
              ├──▶ qagents（L0/L1/L2/L7）   调 LLM，产出假设/编码/反思
              ├──▶ qkernel（DSL/沙箱/回测/成本/组合）确定性执行
              ├──▶ qverdict（裁判、漂移、血统）独立判定，不产分数
              ├──▶ quant_swarm.main_tier/l5_vag + ablation + candidate_tier 门控
              └──▶ qledger 写事件/决策/评分/试验
                       │
                       ▼
              quant_swarm.core.memory / session / l7.skill_state_tracker
              （投影视图，可删可重建）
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

`python -m qops.composition_root` 与脚本入口等价。链 A 的 `run_min_kernel` / `run_full` / `run_shadow` / `run_ablation` 已于 Q68 删除，不再是入口。

### 1.2 12 步 Saga（`qorchestrator/orchestrator.py`）

| # | 阶段 | 主要落点 | 作用 |
|---|---|---|---|
| 1 | `l0_freeze_and_invariants` | `qagents.l0_governance` + `qverdict` | 冻结阈值/不变量，开局定规矩 |
| 2 | `l1_research_policy` | `quant_swarm.core.research.research_policy` | 确定性方向打分，不调 LLM |
| 3 | `l1_narrator` | `qagents.l1_favor.narrator` | 把方向变成可证伪叙事，写预承诺哈希 |
| 4 | `l1_proxy_screen` | `quant_swarm.main_tier.l5_vag.proxy_screener` | 便宜代理打分，先粗筛并计 N |
| 5 | `l2_agent_coding` | `qagents.l2_agents.network` | analyst → debate → codegen，产出 DSL 表达式 |
| 6 | `l4_sandbox_and_backtest` | `qkernel.l4_sandbox` + `qkernel.backtest` | AST/语义/契约三层检查 → 沙箱求值 → 指标 |
| 7 | `l5_invariant_referees` | `qverdict.referee_panel` / `referee_isolate` | 裁判三票，子进程判定，不产分数 |
| 8 | `l5_vag_gate` | `quant_swarm.main_tier.l5_vag.gate` | BH-FDR / DSR / NW / 经济性 / 多样性 |
| 9 | `l5_ablation` | `quant_swarm.ablation.runner` | 消融对照，判断机制是否真有用 |
| 10 | `l6_shadow` | `quant_swarm.candidate_tier` + `l6_skillstore` | 影子观察，只写不读 |
| 11 | `l6_promotion` | `quant_swarm.main_tier.l6_skillstore.factor_lifecycle` | CANDIDATE→SHADOW→ACTIVE 状态机 |
| 12 | `l7_evolution_tick` | `qagents.l7_agent_evolution` | 夜间评分/反思/提示词门控，写 Learnings |

**注意**：`quant_swarm.main_tier.l3_evolution` 不是第 13 步；它是被 L5/L6 调用的能力库。

---

## 2. 包地图：q* 真相源

G0–G5 按 strangler 方式迁移，Q98 收尾删除全部旧路径。下表"已删旧路径"仅作历史溯源，这些 import 现已不可用；所有代码必须直接 import `q*` 真相源。

| 包 | 职责 | 关键文件 | 已删旧路径（历史） |
|---|---|---|---|
| **`qstats`** | 纯统计函数，零 `quant_swarm` 依赖 | `bh_fdr.py`、`deflated_sharpe.py`、`pbo.py`、`newey_west.py`、`denoise.py`、`pvalue.py` | `quant_swarm.core.stats` |
| **`qpanel`** | 强类型 Panel、三态、口径视图、研究模式 | `panel.py`、`tristate.py`、`caliber_view.py`、`research_mode.py`、`reader.py`、`artifact.py` | `quant_panel` |
| **`qdata`** | 数据接入、落盘布局、fused 单表读取 | `layout.py`、`registry.py`、`fused_panel.py`、`ingest.py`、`*_source.py`、`atomic_replace.py`、`file_lock.py` | `quant_ingest` |
| **`qledger`** | 唯一事实源 + Effect 记账 | `event_log/sqlite_event_log.py`、`event_log/bootstrap.py`、`effect/{key,state,recovery,llm_replay,trial_replay,tool_replay}.py`、`events.py`、`trial_recorder.py` | `quant_swarm.core.{event_log,effect,events,trial_counter,trial_recorder}` |
| **`qkernel`** | DSL、沙箱、回测、成本、组合 | `dsl/{functions,ast_layer,dsl_checker}.py`、`executor/{executor,subprocess_executor,docker_executor,sandbox_runner}.py`、`backtest/`、`cost/`、`portfolio/`、`l4_sandbox/sandbox.py` | `quant_swarm.core.{dsl,executor,backtest,cost,portfolio}` + `main_tier.l4_sandbox` |
| **`qagents`** | L0 配额、L1 叙事、L2 编码、L7 反思 | `l0_governance/`、`l1_favor/narrator.py`、`l2_agents/{network,analyst,debate,codegen,schema,base_agent}.py`、`l7_agent_evolution/` | `quant_swarm.main_tier.{l0_governance,l1_favor,l2_agents,l7_agent_evolution}` |
| **`qverdict`** | 裁判、不变量、漂移、血统；不产分数 | `referee_panel.py`、`referee_isolate.py`、`judge_lineage.py`、`invariant/`、`drift/sentinel.py`、`lineage/` | `quant_swarm.core.invariant` |
| **`qorchestrator`** | 控制流：12 步 Saga、契约、单轮入口 | `orchestrator.py`、`contract.py`、`run_single_round.py` | `quant_swarm.orchestration` |
| **`qharness`** | 四类假 LLM 桩 + 负向对照门禁 | `stubs.py` | 无生产 import，测试专用 |
| **`qcommon`** | 跨层中立领域类型（当前：角色四分法） | `role_taxonomy.py` | `quant_swarm.core.role_taxonomy` |
| **`qllm`** | LLM 调用统一收口：路由、限流、成本、快照、防御性解析、审计客户端 | `audited_client.py`、`routing.py`、`defensive_parser.py`、`cost_tracker.py`、`rate_limiter.py` | `quant_swarm.core.llm` |
| **`qops`** | 运维门面与生产组合根 | `composition_root.py`、`runmode.py`、`run_identity.py`、`research_mode.py`、`ops/{run_context,run_lifecycle,cost_benefit_feedback}.py` | `quant_swarm.core.{runmode,run_identity,research_mode,ops}`、`scripts/run_agent_cycle.py` |

**目标依赖方向**：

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

方向由 `src/tests/architecture/test_q*_topology.py` 与 `test_layer_dependencies.py` 静态守卫；新增反向 import 会红，修复既有例外也要显式改清单。

**G6 已完成**：全部生产真相源迁入 `q*` 包——
- G6-1：`core/llm` → `qllm`、`role_taxonomy` → `qcommon`；
- G6-2a：`config/threshold_commit/intake/session/memory/context/taxonomy/stats.post_hoc/observability.tracer` → `qledger`；
- G6-2b：`features/research_policy/ablation 纯计算原语（regime_split/efficacy_budget/...）` → `qkernel`；
- G6-3：`skill/tool/l3_evolution/l5_vag/l6_skillstore + ablation 编排` → `qagents`。

Q98 起 `q*` 生产包对 `quant_swarm` 的生产 import 为零，三个 `quant_*` 独立包与 `quant_swarm` 下全部 244 个生产 shim 已物理删除（含 `__version__` 读取也改由包自身提供）。跨层业务耦合（如 `qkernel.l4_sandbox → qops.runmode`、`qagents.l0 → qops.research_mode`）按既有"受控例外登记"机制显式登记在对应拓扑守卫。

---

## 3. `quant_swarm` 已整体删除（Q99）

Q98 后 `src/quant_swarm/` 仅剩测试宿主 + 版本入口 + skills 数据；Q99 按用户「删除 quant_swarm」把这三块全部迁出，**`src/quant_swarm/` 整个包已物理删除**：

| Q98 残留 | Q99 迁入位置 | 说明 |
|---|---|---|
| `tests/`（212 测试） | `src/tests/` | 全量 pytest 的 `testpaths`；`parents[n]` 层级已减一，测试内部全部 import `q*` 真相源 |
| `__init__.py`（`__version__`） | `src/qcommon/version.py` | 版本号唯一真相源，`qops.composition_root` 改为 `from qcommon.version import __version__` |
| `skills/`（18 契约文件） | `src/skills/` | 6 角色 `SKILL.md`/`spec.yaml`/`golden_cases.yaml`；orchestrator 两处加载路径均指向此，真机已验证 6 角色全部加载成功 |

已物理删除的旧路径与真相源对应关系（历史溯源，import 现已不可用）：

| 已删旧路径形态 | 唯一真相源 |
|---|---|
| `quant_ingest.*` | `qdata` |
| `quant_panel.*` | `qpanel` |
| `quant_stats.*` | `qstats` |
| `quant_swarm.core.{config,intake,session,memory,context,taxonomy,stats,observability}.*` | `qledger` |
| `quant_swarm.core.{features,research,effect,dsl,executor,backtest,portfolio,cost}.*`、`quant_swarm.ablation.*` | `qkernel` / `qagents` |
| `quant_swarm.core.{skill,tool}.*`、`quant_swarm.main_tier.*` | `qagents` |
| `quant_swarm.core.{invariant,drift,lineage}.*`、`judge_lineage` | `qverdict` |
| `quant_swarm.orchestration.*` | `qorchestrator` |
| `quant_swarm.core.{runmode,run_identity,research_mode,ops}.*` | `qops` |
| `quant_swarm.core.llm.*` | `qllm` |

零 re-export 由 `test_qllm_topology.py::test_legacy_llm_path_is_gone_and_qllm_is_truth` 等守卫验证（断言旧路径不可导入），`test_dead_code_guard.py` 的 shim 白名单已清零。

---

## 4. 事实源、Effect 与重放

```text
qledger.event_log.SqliteEventLog
  ├─ events      append-only；content_hash + prev_id 密码学链；events_view + INSTEAD OF 触发器保证 INSERT-only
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

`RESUME` 与 `READ_ONLY` 共用 `ReplayContexts.from_event_log()` 的同一 fold；区别只在未命中时「执行+落事件」还是「抛停+零 append」。`READ_ONLY` 在组合根装 `ReadOnlyEventLog` 写屏障，闭合 Saga 审计事件绕过四类 context 的缺口。

`--event-log` 参数名保留但值是 SQLite 路径；JSONL `EventLog` 只作为旧备份读取器存在。

---

## 5. LLM 调用与约束传达链

所有 LLM 调用走 `qllm.AuditedLLMClient`，一处收口：冻结角色路由、限流、熔断、成本闸门、请求/响应快照、防御性解析、实验锚点血统。

### 5.1 Q96 后的约束单一真相源

真机复跑暴露的根因不是“授权函数太少”，而是**约束只在本地校验器生效，模型没看到**：

```text
schema（qagents.l2_agents.schema）
  ├─ DefensiveParser / validate_schema 用它本地校验
  └─ schema_contract_text(schema) → BaseAgent._system_contract() → system message

DSL 白名单（qkernel.dsl.functions）
  ├─ ALLOWED_FUNCS / ALLOWED_FIELDS / EXTENDED_ALLOWED_FIELDS 供 AST 校验
  └─ dsl_contract_text() → CodegenAgent._system_contract() → system message
```

关键文件：

- `qagents/l2_agents/base_agent.py`：`_system_contract(schema)` 把 enum/type/range/minItems 等文本化进 system；用户内容仍包在 `<untrusted_data>` 内。
- `qagents/l2_agents/codegen.py`：覆盖 `_system_contract` 追加 DSL 符号全集；AST 拒绝后把错误原因 + 符号全集回灌重试一次；`max_tokens=1024`。
- `qagents/l2_agents/debate.py`：`max_tokens=1024`，避免真机结构化输出在 512 token 处截断。
- `qkernel/dsl/functions.py::dsl_contract_text()`：从白名单常量生成确定性文本；排序固定，保证请求指纹与 replay 幂等。
- `qagents/l2_agents/schema.py`：可选字段 `null` 与缺省等价；必填字段仍严格拒绝。
- `qllm/defensive_parser.py`：与 schema 侧同口径归一化，并只做有限容错。

**结论**：白名单已扩到 13 个函数 + 40 个字段；模型侧看到的清单与 AST 校验器接受的集合现在同源。最后一次真机复跑被用户中断，因此不声称已产出可采纳因子；代码链本身已具备约束注入 + 纠错闭环。

### 5.2 成本闸门

`AuditedLLMClient.complete()` 在真实 HTTP 前调用 `CostTracker.check()`；超限写 `COST_BUDGET_EXCEEDED` 并拒发，不降级、不切 provider。`scripts/smoke_connectivity.py` 的探测模型与生产 pinned model 对齐，避免“探测通过、生产失败”。

---

## 6. 依赖纪律

- **唯一真相源，零 shim**：所有生产代码只在 q* 包；旧路径已物理删除，禁止以"兼容"名义恢复 re-export 转发层。
- **新代码禁止反向 import 上层**：静态守卫锁定当前例外清单；新增反向边会红。
- **stub 不产真账**：`RunMode.STUB` 下成本标 `Unavailable`、不计 N、不 promotion；`--real` 无密钥直接拒。
- **事件名不改字面量**：新增事件类型登记到 `qledger.events`，避免“字符串分裂”。
- **Skill 契约受保护**：`skills/<role>/{SKILL.md,spec.yaml,golden_cases.yaml}` 只能人工改；自动机制只能改 Learnings。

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
| 改 Agent 作业指导书 | `src/skills/<role>/SKILL.md`（Q99 迁入），必须手改 |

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

基线真相源是 `docs/test_baseline.json`，由 `test_doc_baseline.py` 断言防漂移。真机 LLM 冒烟默认不跑，需 `REAL_LLM_SMOKE=1` 且 `.env` 密钥就绪。

---

## 9. 明确不做 / G6 清零范围

**明确不做**：

- 不引入 Durable Runtime / Temporal 式 generator 化（Q53 结论：维持自研）。
- 不把 `scripts/` 的 48 个 ETL/补数/冒烟脚本收编为 `qdata` CLI：多数钉死 `D:/quant_data`、外部 API 与真机环境，无法用 STUB 证明零行为变更（Q92/Q93/Q94）。
- 不做涌现式蜂群、技能市场、Agent 自动改契约层或工具白名单。
- 不宣称沙箱“100% 安全”，只报逃逸面测试通过率。
- 不把 JSONL 事件日志恢复为生产事实源；它只是旧备份格式兼容层。

**G6 清零结果（新项目式目标态，已全部完成）**：

1. **G6-1 完成**：`core/llm` → `qllm`、`role_taxonomy` → `qcommon`，`qagents`/`qops`/`qorchestrator` 改直引。
2. **G6-2 完成**：`core/{config,threshold_commit,intake,session,memory,context,taxonomy,stats.post_hoc,observability.tracer}` → `qledger`；`core/{features,research_policy}` + 消融纯计算原语 → `qkernel`。
3. **G6-3 完成**：`core/{skill,tool}`、`main_tier/{l3_evolution,l5_vag,l6_skillstore}`、消融编排 → `qagents`；`skills/` 是 md/yaml 资源，非代码真相源。
4. **Q98 物理清零**：`q*` 生产包对 `quant_swarm` 生产 import = 0；三个 `quant_*` 独立包（`quant_ingest`/`quant_panel`/`quant_stats`）与 `quant_swarm` 下 244 个生产 shim 全部物理删除。**零 re-export 转发，零第二实现**。
5. 拓扑守卫已适配：`qkernel`→`{qagents,qverdict}` 下游依赖合法化，`qops.runmode`/`research_mode` 横切依赖显式登记；shim 同一性守卫改为"旧路径不可导入 + 真相源自洽"判据，`test_dead_code_guard` 白名单清零。测试基线 `1453 passed / 5 skipped / 0 failed`。

> **为什么最终物理删除 shim 文件**：用户明确要求"当作新项目、零中间态"。Q98 先迁移全部测试 import 到 q* 真相源、把 shim 同一性守卫改为"旧路径不可导入 + 真相源自洽"判据，再物理删除全部 shim。删除前后全量测试同为 `1453 passed / 5 skipped`，证明 shim 曾承载的只是转发、无任何生产或测试行为依赖它们——这正是"兼容层不是第二实现，也不是终点"的最终落地。

---

*本文是代码地图。设计理由读 `docs/greenfield_refactor_design.md` 与 `docs/greenfield_architecture_layers_v2.md`；历史 v3.1 映射读 `docs/architecture.md`；版本与运行口径读 `README.md`。*
