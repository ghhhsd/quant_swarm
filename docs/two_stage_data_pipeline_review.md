# 两阶段数据驱动因子链路 · 第三方评审稿

> **定位**：把“因子从假设到准入、再到存续退场”的全链路写成可评审的设计事实陈述。
> 本文不提出新设计、不改代码，只做三件事：①按阶段拆清“谁产生、谁裁决、用什么数据裁决”；
> ②给出每个断言的代码出处；③如实列出尚未闭合的风险与待决项。
>
> **事实分级**（评审时请按此区分，全文逐段标注）：
> - `[代码事实]` —— 当前 `src/q*/` 实现，出处为 `文件:行号`；
> - `[实跑证据]` —— 已发生的真机/定向运行，出处为 `docs/discussion_ledger.md` 的 Q#；
> - `[设计推断]` —— 由代码与实跑推导、但未经实测验证的判断；
> - `[规划未落地]` —— 评审稿/台账里写了、但代码里尚不存在的机制。
>
> **事实源优先级**（冲突时从高到低，与 `ARCHITECTURE.md:5-9` 一致）：
> `src/q*/` 实现 > `src/tests/` + `src/skills/` > 设计文档 > `README.md`。

---

## 0. 评审摘要（先看这一页）

**核心论断**：整套系统是“**候选由模型产生，去留由数据裁决**”，裁决分两个互相独立的阶段。

| | 阶段一 · 准入（Admission） | 阶段二 · 存续（OOS governance） |
|---|---|---|
| 回答的问题 | 这个假设**能不能留下** | 已留下的因子**还该不该留** |
| 候选来源 | LLM 多角色 analyst→debate→plan→codegen 产出受限 DSL 表达式 `[代码事实]` | 事件流中非 RETIRED 因子 + 其 PROMOTED expression `[代码事实]` |
| 数据角色 | **裁决者**：子样本 IC、walk-forward OOS、统计门、经济门、分层回测、边际增益、叙事一致性 | **裁决者**：fused_all 面板真实前瞻收益的样本外 Sharpe + 截面 rank IC |
| 输入口径 | 本轮回测产物 `metrics` + 冻结阈值 `[代码事实]` | `close[t+1]/close[t]-1`，walk-forward 500/252/63 `[代码事实]` |
| 触发方式 | 12 步 Saga 每轮执行 `[代码事实]` | 独立命令，触发交外部调度 `[代码事实]` |
| 写入边界 | `VAG_DECISION` / `GATE_DECISION` / `PROMOTED` | `FACTOR_OOS_OBSERVATION` / `FACTOR_STATE_TRANSITION`；**不写 VAG_DECISION** |
| 状态机 | CANDIDATE→SHADOW→ACTIVE | ACTIVE→WATCH→DECAYING→DOWNWEIGHT→RETIRED |
| 解耦证据 | Saga 无第 13 步 `[代码事实]` | 独立 CLI `run_l6_lifecycle_review.py`，与挖掘 Saga 无调用关系 `[代码事实]` |

**给评审者的头号提醒**：阶段一的“数据裁决”目前**存在口径缺陷**——主链 L4 指标恒等零、门控吃到的是因子值而非收益序列，详见 §5 风险 R1。这不是文档修辞问题，是 `[代码事实]` + `[实跑证据]`，评审请优先判断 R1 是否阻断“准入阶段数据驱动”这一表述。

---

## 1. 全局链路与数据流

```text
[离线数据路]
scripts/fetch_*.py → D:/quant_data/raw/
scripts/build_*.py → D:/quant_data/parquet/fused_all/   ← 生产默认全市场 ~5576 只
                            │  qdata.load_fused_panel(root, window, source_id)
                            ▼
                     qpanel.Panel（三态 + provenance + artifact_id）
                            │
      ┌─────────────────────┴──────────────────────┐
      ▼                                            ▼
[阶段一 · 准入]                            [阶段二 · 存续]
12 步 Saga（run_agent_cycle.py）            run_l6_lifecycle_review.py
  LLM 提假设 → 数据裁决 → 晋升 ACTIVE      面板算真实 OOS → FSM 衰减降级
      │                                            │
      └──────────────┬─────────────────────────────┘
                     ▼
        qledger append-only SQLite 事实源（events/decisions/scores/trials）
                     ▼
       投影（FactorMemory / SkillStore / SessionManager）可删可重建
```
`[代码事实]` 出处：`ARCHITECTURE.md:36-69`、`ARCHITECTURE.md:91-106`、`ARCHITECTURE.md:118-152`。

**两条路的共同点与分界**：共用同一个 `Panel` 装配点（`qops/composition_root.py::_build_panel`）与同一事实源；分界在于阶段二**只读**已晋升因子的 expression 和面板，**不写** `VAG_DECISION`、不改 trial verdict、不碰 effect_key（`ARCHITECTURE.md:256`）。

---

## 2. 阶段一：准入 —— 假设从哪来、市场数据怎么裁决

### 2.1 12 步 Saga 全景 `[代码事实]`

出处：`ARCHITECTURE.md:91-106`；编排实现 `src/qorchestrator/orchestrator.py`。

| # | 阶段 | 真相源落点 | 在“数据驱动”中的角色 |
|---|---|---|---|
| 1 | `l0_freeze_and_invariants` | `qagents.l7_agent_evolution.frozen_params` + `qledger.config.threshold_commit` + `qverdict` | **定规矩**：冻结阈值与不变量，开局后不可临场改 |
| 2 | `l1_research_policy` | `qkernel.research.research_policy` | 确定性方向打分，**不调 LLM** |
| 3 | `l1_narrator` | `qagents.Narrator` + `qledger.intake` | 把方向变成可证伪叙事，写预承诺哈希 |
| 4 | `l1_proxy_screen` | `qagents.l5_vag.proxy_screener` + `qledger.trial_counter` | 便宜代理粗筛，并计 N |
| 5 | `l2_agent_coding` | `qagents.MultiAgentNetwork`（analyst→debate→plan→codegen） | **产假设**：受限 DSL 表达式 |
| 6 | `l4_sandbox_and_backtest` | `qkernel.l4_sandbox.sandbox` + `FactorEvaluator` + `qkernel.backtest` | AST/语义/契约检查 → 求值 → 指标 |
| 7 | `l5_invariant_referees` | `qverdict.InvariantRefereePanel` / `referee_isolate` | 裁判三票，子进程判定，**不产分数** |
| 8 | `l5_vag_gate` | `qagents.l5_vag.gate` + `qkernel.PortfolioBuilder` | **核心数据裁决**：统计 / 经济 / 分层 / 边际 / 叙事 |
| 9 | `l5_ablation` | `qagents.ablation.runner` + `efficacy_budget` | 消融对照，判断机制是否真有用 |
| 10 | `l6_shadow` | `qagents.l6_skillstore.skill_store` + `skill.loader` | 影子观察，只写不读 |
| 11 | `l6_promotion` | `factor_lifecycle` + `factor_memory` + `LineageGraph` | CANDIDATE→SHADOW→ACTIVE 状态机 |
| 12 | `l7_evolution_tick` | `NightlyGrader` / `QuarterlyReflector` + `l7_agent_evolution` | 夜间评分 / 反思 / prompt 门控 |

`qagents.l3_evolution` 不是第 13 步，是被 L5/L6 调用的能力库（`ARCHITECTURE.md:108`）。

### 2.2 假设产生侧：模型生成，但有硬边界 `[代码事实]`

- 表达式由 L2 多角色网络生成：`analyst → debate → plan → codegen`（`ARCHITECTURE.md:99`）。
- 约束有**单一真相源**，不是靠提示词自由发挥：
  - schema（`qagents.l2_agents.schema`）→ `DefensiveParser / validate_schema` 本地校验 + `schema_contract_text()` 进 system message；
  - DSL 白名单（`qkernel.dsl.functions` 的 `ALLOWED_FUNCS / ALLOWED_FIELDS / EXTENDED_ALLOWED_FIELDS`）→ `dsl_contract_text()` 进 codegen 的 system message；
  - 用户内容包在 `<untrusted_data>` 边界内（`ARCHITECTURE.md:186-199`）。
- AST 拒绝后把错误原因 + 符号全集回灌重试一次，`max_tokens=1024`（`ARCHITECTURE.md:199`）。
- 调用统一走 `qllm.AuditedLLMClient`：冻结角色路由、限流、熔断、成本闸门、快照、血统（`ARCHITECTURE.md:184`）。

**结论**：候选是“模型在约束内提假设”，**不是**市场数据自动产出公式。

### 2.3 数据裁决侧：门控顺序与判据 `[代码事实]`

`VaGGate.evaluate()`（`src/qagents/l5_vag/gate.py:77-320`）按顺序执行，**短路返回**：

| 顺序 | 检查 | 判据出处 | 不通过的结果 |
|---|---|---|---|
| 0 | 冷启动守卫 | `gate.py:115-124`：N≤0 写 `GATE_NO_TRIALS`，放行但 `needs_manual_review=True` | 暂缓转正（见 2.5） |
| 1 | 统计 | `statistical.py:28-109`、`gate.py:126-147`：符号稳定、`mean_oos_sharpe ≥ 0.3`、DSR ≥ 0.95、批次内 BH-FDR alpha=0.10 | `failure_stage=statistical` → negative_sample |
| 1.5 | 多样性 | `gate.py:149-175`：子集有效秩 / 共拥挤 / 结构近重复 | `failure_stage=diversity` |
| 2 | 经济性硬门 | `gate.py:177-205`：stress Sharpe ≥ 0、容量利用率 ≤ 0.8 | `failure_stage=economic` |
| 3 | 分层回测 | `gate.py:207-225`：多空分层单调性 | `failure_stage=layered_backtest` |
| 4 | 边际增益 | `gate.py:227-263`：边际 Sharpe ≥ 0.02，NW p 值批次内 BH-FDR | `failure_stage=marginal` |
| 5 | 叙事一致性 | `gate.py:265-300`：真实滚动 IC 序列 vs 预承诺方向 | `failure_stage=narrative` → mechanism_template |
| — | 全过 | `gate.py:302-320` | `admitted=True` |

**冻结阈值**（`src/qledger/config.py:68-82`，实例化于 `:401`，`frozen=True` 断言见 `statistical.py:26`）：

| 阈值 | 值 | 用途 |
|---|---|---|
| `fdr_alpha` | 0.10 | BH-FDR 显著性 |
| `dsr_threshold` | 0.95 | Deflated Sharpe 下限 |
| `marginal_gain_threshold` | 0.02 | 边际 Sharpe 下限 |
| `min_oos_sharpe` | 0.3 | 平均 OOS Sharpe 下限 |
| `marginal_gain_fdr_alpha` | 0.10 | 边际增益 FDR |

**窗口参数**（`walk_forward_split`，`src/qagents/l5_vag/oos.py:24-46`）：train=500 / oos=252 / step=63；不足 500+252=752 条时**静默退化为单窗**（`oos.py:39-45`）——见风险 R5。

**裁判纪律** `[代码事实]`：`qverdict` 三票由子进程判定、不产分数，且裁判不得被进化侧 import（`ARCHITECTURE.md:122,275`）。这是“数据裁决”与“模型提假设”之间的隔离墙。

### 2.4 代理粗筛（级联）`[代码事实]`

`src/qagents/l5_vag/proxy_screener.py:44-201`：
- 三档 `COLD_START / WARM / MATURE`（`:25-30`），阈值取自冻结表 `FROZEN_CASCADE_TIERS`（`:74-82`），**Agent 不得临场决定**；
- 冷启动只做语义+AST 双去重（阈值 0.3）与子样本单因子 IC（≥0.01）；样本 ≥500 才加分类器（阈值 0.6，`:57-61`）；
- 每层筛掉的叙事都计入 N（文件头 `:8`）。

### 2.5 晋升与人工复核闸门 `[代码事实]`

`orchestrator.py::_l6_shadow`（`:1488-1527`）与 `_l6_promotion`（`:1529-1628`）：
- 消融不稳健 → 写 `RETRACTED`、退回 CANDIDATE（`:1498-1506`）；
- `needs_manual_review=True` 且无 `manual_review_passed` → 写 `RETRACTED` + `SHADOW_ENDED(decision=retracted)`，**暂缓转正**（`:1542-1553`）；
- 转正时写 `PROMOTED`（payload 含 fid/hid/expression/lineage，`:1598-1608`），容量权重回写 lifecycle（`:1586-1597`）；
- 同一 fid 反复转正由 `_guard_transition_cycle` 熔断，默认上限 3（`:1664-1670`）。

---

## 3. 阶段二：存续 —— 样本外数据如何驱动退场

### 3.1 为什么独立、如何独立 `[代码事实]`

出处：`ARCHITECTURE.md:254,262`、`docs/discussion_ledger.md` Q105/Q108（`:1071-1085`）。

- 触发条件不同：L6 看新观察窗，L7 看 `skill_graded` 条数门槛；共用触发器必然互相空转。
- 失败隔离：L7 grade 是 best-effort（`orchestrator.py:1682`），L6 FSM 迁移须严格幂等。
- 幂等域不同：L6 锚点 `observation_ref`，L7 锚点 `n_grades_seen`。
- 共享的只有 `event_log`（append-only 事实源）。
- Saga 12 步**不含**第 13 步；治理入口是独立命令 `scripts/run_l6_lifecycle_review.py`（`ARCHITECTURE.md:262`）。

### 3.2 真实样本外指标的计算 `[代码事实]`

`src/qagents/l6_skillstore/oos_metrics.py`：

1. **前瞻收益**（`:62-78`）：`fwd[t] = close[t+h]/close[t] - 1`，末尾 h 行填 NaN，与分层回测 `fr[t+1]` 同口径。
2. **因子求值**（`:186-210`）：从面板 `get_tri("close")`，用 `FactorEvaluator` 求值 PROMOTED 的 expression（已过 AST 白名单）；失败抛 `OOSMetricsError`，上层跳过、不伪造指标。
3. **窗口切分**（`:153-155`）：复用 `l5_vag.oos.walk_forward_split`(500/252/63)。
4. **多空 Sharpe**（`:109-118,156-164`）：截面 zscore → `PositionBuilder` 建仓 → 组合收益 → 逐 OOS 窗年化 Sharpe → 跨窗均值。
5. **截面 rank IC**（`:81-106,166-173`）：逐期 Spearman，逐窗均值后跨窗再均值；无有效 IC 返回 `None`，**绝不喂 0**。

**严格隔离红线** `[代码事实]`：本旁路不写 `VAG_DECISION`、不改 trial verdict、不碰 effect_key、不触发指纹重算；VAG 的 `mean_oos_sharpe` 仍走原有 walk-forward 通道（`oos_metrics.py:6-14`）。

### 3.3 观察事件与两层幂等 `[代码事实]`

**观察事件** `FACTOR_OOS_OBSERVATION`（常量 `qledger/events.py:86`）， payload 必填字段（`oos_observation.py:24-27`）：
`fid / window_start / window_end / oos_sharpe / oos_ic / panel_fingerprint`；`oos_ic=None` 时额外写 `oos_ic_available=False`（`:50-63`）。

**observation_ref 的生成**：`observation_key = fid|window_start|window_end|panel_fingerprint`（`lifecycle_review.py:72-79`），是**确定性窗口 key**，可 replay 重建，不依赖 events.id。

**两层幂等严格分离**（`ARCHITECTURE.md:243-250`、`oos_observation.py:3-15`）：

| 层 | 键 | 职责 | 位置 |
|---|---|---|---|
| Effect replay | `run_id + fid + to_state`（观测值被剔除） | **单 run 崩溃恢复**，命中跳过写口 | `qledger/effect/state_replay.py` |
| 业务去重 | payload `observation_ref` | **跨 run 观察窗去重**：同 ref 不重复迁移 | `qagents/l6_skillstore/oos_observation.py` |

护栏 `[代码事实]`：`observation_ref=None` 零行为变更；一个 run_id 只绑一个 ref，否则拒绝（`oos_observation.py:95-119`）；ref **不进** effect_key（避免“换理由换键”令恢复永不命中）。

**去重锚点**：`review_cycle` 同时扫描 transition 的 ref 与 `FACTOR_OOS_OBSERVATION` 的窗口 key（`lifecycle_review.py:209-226`）——后者覆盖“状态未变、不写 transition”的观察，否则高 Sharpe 因子会重复计数。

### 3.4 FSM 衰减判据 `[代码事实]`

`src/qagents/l6_skillstore/factor_lifecycle.py`：

| 当前状态 | 迁移条件 | 动作 | 出处 |
|---|---|---|---|
| CANDIDATE / SHADOW | 进入样本外评估 | 先 `promote` 到 ACTIVE | `:366-369` |
| ACTIVE | `oos_sharpe < 0.3` 或 `oos_ic < 0.02` | → WATCH | `:384-390` |
| WATCH | `oos_sharpe < 0.1` 或 `oos_ic < 0.005` | → DECAYING | `:391-397` |
| DECAYING | 最近 3 次 history 中有 ≥2 次 decaying | → DOWNWEIGHT，权重 0.5 | `:398-407` |
| DOWNWEIGHT | `oos_sharpe < 0` 或 `capacity_status == "retired"` | → RETIRED，权重 0 | `:409-413` |
| 任意 | capacity watch / decaying | 独立降权 0.7 / 0.5 | `:415-419` |

- **IC 就绪守卫**（`:349-354,373-377`）：`oos_ic=None` → IC 判据整条禁用、只用 Sharpe；**绝不把缺失当 0**（否则 `0<0.02` 会把全池误判 WATCH）。payload 写 `oos_ic_available` 供审计。
- **合法迁移边**（`:50-61`）：禁止跳跃 / 倒退 / 复活；任意状态→RETIRED 合法。非法迁移写 `FACTOR_TRANSITION_REJECTED` 后抛 `IllegalTransitionError`（`:206-218`），不静默降级。
- **在池因子从事件流重建**（`lifecycle_review.py:89-106`）：因 `FactorLifecycleManager._states` **无 rebuild**，治理入口按 FACTOR_STATE_TRANSITION 的 append 顺序取每个 fid 最后一条 `to_state`，筛非 RETIRED。
- **expression 从 PROMOTED 事件重建**（`lifecycle_review.py:124-133`）。

### 3.5 L7 技能进化的触发 `[代码事实]`

`src/qagents/l7_agent_evolution/reflect_gate.py`：
- 门槛 `DEFAULT_N_GRADES_THRESHOLD = 90`（`:23`）；
- `reflect_gate_decision()` 判 `n_now - n_seen >= N`，`n_seen` 取最近 `L7_REFLECT_COMPLETED` 锚点的 `n_grades_seen`（`:64-93`）；
- **不用 wall-clock、不用 round_idx**（`:3-6`），遵循 v6.14 条数语义；
- 执行 reflect 后写可 replay 锚点（`:96-106`）；独立命令 `scripts/run_l7_reflect.py`（`ARCHITECTURE.md:262`）。

### 3.6 空切片警告抑制 `[代码事实]`

`src/qkernel/backtest/factor_eval.py::suppress_empty_slice_warnings()` 是 evaluator 层单一工具，只 filter `Mean of empty slice` / `Degrees of freedom <= 0 for slice` 两条精确消息，`positions.py` 复用（`ARCHITECTURE.md:258`）。**不改数值**：全 NaN 行仍 NaN，有效行与裸 `nanmean/nanstd` 逐元素一致；其它警告不受影响，`with` 退出后自动还原。

---

## 4. 两阶段共享的数据底座与事实源

### 4.1 面板口径 `[代码事实]`

- 生产默认 `source_id=fused_all`（全市场 ~5576 只），30 只主线 `fused` 由 `--source-id fused` 显式回退（`ARCHITECTURE.md:260`、`qops/composition_root.py`）。
- 函数级默认仍是 `fused`，保证既有测试/重放零行为变更（`qdata/fused_panel.py::load_fused_panel`）。
- 指纹与 builder_version 按源隔离，fused_all 用独立 `FUSED_ALL_PANEL_BUILDER_VERSION="fused-all-panel-1"`，跨源混用抛 `DataChangedError`。
- **数据现状警告** `[代码事实]`：`fused_all` 深度列稀疏（market_cap / pe / roe 空值 5,546~5,576/5,576），且最新分区停在 2026-12-03，落后主线 `fused`（12-16）8 个交易日；价量列覆盖正常（`ARCHITECTURE.md:260`、台账 Q113/Q117/Q118）。见风险 R3。

### 4.2 事实源与投影 `[代码事实]`

`qledger.event_log.SqliteEventLog`：append-only + content_hash + prev_id 哈希链 + INSERT-only 视图；四表 `events / decisions / scores / trials`（`ARCHITECTURE.md:158-167`）。`checkpoint / FactorMemory / SessionManager / SkillStateTracker` 都是**可删可 fold 重建**的投影，不是事实源。

---

## 5. 风险与待决项（评审重点）

> 以下均为 `[代码事实]` 或 `[实跑证据]`，不是猜测。按评审优先级排序。

### R1 · 主链门控用恒零假指标做真决策 —— `[代码事实]` + `[实跑证据]` · **最高优先级**
出处：台账 Q119（`:1195-1208`）、Q120（`:1210-1213`，状态 `TODO` 待拍板）。
- L4 指标 `ic = nanmean(arr - arr.mean(axis=1, keepdims=True))` 恒≈0（去行均值残差），`sharpe = ic*3 ≈ 0`（`orchestrator.py:1275-1280`）；
- 该值被当作 `net_sharpe` 记进 trial（`:1216-1223`），成为 BH-FDR 批次 p 值的输入（`statistical.py:72-84`）；
- 门控调用传 `net_returns = factor_returns = metrics.values`、`fwd_returns=None`（`:1325-1334`），即 `rolling_oos_sharpes` 对**二维因子值**算 mean/std，不是对收益序列；
- 经济性硬门 / 分层门因缺 `gross_returns+positions+turnover` / `fwd_returns` 被**跳过**（`gate.py:179-181,209`）；
- 内联实跑三种形状 ic = 3.9e-18 / -7.0e-19 / 0，量级 1e-17~1e-18，与用户实测一致。
- **含义**：阶段一“数据裁决”的设计意图成立，但**当前实现判的是假指标**。Q120 的修复（换真实回测 / 窗口策略 / universe / 是否仍需日频增量）待拍板，改动会触及 trial verdict、replay 指纹与全量基线。

### R2 · 主链无真实 OOS IC；治理旁路有但不同源 —— `[代码事实]`
出处：台账 Q110（`:1106-1125`）、Q119（`:1204`）。
- `StatisticalResult` 无任何 IC 字段（`l5_vag/result.py:9-30`），主链 `VAG_DECISION` 无 `oos_ic`；
- 治理旁路的 rank IC 是真实样本外值，但**只喂治理 FSM**，不回接主门（Q119 新意①）；
- 这是方案 C 的临时态：IC 就绪守卫保证不误判，但阶段一的统计门仍缺 IC 维度。

### R3 · fused_all 深度稀疏 + 更新滞后 —— `[代码事实]`
出处：台账 Q113/Q117/Q118（`:1144-1154,1174-1180,1188-1193`）。
- Q118 状态 `TODO`、实施中：全市场深度数据已落盘但未接进主线宽表，`build_fused_all.py:150-151` 默认 `--deep-source fused`；
- 生产默认已切 fused_all，因此深度稀疏是当前全量口径的核心缺口；
- **评审含义**：阶段二“全量面板”在价量维度成立，在深度维度尚不成立。

### R4 · 观测触发尚未接外部调度 —— `[代码事实]`
出处：台账 Q111 边界（`:1134`）、`ARCHITECTURE.md:262`。
- `run_l6_lifecycle_review.py` / `run_l7_reflect.py` 已可运行，但触发频率交外部调度（显式命令/每日任务），项目内无调度器；
- 阶段二是“命令可用、自动未接”，评审不应假定它已按日/按窗自动运行。

### R5 · OOS 窗口静默退化 —— `[代码事实]` + `[实跑证据]`
出处：台账 Q119（`:1201`）、`oos.py:31-45`。
- 样本不足 752 条时退化为单窗，train≈1 天、OOS≈全样本；
- 实跑 T=118→1 窗(train 0-1, oos 1-118)、T=2428→27 窗、T=2928→35 窗。
- 含义：短窗口上的 walk-forward 统计意义有限，阶段一与阶段二共用此切分函数。

### R6 · N 与 batch_id 的工程态 —— `[代码事实]`
出处：台账 Q119（`:1203`）、`orchestrator.py:336,427`。
- N 为进程内内存态；`batch_id` 默认常量 `batch_001`，组合根未显式传时所有轮次共用。
- 这与 BH-FDR 的“批次内多重检验”语义直接相关，冷启动放行亦受其影响。

### R7 · “价格类水平因子天然通过、中心化因子天然失败” —— `[设计推断]`
出处：台账 Q119（`:1206`）明确标注为推断、非实测。
- **不得当结论传播**，需接真实回测后实测验证。

---

## 6. 实跑证据（已发生，可复核）

| 事项 | 结果 | 出处 |
|---|---|---|
| 治理旁路真实 fused 首跑 | 3 观察 / 3 推进 / 跨 run 幂等 duplicates=3 | 会话记录 P0 阶段结论（工作日志 `2026-12-16.md` Q111 前段） |
| 全量口径端到端 | fused_all，2024-01-01~2025-12-31，485×5415 面板，3 因子，`observations=3 / advanced=3`，42s，stderr 空；观察事件指纹 == fused_all ≠ fused 30 只 | Q115（`:1185`） |
| 空切片抑制后真跑 | 2020-01-02~2025-12-31，stderr `RuntimeWarning` 计数 = 0，`observations=3 / advanced=3 / duplicates=0`，与抑制前数值一致 | Q114（`:1160`） |
| 完整真机 12 步 Saga | exit=0，LLM 调用从 7/7 失败修为 0 失败 | Q95（`:941-950`） |
| 真机 backtested | 3→6（Q97/Q99） | Q97/Q99（`:959-981`） |
| 全量回归 | 1515 passed / 5 skipped / 0 failed；架构守卫 129 passed；doc_baseline 5 passed | `docs/test_baseline.json` + commit `747d1d6` |

> 说明：末行基线数字与 `git HEAD=747d1d6` 一致；工作区另有 Q118 实施中的未提交改动，与本文无关，评审请以 commit 内容为准。其中“完整真机 12 步 Saga exit=0”出自 Q95，真机 backtested 3→6 出自 Q97/Q99，均早于本 HEAD。

---

## 7. 给评审者的问题清单

1. **R1 是否阻断“准入阶段数据驱动”的表述？** 若阻断，阶段一的正确描述应为“设计上数据裁决、实现待修复”。
2. 阶段一的 OOS Sharpe 与阶段二的治理 OOS Sharpe **口径不同源**（前者走 VAG 通道，后者走只读旁路）；是否应统一，还是刻意隔离？
3. R3 的深度稀疏是否阻断“全量口径已打通”的表述？价量与深度是否应分开声明？
4. 阶段二触发归属：外部调度器、每日任务、还是事件订阅？Q108 建议不共用调度通道，是否采纳？
5. 窗口参数（500/252/63）两阶段共用的退化策略是否需要按样本量分档？
6. L7 条数门槛 N=90 的经验来源与调参纪律：改 N 是否需重新 commit 阈值？
7. R6 的 `batch_id` 常量是否应在生产装配中显式按轮生成，以对齐 BH-FDR 的批次语义？

---

## 8. 出处索引

- 代码地图与约束链：`ARCHITECTURE.md`（§1.2、§3、§4、§6、§6.1）
- 决策台账：`docs/discussion_ledger.md`，重点 Q95/Q96/Q97/Q99、Q105–Q111、Q113–Q120
- 测试基线：`docs/test_baseline.json`
- 主链 L4 取证：`docs/l4_metric_gate_forensics.md`（Q119 决定撰写；如未生成则以台账 Q119 为准）

*本文为现状评审稿，不含新设计。任何结论变更需同步修订本文并更新台账对应 Q#。*
