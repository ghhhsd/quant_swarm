# ARCHITECTURE.md — 代码导航图

> **这份文档的定位**：告诉你"东西在哪、怎么串起来的"，是**代码地图**，不是设计白皮书。
> 设计理念与版本演进见 `docs/architecture.md`（v3.1 设计映射）和 `README.md`。
> 所有职责描述来自各模块自己的 docstring，不是推测。

---

## 0. 一分钟看懂

这个项目做一件事：**让多个 AI Agent 协作，从数据里挖出能在 A 股赚钱的因子，并且保证"挖出来的东西不是自欺欺人"**。

它由两条**互相独立**的路组成：

| | 数据准备路 | 研究执行路 |
|---|---|---|
| 谁在跑 | `scripts/` 下的独立脚本 | `orchestration/` 的编排器 |
| 频率 | 离线、按需（拉一次存下来） | 每轮研究跑一次 |
| 产出 | `D:\quant_data` 下的 Parquet 文件 | `events.jsonl` 事件流 + 因子库 |
| 是否会调 LLM | **不会** | 会（L1 叙事、L2 编码、L7 反思） |

**先记住一个反直觉的点**：这个项目的"数据落库"，主要指**写事件流**，不是往业务表里插行。因子库、记忆、技能库都是事件流的**投影视图**，可以随时从事件重算。

---

## 1. 核心业务数据流

### 1.1 全景图（两条路 + 它们的交汇点）

```
                    ┌──────────────────────────────┐
                    │  路 A：数据准备（离线，无 LLM）  │
                    └──────────────────────────────┘
  scripts/fetch_*.py          scripts/build_*.py           D:\quant_data
  ┌─────────────────┐        ┌──────────────────┐        ┌──────────────┐
  │ 拉原始数据       │  ───▶  │ 融合/清洗/补字段   │  ───▶  │ raw/         │
  │ (同花顺/巨潮/     │        │ build_fused_all  │        │ parquet/     │
  │  FTShare/NeoData)│        │ build_financials │        │ events/      │
  └─────────────────┘        └──────────────────┘        └──────┬───────┘
                                                                │
                                          ┌─────────────────────┘
                                          ▼
                    ┌──────────────────────────────┐
                    │  路 B：研究执行（在线，会调 LLM）│
                    └──────────────────────────────┘

  scripts/run_research.py（组合根） ←── 生产侧物化产物 → 研究侧钉版本打开 Panel
              │
              ▼
  orchestration/run_min_kernel.py  ←── 研究入口（只接受 Panel）
              │
              ▼
  orchestration/orchestrator.py
    Orchestrator.run()  →  contract.py 先校验入口参数
              │
              ▼
    run_research_cycle()  ── 12 个 Saga 阶段依次执行（见 1.3）
              │
              ├──▶ 每次状态变化都调 EventLog.append()
              │         → 写 events.jsonl（append-only + 哈希链）
              │
              └──▶ 投影视图从事件流重建：
                     FactorMemory（因子记忆）
                     SessionManager（会话）
                     SkillStateTracker（技能状态）
```

### 1.2 路 A：数据准备，具体走了哪些文件

以"造出全市场价量表"为例：

```
scripts/fetch_ths_dump.py            拉同花顺全市场日线 → raw/ths_dump/
scripts/fetch_efinance_report_dates.py 拉财报披露日 → raw/efinance_report_dates/
scripts/fetch_ftshare_series.py      拉 FTShare 估值/资金流 → raw/ftshare_*
scripts/fetch_neodata_flow.py        补 2019-07 起的资金流 → raw/neodata_flow/shards/
        │
        ▼
scripts/build_fused_all.py           以 market_daily 为基底，深度字段稀疏左连接
                                     → parquet/fused_all/（分区 + manifest.json）
scripts/build_financials_full.py     合并三表 + 披露日 PIT 对齐 → parquet/financials_full/
scripts/build_valuation_full.py      合并估值 → parquet/valuation_full/
        │
        ▼
D:\quant_data\parquet\fused_all\      ← 路 B 从这里读
```

**关键约定**（`quant_ingest/layout.py`）：根目录固定 `D:\quant_data`，分三层——
- `raw/` = 离线原始文件，只读来源
- `parquet/` = L1 物化层，不可变，走提交器写入
- `events/` = L0 事件流，可审计

### 1.3 路 B：一次研究循环的完整轨迹（**这是本文档的核心**）

```
① 用户触发
   python scripts/run_research.py
   （组合根：生产侧物化产物 → 研究侧钉版本打开 → run_full）
        │
        ▼
② src/quant_swarm/orchestration/run_min_kernel.py
   只接受 panel: Panel（assert_countable 拒绝探索态/匿名面板）
   数据来源由组合根决定：quant_ingest/build_panel_artifact（真实 L1）或
   quant_ingest/SyntheticDataGenerator（合成）→ ParquetArtifactStore 物化
   然后：GovernanceLayer 开局记预算 → 建 VaGGate
        │
        ▼
③ src/quant_swarm/orchestration/orchestrator.py
   Orchestrator.run(**kwargs)
   └─ contract.py: ResearchContext.from_kwargs()
      入口强类型校验：拼错键名直接抛 UnknownContextFieldError
        │
        ▼
④ Orchestrator.run_research_cycle()
   用 SagaExecutor 依次执行 12 个阶段：

   ┌─ l0_freeze_and_invariants   冻结阈值 + 校验不变量，开局定规矩
   ├─ l1_research_policy        确定性函数选研究方向（不调 LLM）
   ├─ l1_narrator              ★ 调 LLM：把方向变成"可证伪的叙事"
   ├─ l1_proxy_screen           便宜的代理打分，先粗筛掉一批
   ├─ l2_agent_coding          ★ 调 LLM（最贵）：分析师→多空辩论→编码出表达式
   ├─ l4_sandbox_and_backtest   DSL 三层检查 → 沙箱执行 → 算回测指标
   ├─ l5_invariant_referees     裁判三票（确定性代码，不调 LLM）
   ├─ l5_vag_gate               统计门：FDR / DSR / Newey-West / 经济性
   ├─ l5_ablation               消融：证明这个因子真的有用
   ├─ l6_shadow                 影子观察期
   ├─ l6_promotion              晋升 → 写 PROMOTED 事件 → factor_memory 更新
   └─ l7_evolution_tick         进化：Agent 自我改进（受严格约束）
        │
        ▼
⑤ 每一步的内部动作（举例说明"文件之间怎么交接"）

   l1_narrator
     narrator.py → 需要上下文 → context/assembler.py 组装 prompt
                              （超长时压缩，必写 context_compacted 事件）
                → llm/audited_client.py 统一调 LLM
                     ├ llm/routing.py       查"这个角色该用哪个 provider"
                     ├ llm/rate_limiter.py  限流
                     ├ llm/budget_guard.py  预算
                     ├ llm/circuit_breaker.py 熔断
                     └ llm/defensive_parser.py 解析 JSON + schema 校验
                → 输出："假设 X 成立时，因子 Y 应该与收益正相关"

   l2_agent_coding
     main_tier/l2_agents/network.py  编排三个角色的流水线
        ├ analyst.py       技术面 / 基本面各出一个观点
        ├ debate.py        多空互怼，直到立场收敛或轮数用尽
        └ codegen.py       把结论翻译成 DSL 表达式（如 ts_rank(close/ma20, 60)）
     全程走 llm_client.py → audited_client.py（同上）
     产出的表达式先过 l2_agents/schema.py 的 JSON Schema

   l4_sandbox_and_backtest
     l4_sandbox/sandbox.py
        ├ core/dsl/dsl_checker.py   三层检查：语法白名单→语义预检→类型契约
        └ core/executor/executor.py 沙箱执行（子进程 / Docker 两档隔离）
        → backtest/factor_eval.py 算因子值 → panel.py 面板 → positions.py 建仓
        → 产出 metrics（收益率、Sharpe、分层收益…）

   l5_vag_gate
     l5_vag/gate.py 统一调度
        ├ statistical.py  从 L0 取试验次数 N → core/stats/bh_fdr.py 校正
        ├ economic_gate.py 成本后还赚不赚
        └ diversity_gate.py 和已有因子的相关性

   l6_promotion
     l6_skillstore/skill_store.py + factor_lifecycle.py
        → 状态机迁移 CANDIDATE→SHADOW→ACTIVE（非法迁移直接抛 IllegalTransitionError）
        → 写 PROMOTED 事件 → factor_memory.apply_event(ev) 更新投影

        │
        ▼
⑥ 落库（这里是"数据落库"的真正含义）

   core/event_log/event_log.py : EventLog.append()
     ├─ 计算 prev_hash = 上一条的 content_hash（哈希链）
     ├─ 文件锁（concurrency.py）保证多进程安全
     └─ 追加一行到 events.jsonl 并 flush
        │
        ▼
   项目根目录 events.jsonl   ← 唯一事实源，只增不改
        │
        ├─▶ core/memory/factor_memory.py     投影：现在有哪些因子、什么状态
        ├─▶ core/session/manager.py          投影：这轮对话记住了什么
        └─▶ main_tier/l7_agent_evolution/skill_state_tracker.py  投影：技能学到什么
```

### 1.4 "可重放审计"是怎么做到的

```
events.jsonl（append-only 哈希链）
     │
     ├─ chain_verifier.py     从第一条重放，逐条校验 prev_hash，断链即报错
     │
     ├─ 全量重建：投影全部从第 0 条 apply_event() 重算
     │
     └─ 加速重建：checkpoint.py
          快照绑定 last_seq + last_hash
          恢复时先对账（版本/位点/链哈希），任一不符 → 拒绝并留痕
          仍不符 → 退化全量 rebuild（绝不带着错误状态继续跑）
```

**一句话**：检查点可以丢，事件流不能丢。真相源永远是 `events.jsonl`。

---

## 2. 目录与文件清单

> 说明：`core/` 有 173 个 py 文件，全列会变成流水账。这里按目录分组，给**目录职责**，再列出该目录下**最值得知道的核心文件**。
> 带 ★ 的是数据流主路径上的文件，读代码建议从这里入手。

### 2.1 仓库根目录

| 文件 | 管什么 |
|---|---|
| `README.md` | 项目总说明：核心特性、版本演进、实现状态、明确不做的事 |
| `pyproject.toml` | 依赖与工具链配置（注意：**没有** `project.scripts`，即没装命令行入口） |
| `events.jsonl` | ★ 研究流水线的事件流（唯一事实源），跑一次就多一堆 |
| `audit_events.jsonl` | 审计专用事件流（谁在什么时候做了什么） |
| `approval_events.jsonl` | 审批事件流（慢环晋升需要人工批准） |
| `Dockerfile` | 沙箱镜像，给 `core/executor/docker_executor.py` 用 |

### 2.2 `src/quant_swarm/orchestration/` — 总装车间（11 个文件）

程序真正的入口层，把 `core` 和 `main_tier` 组装成一条流水线。

| 文件 | 管什么 |
|---|---|
| ★ `orchestrator.py` | **总编排器**。定义 12 个 Saga 阶段、熔断、舱壁、补偿、降级策略。全项目最核心的文件 |
| ★ `run_min_kernel.py` | **主入口①**。最小内核：只吃 Panel → 建 L0 治理 → 跑一轮 → 算组合 PnL |
| `run_full.py` | **主入口②**。串起三个阶段：`run_min_kernel` → `run_shadow` → `run_ablation` |
| `run_shadow.py` | **主入口③**。候选层 shadow mode 并行跑（C1.5/C3+/C5.5/C6） |
| `run_ablation.py` | **主入口④**。消融实验 + 功效预算 |
| `run_single_round.py` | **主入口⑤**。单轮演化 |
| ★ `contract.py` | 入口参数强类型校验。拼错一个键名就抛错，不让它悄悄流进上下文 |
| ★ `quant_ingest/artifact_store.py` + `panel_artifact.py` | **两条路的交汇点（生产侧）**。把 `D:\quant_data` 的 Parquet 物化成 write-once 产物，研究侧只经 `PanelReader` 钉版本打开 |
| `factor_yield_pipeline.py` | 因子→收益的显式数据流（可单独跑） |
| `paper_trading_stub.py` | 模拟盘桩子，真前向验证的起点 |

### 2.3 `src/quant_swarm/core/` — 基础设施（24 个子目录，159 文件）

**这一层不含业务判断，只提供能力。** 改业务逻辑不该动这里。
数据接入（落盘布局 / 抓取源 / 导入管线 / 产物物化）已迁出为独立包
`src/quant_ingest/`，见下方「数据接入与落盘」。

#### `core/event_log/` — 事件溯源（系统的脊椎）

| 文件 | 管什么 |
|---|---|
| ★ `sqlite_event_log.py` | `SqliteEventLog.append()`：WAL + INSERT-only + 哈希链，唯一生产事实源；实例由组合根显式注入 |
| ★ `event.py` | 一条事件的不可变数据结构，含 `prev_hash` / `content_hash`（哈希链的原子） |
| `chain_verifier.py` | 从第一条重放校验哈希链，被篡改就抛错 |
| `checkpoint.py` | 检查点：把"重放到第 N 条"的结果存下来加速，**但明确不是真相源** |
| `query.py` | 按类型 / 时间查事件 |
| `concurrency.py` | 文件锁，防多进程写坏 |

#### `src/quant_ingest/` — 数据接入与落盘（生产侧独立包，零 `quant_swarm` 依赖）

| 文件 | 管什么 |
|---|---|
| ★ `layout.py` | 目录约定：根 `D:\quant_data`，分 `raw/` `parquet/` `events/` 三层 |
| ★ `registry.py` | 数据源注册表：有哪些源、各自版本 |
| `dtype_contract.py` | dtype 强制：列类型代码级校验（数据契约本体在中立包 `quant_panel`） |
| `aligner.py` | 多源对齐：不同来源的日期/股票代码对不齐时怎么合 |
| `adjust.py` | 复权因子推导（前复权/后复权自己算，不依赖数据源口径） |
| `*_source.py` ×10 | 各数据源适配器：`baostock` `cninfo`(巨潮) `tencent` `ftshare` `zhitu` `wudao` `eastmoney_flow` 等 |
| `ingest.py` / `parquet_source.py` | 离线导入管线 + Parquet 读取（走提交器，不裸写） |
| `manifest.py` | 数据版本清单与内容级哈希（流式分块），schema 变了能追溯；v2 已随 Q46 清理删除 |
| `fused_panel.py` | fused 窗口只读薄适配：窗口内 checksum 指纹 + 重放校验（A′ 后研究侧唯一数据入口） |
| `atomic_replace.py` | 两阶段提交的原子替换（落盘原子性） |
| `panel_builder.py` | long→wide pivot（产物层 artifact_store / panel_artifact 已随 A′ 删除） |
| `synthetic.py` | 合成数据生成器（生产侧的一种 producer，不碰真实数据） |
| `events.py` / `event_sink.py` | 数据侧事件名真相源 / 事件日志注入协议（组合根显式注入） |

#### `core/llm/` — LLM 调用层（17 个文件，全部是"防护"）

| 文件 | 管什么 |
|---|---|
| ★ `audited_client.py` | **统一入口**。所有 LLM 调用都从这里走，一处管控所有 provider |
| ★ `routing.py` | **冻结路由表**：角色 → provider + model，带哈希。"冻结"= 运行时不按成本临时换 |
| ★ `defensive_parser.py` | 防御性解析：只容错尾逗号和 Markdown 包裹，其余让模型重写 |
| `adapter.py` | OpenAI 兼容适配器，三家 provider 共用一套 |
| `circuit_breaker.py` | 每个 provider 独立熔断 |
| `rate_limiter.py` | 令牌桶限流 + 优先级队列 + 每 provider 舱壁 |
| `budget_guard.py` | Token 预算，超了就显式压缩（不静默截断） |
| `cost_tracker.py` | 花了多少钱 |
| `cache.py` | 缓存（只在 temperature=0 且无 tools 时命中） |
| `retry_policy.py` | 重试策略：只重试 429/5xx/超时，4xx 永不重试 |
| `provider_health.py` | provider 健康门控：冷启动探活 + 运行期暂停 |
| `model_lineage.py` | 模型血统：服务端实际版本变了要能发现，评分要切段 |
| `snapshot_store.py` | 请求快照，append-only，便于复盘 |
| `context/assembler.py` | 上下文组装：超长必压缩，压缩必留痕 |

#### `core/stats/` — 统计防伪（这是"不骗自己"的关键）

| 文件 | 管什么 |
|---|---|
| ★ `bh_fdr.py` | BH-FDR 多重检验校正，**批次内**（不是全局），控制假阳性比例 |
| ★ `newey_west.py` | Newey-West HAC 标准误，处理日频收益的自相关，专用于层增益检验 |
| `deflated_sharpe.py` | DSR：考虑偏度/峰度的 Sharpe，校正"试了很多次" |
| `pbo.py` | 回测过拟合概率 |
| `trial_counter.py` | 数"试了多少次"（N 的权威口径） |
| `post_hoc.py` | 事后诸葛检测 |
| `pvalue.py` | Sharpe → p 值 |
| `denoise.py` | 协方差矩阵去噪 |

#### `core/skill/` — 技能系统（Agent 的"作业指导书"）

| 文件 | 管什么 |
|---|---|
| ★ `contract_guard.py` | **契约红线**。`SKILL.md`/`spec.yaml`/`golden_cases.yaml` 只有 `human_adr` 能写，自动机制写就拒绝 + 留痕 |
| `loader.py` / `parser.py` / `registry.py` / `validator.py` | 加载 → 解析 → 注册 → 校验，四件套 |
| `spec.py` | 解析契约制品（spec.yaml + golden_cases.yaml） |
| `baseline.py` | 黄金用例回归：改了 prompt 是否还不如原来 |
| `learnings_governance.py` | 经验层的运行时治理（纯逻辑，无 I/O） |
| `graph.py` | 技能图：静态可检查、无环、无隐式互调 |

#### `core/executor/` — 沙箱执行（跑 LLM 写的代码）

| 文件 | 管什么 |
|---|---|
| ★ `executor.py` | 门面，统一接口，内部按风险选隔离档位 |
| `env.py` | 第 1 层：空 builtins + 白名单（最轻） |
| `subprocess_executor.py` | 第 2 层：子进程 + 超时 + 资源限制 |
| `docker_executor.py` | 第 3 层：容器隔离（最重，也最安全） |
| `sandbox_runner.py` | 容器内执行的载荷脚本 |
| `testset.py` / `metrics.py` | 逃逸面测试集 + 拦截率指标（证明沙箱真的拦得住） |

#### `core/dsl/` — 因子表达式语言（三层检查）

| 文件 | 管什么 |
|---|---|
| ★ `dsl_checker.py` | 门面，串起三层检查 |
| `ast_layer.py` | 第 1 层：AST 白名单（禁 `import`、禁 `eval`、禁文件 IO） |
| `semantic_layer.py` | 第 2 层：语义预检（防计算爆炸，如超大窗口） |
| `contract_layer.py` / `type_inference.py` | 第 3 层：类型推导 + 数据契约对齐 |
| `functions.py` | 可用函数清单 + 签名 |

#### `core/backtest/` — 回测

| 文件 | 管什么 |
|---|---|
| ★ `panel.py` | 面板预计算：一次 pivot 多次复用（性能关键） |
| `factor_eval.py` | 向量化算因子值 |
| `positions.py` | 截面 zscore → 多空持仓 |
| `neutralize.py` | 行业中性化 |
| `oos_slice.py` | **样本外切片**（防止拿未来数据调参） |
| `tradable.py` | 可交易性掩码（停牌/涨跌停不能交易） |

#### `core/portfolio/` — 组合构建

| 文件 | 管什么 |
|---|---|
| `portfolio_builder.py` | 给定因子 → 组合 PnL |
| `weighting.py` | 加权规则（等权 / ICIR 加权） |
| `constraints.py` | 约束优化（行业暴露、单票上限） |
| `turnover.py` | 换手率（组合换手 ≠ 单因子换手之和） |
| `regime_aware_weighting.py` | 按市场状态分档加权 |

#### `core/cost/` — 成本与容量

| 文件 | 管什么 |
|---|---|
| `cost_model.py` | 佣金 + 价差 + 冲击成本 |
| `capacity.py` | 容量曲线（能装多少钱，分档而非布尔） |
| `scenario.py` | 三档成本情景（乐观/中性/悲观） |
| `honesty.py` | 一阶近似误差的诚实标注（承认哪里不够准） |

#### `core/tool/` — 工具层（MCP 对齐）

| 文件 | 管什么 |
|---|---|
| ★ `pit_guard.py` | **参数级 PIT 守卫**：日期超 as_of 拒绝、含 holdout 参数拒绝 |
| `executor.py` | 工具执行：事件化 + 可重放 + 系统派生 N |
| `contract.py` / `registry.py` | 工具契约 + 注册表 |

#### 其他 core 子目录（一句话）

| 目录 | 管什么 |
|---|---|
| `core/invariant/` | **裁判三票**（`referee_panel.py`）+ 不变量注册表 + 哈希/版本锚定 |
| `core/session/` | 会话状态：三层记忆 + 上下文窗口 + 从事件流重建的投影 |
| `core/memory/` | 因子记忆投影（`factor_memory.py`）+ 投影位点校验 |
| `core/intake/` | 用户叙事入口 + 预算拆分（双入口模式：用户驱动 / 自主探索） |
| `core/features/` | 特征工程：构造器（确定性，不经 LLM）+ 缓存 + 硬编码白名单 |
| `core/storage/` | 三层存储协议：原子替换、备份、Holdout 物理隔离、保留策略 |
| `core/observability/` | Tracer，**只引用不持有**（不成为第二份真相） |
| `core/lineage/` | 跨层血统图（networkx，不引入 Neo4j） |
| `core/research/` | 确定性研究方向选择（可计算函数，不调 LLM） |
| `core/drift/` | 漂移哨兵：检测"用户驱动 vs 自主探索"的比例漂移 |
| `core/taxonomy/` | 因子家族分类（人工签字冻结） |
| `core/execution/` | 实盘执行适配（目前是 ManualFillAdapter 零依赖起步） |
| `core/config.py` | **配置唯一真相源**：`GLOBAL_KERNEL` / `GLOBAL_THRESHOLDS` 等冻结对象 |
| `core/events.py` | 全部事件名常量（想知道系统能"发生什么事"，看这个文件） |
| `core/role_taxonomy.py` | **角色四分法**：谁是 LLM Agent、谁是确定性代码、谁是裁判 |
| `core/events.py` / `judge_lineage.py` / `threshold_commit.py` | 事件名表 / 裁判阈值血缘 / 阈值冻结提交 |

### 2.4 `src/quant_swarm/main_tier/` — 业务主干（L0–L7，79 文件）

这是真正的"业务层"，每层对应流水线的一段。

#### L0 `l0_governance/` — 治理与预算

| 文件 | 管什么 |
|---|---|
| `governance.py` | L0 门面，组合下面所有子模块 |
| `quota.py` | 三层配额 + 轮次调度（这轮允许试多少次） |
| `trial_counter.py` | 数试验次数 N（FDR 的分母，绝不能篡改） |
| `failure_tracker.py` | 五类失败计数 + 差异化剪枝 |
| `difficulty_signal.py` | 难度信号，反过来调搜索强度 |

#### L1 `l1_favor/` — 叙事与因子入口（FaVOR）

| 文件 | 管什么 |
|---|---|
| ★ `narrator.py` | **Narrator Agent**：把确定性方向配额变成"可证伪的叙事"（调 LLM） |
| `narrative.py` | 叙事结构 + **哈希预承诺**（先说清楚要验证什么，防止事后改口径） |
| `narrative_gate.py` | 叙事门（不依赖代码，只看叙事是否自洽可证伪） |
| `factor_gate.py` | 因子门（符号方向一致性、因果隔离） |
| `facts.py` | 非 LLM 的事实校验（能用代码判的绝不用 LLM） |
| `consistency.py` | 叙事 vs 结果的一致性（方向 + 衰减 + 条件） |
| `semantic_probe.py` | 异构语义探针（**是"提怀疑的选手"，不是裁判**） |
| `failure.py` | 五类 Failure Trace + 自愈分流 |

#### L2 `l2_agents/` — 多 Agent 协作（LLM 消耗大户）

| 文件 | 管什么 |
|---|---|
| ★ `network.py` | **编排三件套**：analysts → debate → codegen |
| ★ `analyst.py` | 分析师 Agent：技术面 / 基本面各出观点 |
| ★ `debate.py` | 多空辩论：轮数预算 + 分歧收敛判据 |
| ★ `codegen.py` | 编码 Agent：把结论翻译成 DSL 表达式 |
| ★ `schema.py` | 所有 Agent 输出的 JSON Schema（校验依据） |
| `llm_client.py` / `base_agent.py` | LLM 客户端抽象 / Agent 基类（统一走 AuditedLLMClient） |
| `output_governor.py` | 输出治理：拦住不合规的 Agent 输出 |
| `plan_gate.py` | 结构化任务规划门（前馈控制） |
| `runtime_engine.py` | Agent 循环运行时 |
| `prompt_builder.py` | prompt 构造（过滤掉 shadow 副本） |
| `tool_layer.py` / `agent_registry.py` | 工具注册执行 / Agent 能力注册表 |

#### L3 `l3_evolution/` — 进化与精英池（**注意：不在 Saga 主链上**）

| 文件 | 管什么 |
|---|---|
| `engine.py` | L3 门面：演化树 + 精英池 + 多样性 + 拥挤度 |
| `tree.py` | 演化树（L3 内部的事实源） |
| `elite_pool.py` | 精英池（可增可减，Pareto 排序） |
| `evolution.py` | 演化操作：突变 / 交叉 / 探索配额 |
| `diversity.py` | 多样性约束（子集级有效秩） |
| `crowding.py` | 持仓拥挤度 |
| `ml_synthesizer.py` | LightGBM 非线性合成（候选层） |
| `trajectory.py` | 轨迹记录（轨迹级进化） |

> **为什么 L3 不在 12 个 Saga 阶段里？** 因为它是被调用的**能力库**，不产生独立的阶段状态。orchestrator 里有 `_l3_elite_pool` 辅助函数，但没 `saga.add_step`。

#### L4 `l4_sandbox/` — 沙箱门面

| 文件 | 管什么 |
|---|---|
| `sandbox.py` | 门面：先过 DSL 三层检查，再交 `core/executor` 执行 |

#### L5 `l5_vag/` — 统计门控（VaG，最关键的质量闸）

| 文件 | 管什么 |
|---|---|
| ★ `gate.py` | 门控门面，串起下面所有判据 |
| ★ `statistical.py` | 统计检查：从 L0 取 N → FDR 校正 |
| `economic_gate.py` | 经济性硬门：扣完成本还赚不赚 |
| `diversity_gate.py` | 入库侧防冗余（和已有因子太像就拒） |
| `layered_backtest.py` | 分层回测 |
| `marginal.py` | 组合边际增益（加了这个因子，组合真的变好吗） |
| `oos.py` | 滚动样本外 + walk-forward 切分 |
| `proxy_screener.py` | 代理打分级联（冷启动→WARM→MATURE 分档升档） |
| `consistency.py` | 叙事-结果一致性复核 |

#### L6 `l6_skillstore/` — 技能沉淀与验收

| 文件 | 管什么 |
|---|---|
| ★ `skill_store.py` | 技能库（**投影视图**，不是真相源） |
| ★ `factor_lifecycle.py` | 因子生命周期**状态机**：CANDIDATE→SHADOW→ACTIVE→WATCH→DECAYING→DOWNWEIGHT→RETIRED，非法迁移抛错 |
| `state_machine.py` | 技能写入状态机：DRAFT→ACCEPTED→COMMITTED/REJECTED |
| `event_sourcing.py` | 事件溯源投影 |
| `fast_loop.py` / `slow_loop.py` | 快环（扩候选池）/ 慢环（前向验证 + 盲样抽检） |
| `blind_audit.py` | 结构化盲样抽检 |
| `hypothesis_pool.py` | 假设池（轨迹段复用） |
| `content_hash.py` | 内容哈希（含 LLM 调用记录） |

#### L7 `l7_agent_evolution/` — Agent 自进化（最"危险"的一层，防护也最厚）

| 文件 | 管什么 |
|---|---|
| ★ `quarterly_reflector.py` | 每 90 天反思一次，七步 CoT（1-6 步是代码，只有第 7 步用 LLM） |
| ★ `prompt_gate.py` | Prompt 变更的五道闸：Schema + 串行化 + smoke + shadow-apply + within-skill 复核 |
| `nightly_grader.py` | 每日评分（Sharpe 先做 regime 调整） |
| `prompt_store.py` | prompt 存储 |
| `frozen_params.py` | 评分冻结参数（走阈值提交器） |
| `skill_state_tracker.py` | 从事件流投影出每个 skill 当前学到了什么 |
| `shared_memory.py` | 三层共享记忆 |
| `within_skill_test.py` | 时序断点检验（这次改进是真的进步还是噪声） |
| `mde_provider.py` | 最小可检测效应提供者（**从预算表读，不自我申报**） |

### 2.5 `src/quant_swarm/candidate_tier/` — 候选层（27 文件，全部 shadow mode）

新想法先进这里做"影子运行"，只写不读，验证通过才晋升主干。

| 目录 | 管什么 |
|---|---|
| `c1_5_novelty/` | 新颖性门：AST 距离 + 语义距离 + 已知因子库，判断"这个想法是不是换汤不换药" |
| `c3_plus_crowding/` | 拥挤度门：内部持仓重叠 + 外部拥挤代理，防止"大家都买了才发现" |
| `c5_5_economic/` | 经济性门：容量曲线 + 三档成本 + 衰减监控 |
| `c6_slow_loop/` | 慢环：前向验证 + 双向盲样抽检 + 审批协议 |
| `c7_ml_synthesis/` | ML 非线性合成候选层 |
| `shadow_output.py` | 影子输出的统一出口（**只写不读**，这是 shadow mode 的本质） |

### 2.6 `src/quant_swarm/ablation/` — 消融与可证伪（13 文件）

回答"这个机制真的有用吗"。每个层都能单独关掉，看指标掉多少。

| 文件 | 管什么 |
|---|---|
| ★ `orchestrator.py` | 消融编排器 |
| `minimal_kernel.py` | 最小可证伪内核（所有消融的基线） |
| `layer_switch.py` / `layer_state.py` | 层开关定义 / 层状态（可回退） |
| `comparator.py` | 开/关比较（分层判据） |
| `falsifiable_baseline.py` | 可证伪基准（分市场状态的 PnL 分布） |
| `promotion.py` | 晋升/降级协议 |
| `power_analysis.py` / `efficacy_budget.py` | 实际功效 / 功效预算声明 |
| `regime_split.py` | 分市场状态切分 |
| `runner.py` | 因子级消融 runner |

### 2.7 `src/quant_swarm/skills/` — 技能定义（**只有 md/yaml，没有 py**）

6 个角色，每个目录固定三件套：

```
skills/<角色>/
  ├── SKILL.md          人读的作业指导书（这个 Agent 该怎么思考）
  ├── spec.yaml         机器读的契约（输入输出 schema、工具权限）
  └── golden_cases.yaml 黄金用例（回归测试用）
```

六角色：`narrator` 不在其中，实际是 `analyst-technical` / `analyst-fundamental` / `codegen` / `debate-bull` / `debate-bear` / `validator`。

> **这三个文件受 `core/skill/contract_guard.py` 保护**：自动机制（Reflector / PromptGate / Orchestrator）写它们会被拒绝并记事件。

### 2.8 `scripts/` — 离线脚本（47 个，不参与运行时）

按前缀分四类，命名即职责：

| 前缀 | 管什么 | 例子 |
|---|---|---|
| `fetch_*` | 拉数据，只写 `raw/` | `fetch_ths_dump` `fetch_neodata_flow` `fetch_akshare_valuation` `fetch_sw_industry` |
| `build_*` | 融合建表，写 `parquet/` | `build_fused_all` `build_financials_full` `build_valuation_full` |
| `run_*` / `push_*` | 批量推进长任务（断点续跑） | `run_flow_batches` `push_batch` |
| `eval_*` / `compare_*` / `calibrate_*` | 评测与对拍 | `eval_flow_ic` `compare_ths_fused` `calibrate_capacity` |
| `migrate_*` | 数据/代码迁移（一次性） | `migrate_csv_to_parquet` |

### 2.9 `docs/` — 文档

| 文件 | 管什么 |
|---|---|
| `architecture.md` | v3.1 架构设计映射（**理念**，本文档是它的代码视角补充） |
| `storage_protocol.md` | 三层存储协议（raw/parquet/events 的详细约定） |
| `data_contract.md` | 数据契约规范 |
| `dsl_reference.md` | 因子表达式语言参考 |
| `data_fill_strategy.md` | 数据缺口补齐策略（各数据源评估记录） |
| `glossary.md` | 术语表（看不懂缩写先查这里） |
| `agent_interview_qa*.md` | Agent 面试模拟问答 |

---

## 3. 入口文件

### 3.1 程序启动入口

**这个项目不是 web 服务，没有 HTTP 服务器。** 启动方式有三种：

**① 主入口：最小内核（最常用）**
```bash
python -m quant_swarm.orchestration.run_min_kernel
# 或指定真实数据
# data_source="l1_multi" 时读 D:\quant_data
```

**② 全流程入口（跑全套）**
```bash
python -m quant_swarm.orchestration.run_full
```
它内部串三步：`run_min_kernel` → `run_shadow` → `run_ablation`

**③ 单轮入口**
```bash
python -m quant_swarm.orchestration.run_single_round
```

> ⚠️ **注意**：`pyproject.toml` 里**没有** `[project.scripts]`，所以没有 `quant-swarm` 这种命令行工具，也没有 `__main__.py`。只能通过 `python -m 模块路径` 或直接 `python 文件路径` 启动。

**各入口对应关系：**

| 你想干什么 | 入口文件 | 最终调到 |
|---|---|---|
| 跑一轮最小闭环 | `run_min_kernel.py` | `Orchestrator.run_research_cycle()` |
| 跑全套（内核+影子+消融） | `run_full.py` | 上面三个各跑一遍 |
| 只验证候选层新想法 | `run_shadow.py` | `candidate_tier/*` |
| 验证某机制是否真有用 | `run_ablation.py` | `ablation/orchestrator.py` |

### 3.2 "路由配置"入口

这个项目没有 URL 路由，但有**三种真正意义上的路由**：

**① LLM 路由（角色 → 用哪个大模型）**
```
core/llm/routing.py : ROLE_PROFILE
```
- `narrator` / `analyst_*` / `debate_bull` / `codegen` → `reasoning` 画像
- `debate_bear` → `diverse` 画像（**故意用不同 provider 制造去相关**）
- `proxy_screen` → `cheap` 画像
- 裁判 / 确定性角色 → **没有 provider**，给它配会直接报错

**这是唯一决定"哪个 Agent 用哪个模型"的地方**，改这里等于改全套产品。

**② 流水线路由（阶段怎么串）**
```
orchestration/orchestrator.py : run_research_cycle()
```
12 个 `saga.add_step(...)` 就是路由表本身。加阶段 / 调顺序都在这里。

**③ 数据源路由（读哪个数据）**
```
quant_ingest/registry.py                 数据源注册表
quant_ingest/panel_artifact.py           DEFAULT_BASE_SOURCE_ID = "fused"
scripts/run_research.py                  组合根：--source / --aux / --version
```
换基准数据源 = 在组合根传 `--source`（如 `fused_all` 全市场 5583 只），
产物身份随之变化，研究侧不感知。

### 3.3 核心状态管理入口

有**四个**状态入口，各管一层，不要混：

| 入口 | 文件 | 管什么 | 是不是真相源 |
|---|---|---|---|
| **① 事件流** | `core/event_log/sqlite_event_log.py`<br>`bootstrap.create_event_log()` 组合根显式注入 `SqliteEventLog` | 系统发生的**所有**状态变更，append-only | ✅ **唯一真相源** |
| **② 冻结配置** | `core/config.py`<br>`GLOBAL_KERNEL` / `GLOBAL_THRESHOLDS` | 阈值、核参数、家族分类，运行期不可改 | ✅ 只读真相源 |
| **③ 会话状态** | `core/session/manager.py` | 跨轮对话记忆、上下文窗口 | ❌ 事件流的投影 |
| **④ 因子记忆** | `core/memory/factor_memory.py` | 现有因子及其状态 | ❌ 事件流的投影 |

**判断标准很简单**：
- 能被删掉重建的 → 投影（③④）
- 删了系统就失忆的 → 真相源（①②）

这也解释了为什么 `checkpoint.py` 可以随便删——它是投影的加速缓存，不是真相源。

---

## 4. 依赖方向（改了会连带谁）

```
orchestration/     ← 总装，依赖下面所有层
      ↓
ablation/          ← 消融，能关掉任何层
      ↓
candidate_tier/    ← 候选，shadow mode
      ↓
main_tier/         ← 业务主干 L0–L7
      ↓
core/              ← 基础设施，不依赖任何业务层
```

**单向，无循环。** 所以：
- 改 `core/` 要小心——所有人都在用
- 改 `main_tier/` 只影响流水线
- 加新数据源 → 只动 `quant_ingest/`，加个 `*_source.py` 并注册
- 加新门控 → `main_tier/l5_vag/` 加文件 + 在 `gate.py` 接线

---

## 5. "我想改 X，该看哪个文件"速查表

| 我想… | 去哪 |
|---|---|
| 换 LLM 模型 / 加新 provider | `core/llm/routing.py` + `core/llm/config.py` |
| 调阈值（FDR alpha、熔断次数） | `core/config.py` 的 `GLOBAL_THRESHOLDS` |
| 加一个新的流水线阶段 | `orchestrator.py` 里 `saga.add_step()` + 写对应 `_lX_xxx` 方法 |
| 让某个因子能入库 | `main_tier/l5_vag/gate.py` 的判据 |
| 加一个新数据源 | `quant_ingest/` 新建 `xxx_source.py` + `registry.py` 注册 |
| 改因子表达式语言 | `core/dsl/functions.py`（加函数）+ `ast_layer.py`（白名单） |
| 改 Agent 的 prompt | `src/quant_swarm/skills/<角色>/SKILL.md`（**注意：手改才行，代码改会被拒**） |
| 加新事件类型 | 研究/流程侧 `core/events.py` 加常量；数据接入侧 `quant_ingest/events.py` 加常量 → 各处 `event_log.append()` |
| 调回测逻辑 | `core/backtest/` 对应文件 |
| 查"这个字段哪来的" | `quant_ingest/registry.py` + `docs/data_contract.md` |
| 查"这轮为什么拒了这个因子" | 查 `events.jsonl` 里 `FACTOR_REFEREE_REJECTED` / `gate_decision` |

---

## 6. 三个容易踩的坑

**① `main_tier/l3_evolution/` 不在流水线主链上**
它有完整的演化树、精英池、多样性约束，但 `run_research_cycle` 里**没有** `saga.add_step("l3_...")`。它是被 L5/L6 调用的能力库。第一次读代码容易以为漏了 L3 阶段。

**② "落库"不等于"写数据库"**
这个项目没有 MySQL/PostgreSQL 业务库。所谓落库 = 往 `events.jsonl` 追加事件 + 更新投影。想知道某个因子现在什么状态，要么查投影，要么重放事件。

**③ 根目录那三个 `.jsonl` 是跑出来的，不是配置**
`events.jsonl` / `audit_events.jsonl` / `approval_events.jsonl` 是运行时产物。删了不丢代码，丢的是**历史审计能力**。

---

*本文档由代码扫描生成，事实依据为各模块 docstring 与 `docs/architecture.md`。如需设计理念的完整论述，请读 `docs/architecture.md`。*
