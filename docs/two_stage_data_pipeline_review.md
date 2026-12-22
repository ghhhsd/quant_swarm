# 两阶段数据驱动因子链路 · 第三方评审稿

> **定位**：把“因子从假设到准入、再到存续退场”的全链路写成可评审的设计事实陈述。
> 本文按阶段拆清“谁产生、谁裁决、用什么数据裁决”，给出每个断言的代码出处，
> 并如实标注数据边界与待决项。
>
> **口径状态（2026-12-18 更新，Q123）**：链路**已实现全阶段数据驱动**。准入阶段
> 曾因 L4 恒零假指标（原 R1）而不成立，现已修复：真实正价格面板走真实组合收益/
> 前瞻收益/rank IC 口径（见 §2.3、§5 R1），合成面板回退旧简化路径保证零回归。
> 已解决的项标注 `[已修复]`，仍属数据边界/待拍板的项保留并明确标注（R3 已由 Q118
> 解决、R4 外部调度、R5 短窗口退化已用全历史 27 窗真机坐实规避、R6 待拍板策略）。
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
| 输入口径 | 真实面板：多空组合收益 + 前瞻收益 + rank IC；冻结阈值 `[代码事实]` | `close[t+1]/close[t]-1`，walk-forward 500/252/63 `[代码事实]` |
| 触发方式 | 12 步 Saga 每轮执行 `[代码事实]` | 独立命令，触发交外部调度 `[代码事实]` |
| 写入边界 | `VAG_DECISION` / `GATE_DECISION` / `PROMOTED` | `FACTOR_OOS_OBSERVATION` / `FACTOR_STATE_TRANSITION`；**不写 VAG_DECISION** |
| 状态机 | CANDIDATE→SHADOW→ACTIVE | ACTIVE→WATCH→DECAYING→DOWNWEIGHT→RETIRED |
| 解耦证据 | Saga 无第 13 步 `[代码事实]` | 独立 CLI `run_l6_lifecycle_review.py`，与挖掘 Saga 无调用关系 `[代码事实]` |

**给评审者的头号提醒（已消除）**：阶段一曾因 L4 恒零假指标而不构成数据裁决（原 R1）。现已在真实面板上改为真实口径，`oos_sharpe/oos_ic` 由前瞻收益算出并喂入门控；合成面板因伪 close（含负值）被守卫拦下、回退旧简化路径（零行为变更）。修复的真机证据见 §6，代码出处见 §2.3/§5 R1。**“全阶段数据驱动”这一表述现在成立**，但请连同 R5（样本量数学边界）与 R6（batch_id 策略待拍板）一并评审——它们是数据驱动的“质量/可比性”边界，不改变“是否用数据裁决”这一性质。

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

**主链喂入门控的数据口径 `[已修复]`（Q123 / 原 R1）**：门控 `VaGGate` 本身无误（其单测用一维真实收益，见 `test_l5_gate.py:44-49`），缺陷曾在主链传参。`orchestrator.py::_compute_metrics` 现对**真实正价格面板**改用
`src/qagents/l6_skillstore/main_chain_metrics.py::compute_main_chain_metrics`：从 `close` 构造前瞻收益 `fwd[t]=close[t+1]/close[t]-1`、多空持仓得一维组合收益 `net_returns[t]=Σₐ pos[t,a]·fwd[t,a]`、逐 OOS 窗算年化 Sharpe 与截面 rank IC；`_l5_vag_gate`（`orchestrator.py:1320+`）把 `net_returns`/`fwd_returns` 作为真实序列传给门控，令统计门/分层门/边际门判真指标。守卫：真实 fused_all 面板实测 close 覆盖率 96.14%、有限值全正（min 0.78）→ 通过；合成测试面板 `rng.normal(0,0.01)` 含负值 → 拒绝、回退旧简化路径（零行为变更）。真实口径不写事件、不改 trial 记账时机、不碰 effect_key。守卫测试 `src/tests/core/test_main_chain_real_metrics.py`（8 项，含负向对照）。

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
- **数据现状** `[代码事实]`：`fused_all` 深度列稀疏问题已由 Q118 修复（统一估值源 `valuation_full` + 重建高覆盖宽表，深度覆盖从 30 只提升到约 5,000 只）；但最新分区仍停在 2026-12-03，落后主线 `fused`（12-16）8 个交易日，属数据侧 ETL 更新滞后（Q113/Q117），价量列覆盖正常。见风险 R3。

### 4.2 事实源与投影 `[代码事实]`

`qledger.event_log.SqliteEventLog`：append-only + content_hash + prev_id 哈希链 + INSERT-only 视图；四表 `events / decisions / scores / trials`（`ARCHITECTURE.md:158-167`）。`checkpoint / FactorMemory / SessionManager / SkillStateTracker` 都是**可删可 fold 重建**的投影，不是事实源。

---

## 5. 风险与待决项（评审重点）

> 以下标注 `[已修复]` 的项已闭合；其余为 `[代码事实]`/`[实跑证据]` 的数据边界或待拍板项。按评审优先级排序。

### R1 · 主链门控用恒零假指标做真决策 —— `[已修复]`（Q123，2026-12-18）
原问题出处：台账 Q119（`:1195-1208`）、Q120（`:1210-1213`）。
- 原缺陷：L4 指标 `ic = nanmean(arr - rowmean)` 恒≈0、`sharpe=ic*3≈0`，被当 `net_sharpe` 记 trial；门控传二维因子值当收益、`fwd_returns=None` 令分层/经济门跳过。
- **修复**：真实正价格面板改用 `main_chain_metrics.compute_main_chain_metrics`（真实组合收益 + 前瞻收益 + rank IC），`_l5_vag_gate` 把真实 `net_returns`/`fwd_returns` 喂门控；合成伪 close 被守卫拦下回退旧路径。
- **验证**：真机 fused_all（485×5415）产出 `oos_sharpe=1.0745`、`oos_ic=-0.0198`（非恒零）；定向 8 项 + 回归 111 项 + 全量 1536 项全过；合成路径零变更。
- **保留边界**：Q120 的“窗口策略 / universe 真实筛选 / 是否仍需日频增量”未拍板（见 R5/R6），属策略级，不改变“判真指标”这一事实。

### R2 · 主链无真实 OOS IC ——— `[已修复]`（Q123，随 R1 一并接回）
原出处：台账 Q110（`:1106-1125`）、Q119（`:1204`）。
- 原缺陷：`StatisticalResult` 无 IC 字段，主链 `VAG_DECISION` 无 `oos_ic`；治理旁路有真值却不回接主门。
- **修复**：R1 的真实口径同时算出逐 OOS 窗 rank IC（`oos_ic`）与真实 `net_returns`，喂统计门与叙事一致性；治理旁路仍严格隔离（不写 VAG_DECISION），两者各自数据源一致——均为 `close[t+1]/close[t]-1`。

### R3 · fused_all 深度稀疏 + 更新滞后 —— `[部分修复]`（深度已修 Q118，滞后未处理）
出处：台账 Q113/Q117/Q118（`:1144-1154,1174-1180,1188-1193`）。
- **已修**：Q118 统一估值源 `valuation_full` 并重建高覆盖宽表，深度覆盖从 30 只提升到约 5,000 只。
- **未修**：fused_all 最新分区停 2026-12-03，落后主线 8 个交易日（数据 ETL 更新滞后，Q113 待决是否建日更任务）。
- **评审含义**：阶段二“全量面板”的价量与深度维度均已成立，仅新鲜度滞后，属数据侧、非链路口径问题。

### R4 · 观测触发尚未接外部调度 —— `[代码事实]`
出处：台账 Q111 边界（`:1134`）、`ARCHITECTURE.md:262`。
- `run_l6_lifecycle_review.py` / `run_l7_reflect.py` 已可运行，但触发频率交外部调度（显式命令/每日任务），项目内无调度器；
- 阶段二是“命令可用、自动未接”，评审不应假定它已按日/按窗自动运行。

### R5 · OOS 短窗口静默退化 —— `[代码事实]` + `[实跑证据]` · 长窗口规避已坐实
出处：台账 Q119（`:1201`）、`oos.py:31-45`。
- **措辞精确化**：752 = train 500 + oos 252，是**单次取数窗口**喂给切窗函数的
  `n_obs` 门槛，**不是磁盘数据总量不足**。磁盘 `fused` 2930 天 / `fused_all`
  2436 天，均远超 752（`ls parquet/*/date=*` 实测）。
- `n_obs < 752` 时退化为单窗：对 485 天是 train[0:233]/oos[233:485]，仍有
  252 天真实样本外；对 T=118（测试短样本）才是 train≈1 天、oos≈全样本。
- 单窗后果集中在**稳健性判据**：`oos_sharpes` 列表仅 1 个元素 → `std=0`、
  `sign_stable` 恒 True（`all(signs) or not any(signs)` 单元素必真，`statistical.py:43-48`），
  这两道门形同虚设；`mean_sharpe` 只是单一时段快照。因子**值**的计算
  （`FactorEvaluator` 逐截面）与 OOS 指标的真假**不受影响**。
- **全历史多窗真机（2026-12-18 坐实）**：fused_all 2016-12-05~2026-12-15，
  面板 2436×5585，`walk_forward_split(2436,500,252,63)` 切出 **27 窗**（非退化），
  因子 `ts_mean(close,5)` 的 `oos_sharpe=0.2956`、`oos_ic=-0.0196`；逐窗 Sharpe
  `std=0.6293`、`sign_stable=False`（23 正/4 负）——多窗下稳健判据**真实生效**。
- 含义：R5 是可规避的**取数窗口配置问题**，非数据资产缺陷；评审/生产应取 ≥752
  天（最好全历史）窗口，短窗口（如对照用的 485 天）处于退化态、稳健性证据弱。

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
| 主链真实口径真机验证（Q123） | fused_all（485×5415）`oos_sharpe=1.0745`、`oos_ic=-0.0198`、`net_returns=(485,)`，旧恒零口径为 `nan`；守卫确认有限值全正、覆盖率 96.14% | 本次真机冒烟（2026-12-18，`verify_r1_real.py` 对 fused_all 2024-01-01~2025-12-31） |
| R1 修复定向/回归 | 定向 8 passed（`test_main_chain_real_metrics.py`）+ 主链门控回归 111 passed（合成路径零变更） | 本次实跑（2026-12-18） |
| 全历史多窗真机（R5 规避坐实） | fused_all 2016-12-05~2026-12-15，面板 2436×5585，切 **27 窗**（非退化）；`ts_mean(close,5)` 的 `oos_sharpe=0.2956`、`oos_ic=-0.0196`；逐窗 `std=0.6293`、`sign_stable=False`（23 正/4 负）| 本次全历史冒烟（2026-12-18，`verify_full_history.py`，5m） |
| 全量回归 | 1536 passed / 5 skipped / 0 failed（基线 1528 + R1 修复 8 项，零回归） | 本次全量 pytest（2026-12-18） |
| 真实 LLM 主链（Q127，口径修好后首次完整跑） | fused_all 2023-01-01~2026-12-15，面板 957×5573；`N=9 / backtested=4 / promoted=0`，2 次门控裁决（statistical 与 layered_backtest 淘汰），exit=0，22m28s；4 个真实表达式来自 LLM（如 `-ts_std(returns,60)`、`ts_rank(returns,250)`） | 本次真机（2026-12-18，`real_main3.db`，Q127） |
| 真实运行下游闭环 | 同一事件库：L6 真实面板治理 `observations=0`（因 promoted=0）；L7 真实 LLM 反思门槛 4≥1、`proposals=0`、锚点已写；`export_report` 按真实事件降级导出 exit=0 | 本次真机（Q127） |
| L7 `.env` 加载修复复跑 | Q127 中 `proposals=0` 实为 `run_l7_reflect.py` 未加载 `.env` 致 provider 回落无密钥 openai；补 `_load_env` 后以同样 4 条真实评分复跑产出 **3 条 Skill Learnings 提案**（codegen / debate-bear / analyst-fundamental），锚点 `n_proposals=3`；全量 1578 passed | 真机（Q128，2026-12-21） |
| Effect 读回重放 | RESUME 首跑写 107 条 Effect 快照；READ_ONLY 重建 exit=0 / `N=0`（读回不重复计数）/ 事件数 462→462 零 append | 本次真机（Q127，`real_resume.db`） |
| Q127 全量回归 | 1577 passed / 5 skipped / 0 failed | 本次全量 pytest（2026-12-18） |
| OTel 风格只读观测页（Q129） | 真机 `--real` 主链 465 事件 → 1 trace（真实 `run_id`）/ 107 span（73 `llm:*` + 9 `agent_hop:*` + 24 `stage:*` + 1 `run`）/ 10 项 metrics，`verify_chain` OK；`attribution` 显式区分 6 条自带 `scope` 与 459 条 `run_phase_window` 归属；导出前后源库 sha256 不变 | 真机（2026-12-21，Q129，`scripts/observability_page.py`） |
| 观测页本地 HTTP 实时刷新（Q130） | `--serve` 仅 loopback 只读服务；`/api/model` + SSE `/stream` 按 `(COUNT, MAX(id), -wal)` 指纹增量推送，跑期新事件实时进入 Trace/Metrics/Logs，源库 sha256 不变；Node 模拟 DOM 与 CLI 端到端均验证通过 | 定向 11 passed + CLI/DOM 验证（2026-12-22，Q130） |
| 失败 span 归因与辩论 `max_tokens` 定档（Q131） | Q129 归档 5 个 ERROR span 全部来自 `codegen_failed`（3 预算剪枝 + 1 无 JSON 块 + 1 AST 白名单）；真实 LLM 扫描 4096/6144/8192/12288 四档 24 次 + 4096 多轮 12 次，36/36 `stop`，completion 峰值 2180，故维持 `DebateAgent.max_tokens=4096`，升档零收益且线性放大预算扣减 | 真机 36 次调用 + 定向 23 passed（2026-12-22，Q131） |
| 失败分类纠偏与预算剪枝观测解耦（Q132） | `classify_codegen_failure` 将「未找到 JSON 块 / JSON 解析失败 / SchemaViolation」归入 `schema_validation`（修 Q129 seq315 误标）；观测页仅把 `codegen_failed`+`budget_exceeded` hop 标 `OK`/`outcome=budget_pruned`，真失败仍 `ERROR`，新增 `qs.codegen.failures` 按类分布与 `Budget Pruned` KPI，原始事件与 `event_log_refs` 零隐藏 | 定向 40 passed + 负向对照 + 基线 1594（2026-12-22，Q132） |
| 辩论格式回灌重试与 Codegen AST 纠错增强（Q133） | `AgentFailure.format_error` 精确标记 `DefensiveParser` 结构错误；`DebateAgent` 仅对此类错误做 1 次同 provider 回灌重试并写 `llm_call_retried`（`trace_id`/`retry_of`），传输/预算错误不重试；`CodegenAgent` AST 纠错由 1 次提至 2 次并回灌被拒符号与累积历史，AST 白名单不放宽；首次成功与 STUB/replay 零行为变更 | 定向 49 passed + 真机正向烟测（2 次调用零重试）+ 基线 1598（2026-12-22，Q133） |
| 画像级 model 贯通真实 HTTP 请求（Q134） | `audited_client` 将 `effective_model` 写入 payload、`adapter.chat` 优先取 `payload["model"]`，消除此前 `REASONING_MODEL=qwen3.7-plus` 在指纹里正确但实际请求发成 provider `pinned_model=qwen-plus` 的纪律断点；缺省回落 provider 层，STUB/replay 零变更 | 定向 117 passed / 4 skipped + 旧行为负向对照 + 真机单调用 `served_model=qwen3.7-plus` + 基线 1600（2026-12-22，Q134） |

> 说明：Q118/Q121/Q122 的真机数据修复已提交（commit `a7bf3f3`、`73e4cf8`）；本文 R1 修复见 Q123 提交。其中“完整真机 12 步 Saga exit=0”出自 Q95，真机 backtested 3→6 出自 Q97/Q99，均早于本 HEAD。

---

## 7. 给评审者的问题清单

> 原第 1 问（R1 是否阻断“数据驱动”表述）已由 Q123 修复消除，不再列为待决。以下问题仍开放：

1. 阶段的 OOS Sharpe / rank IC 现在**同源**（均为 `close[t+1]/close[t]-1` 的真实前瞻收益），但主链走 VAG 通道、治理走只读旁路；是否应共享同一计算实现，还是刻意隔离（当前选择隔离，避免 VAG verdict 被旁路污染）？
2. 阶段二触发归属：外部调度器、每日任务、还是事件订阅？Q108 建议不共用调度通道，是否采纳？（R4，设计如此，未接调度）
3. ~~窗口参数退化策略是否按样本量分档？~~ **已澄清（2026-12-18）**：R5 不是数据总量问题而是取数窗口配置；全历史 2436 天已切 27 窗真机坐实非退化，规避方式是取 ≥752 天窗口。是否要按样本量分档仅影响短窗口的对照实验，不改变"用数据裁决"的性质。
4. L7 条数门槛 N=90 的经验来源与调参纪律：改 N 是否需重新 commit 阈值？
5. R6 的 `batch_id` 常量是否应在生产装配中显式按轮生成，以对齐 BH-FDR 的批次语义？（策略待拍板，会触及 verdict/replay/基线）
6. Q120 剩余的“universe 真实筛选”是否接入（通路存在、组合根未传）？

---

## 8. 出处索引

- 代码地图与约束链：`ARCHITECTURE.md`（§1.2、§3、§4、§6、§6.1）
- 决策台账：`docs/discussion_ledger.md`，重点 Q95/Q96/Q97/Q99、Q105–Q111、Q113–Q123
- 测试基线：`docs/test_baseline.json`
- 主链 L4 取证：`docs/l4_metric_gate_forensics.md`（Q119 撰写；R1 修复见 Q123）
- R1 修复实现：`src/qagents/l6_skillstore/main_chain_metrics.py`、`orchestrator.py::_compute_metrics`/`_l5_vag_gate`；守卫 `src/tests/core/test_main_chain_real_metrics.py`

*本文为现状评审稿，不含新设计。任何结论变更需同步修订本文并更新台账对应 Q#。*
