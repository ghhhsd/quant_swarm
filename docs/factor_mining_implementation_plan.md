# 因子挖掘冷启动流程：代码改造方案

> 目标：把设计文档中的阶段 0–10 因子挖掘链路，从"零件齐全、没有总装"变成一条可运行、可审计的生产路径。
>
> 参照流程：阶段 0 冻结前置 → 1 确定性选方向 → 2 Narrator 叙事 → 3 代理粗筛 → 4 L2 编码 → 5 回测沙箱 → 6 统计门 → 7 消融 → 8 Shadow → 9 Promotion → 10 L7 反馈进化。
>
> **最新章节**：`v5.5 上下文工程与记忆系统：设计增量（已实施）`——四条增量与两条 P0 验收用例已全部落地并通过全量测试（533 passed）。

## 实施状态（2026-11-21，收尾批次完成后）

批次一~五 + 收尾批次**全部实施完成**。端到端冒烟测试
`tests/orchestration/test_cold_start_e2e.py` 验证：11 阶段 Saga 全部执行、
N 真实进入 DSR/FDR 分母、零因子被统计门正确拒绝、注入放行门控时因子能
shadow → promoted 并进入 FactorMemory。

**最终验收**：全量 `pytest` 为 **509 passed / 2 skipped / 0 failed**
（48 个 warning 来自合成/回测空切片、regime 分组自由度不足、未安装 lightgbm 跳过）。
相比改造前 `369 passed / 128 failed`，失败已清零。

原"已知降级"均已消除：

1. `SyntheticDataGenerator` 日期改为 `datetime.date`，`FactorEvaluator` 与
   `RestrictedEnv` 的滚动统计形状修复；`CSVDataSource` / `APIDataSource`
   从 `NotImplementedError` 改为可读实现并支持 `as_of`。
2. `SandboxLayer.check` 增加 PIT/未来函数静态检查，`execute` 输出 regime
   分层指标并随 `backtested` 事件落地；新增 `ablation/runner.py` 生成
   去子成分/换参数/换数据源三类变体，阶段 7 消费真实 PnL。
3. Shadow 记录 `started_at`/`ends_at`/`threshold` 并写
   `shadow_started`/`shadow_ended`；`FactorState` 增加 CANDIDATE/SHADOW，
   `FactorLifecycleManager`、`FactorMemory`、`LineageGraph` 与晋升状态一致。
4. L7 的 `prompt_gate` 时间窗改为解析后的时间戳比较、`verified` 在验证事件
   落地后回写；`EventLog.query(filter=...)` 已支持；active learnings 注入
   L2 prompt（含 `is_shadow` 过滤）；两套 ResearchPolicy 收敛到 core 唯一实现。
5. `FactorMemory` 同时存表达式，代理筛使用真实代码做去重参照。
6. 收尾批次还修复了历史兼容问题：`EfficacyBudget` 默认推导、`NoveltyThresholdCommitter`
   参数别名、审批记录 numpy 标量 JSON 化、原子提交分区级 `_SUCCESS`、
   功效分析按合并标准差计算、平方根冲击成本、DSL 数值比较兼容、dtype 契约、
   幂等状态机与旧 polars 测试 API。

## v5.4 双入口模式实施状态（批次六~十）

批次六~十已按建议顺序全部落地：把原"单一自主流水线"升级为
**用户叙事 + 自主系统探索双入口、单一流水线**。用户入口只改变 provenance
与配额，不改变下游 NarrativeGate / ProxyScreener / L2 / Sandbox / VaG /
Ablation / Shadow / Promotion / L7 的任何闸门规则。

### 已完成内容

| 批次 | 交付 | 关键文件 |
|---|---|---|
| 六 | 事件 schema 与数据结构 | `core/events.py`、`core/intake/schema.py` |
| 七 | 双入口汇流与预算拆分 | `core/intake/budget.py`、`core/intake/narrative_intake.py`、`orchestration/orchestrator.py` |
| 八 | N 口径、effective N、post_hoc 双层判定 | `core/stats/post_hoc.py`、`core/stats/trial_counter.py`、`main_tier/l0_governance/*`、`main_tier/l5_vag/gate.py` |
| 九 | TaxonomyRegistry 冻结与家族提案 | `core/taxonomy/registry.py` |
| 十 | DriftSentinel 与 L7 shadow-finalize | `core/drift/sentinel.py`、`main_tier/l7_agent_evolution/prompt_gate.py`、`serialization.py`、`orchestration/orchestrator.py` |

### 关键不变量

1. **三条通道预算**：`user_directed ≤ 40%`、`agent_autonomous ≥ 40%`、
   `epsilon_explore ∈ [10%, 20%]`（小样本无法同时满足时 epsilon 退化为 0）；
   三条通道之和恒等于预算。用户超额提交写 `narrative_intake_rejected` 排队拒绝。
2. **来源只影响配额与记账**：统一 `NarrativeRecord` 进入下游；下游不得按
   `source` 改变闸门；用户生产叙事计入 N，acceptance 只计 `N_acceptance`。
3. **统计口径**：同 `cluster_id` 的近邻变体只贡献一个独立试验；
   `VaGGate` 用 `min(N, ceil(effective_N))` 做 DSR/FDR 分母。
4. **post_hoc 双层**：同一哈希/近邻叙事已回测 → `post_hoc=true`，不计生产 N；
   同家族已 admitted 且用户叙事更晚 → `suspected_post_hoc=true`，单列报告。
5. **Taxonomy 冻结**：未知家族写 `family_proposal`；生产叙事在未批准前被拒绝，
   只有 acceptance 叙事可暂时落到 `other`；批准后写
   `family_proposal_decided` + `taxonomy_version_committed`。
6. **漂移可见**：`DriftSentinel` 从事件流计算用户占比、家族熵、提案通过率、
   窄方向变体爆炸率，触发时写 `drift_alert`，不直接阻断流水线。
7. **L7 闭环**：`PromptGate.finalize_due()` 提供事件驱动复核入口；
   Orchestrator 阶段 10 调用它并写 `shadow_finalized`；排队写
   `prompt_learning_queued`，释放时通过回调触发下一条。

### v5.4 验收测试

- `tests/core/intake/test_schema.py`
- `tests/core/intake/test_budget_split.py`
- `tests/core/intake/test_narrative_intake.py`
- `tests/core/stats/test_v54_trial_counter.py`
- `tests/core/taxonomy/test_registry.py`
- `tests/core/drift/test_sentinel.py`
- `tests/main_tier/l7_agent_evolution/test_prompt_gate.py`
- `tests/orchestration/test_v54_dual_entry.py`

**最终验收**：全量 `pytest` 为 **526 passed / 2 skipped / 0 failed / 48 warnings**。

---

## v5.5 上下文工程与记忆系统：设计增量（已实施）

> 来源：对"上下文工程 + 记忆系统"评估的交叉复核。两路独立证据（一路读代码行号、一路读设计公理）收敛到同一结论——**系统当前风险不在设计错误，而在"设计→实现断层 + 验收清单未覆盖接通"**。核心诊断：**问题不是记忆系统不够，而是记忆系统太多、接通的太少**。
>
> 状态：**四条增量 + 两条 P0 已全部实施并通过测试**（2026-11-21）；第一次架构审查的 P0/P1/P2 缺口亦已全部补齐（见下方"补遗"）。准入条件统一为"可失败的验收断言"，禁止只接线不补验证。全量 `pytest` 为 **541 passed / 2 skipped / 0 failed / 48 warnings**。

### 实施落地对照

| 增量 | 落地文件 | 关键断言 |
|---|---|---|
| 1 Learnings+N | `main_tier/l2_agents/network.py`（构造前挂 provider + `learning_pairs`）、`orchestration/orchestrator.py`（`_ensure_defaults` 构造 SkillStateTracker + provider；`_l2_agent_coding` 写 `learning_injected` 且 N 溯源） | `test_learning_injection_changes_prompt_hash_and_counts_n` |
| 2 显式压缩 | `core/context/assembler.py`（ContextAssembler：真实 token 计数、immutable 块不可裁、post_hoc 物理隔离、压缩写 `context_compacted`） | `test_compaction_is_explicit_and_immutable_protected`、`test_post_hoc_*` |
| 3 记忆骨架 | `core/session/manager.py`（改为 `memory_recorded` 事件投影 + `apply_event`/`rebuild`；append_* 生产写入）；`orchestrator` 创建 session 并写三层记忆 | `test_session_memory_is_event_projection` |
| 4 位点校验 | `core/memory/projection_check.py`（`verify_projection`：抽样全量重放比对，不一致写 `projection_checksum_mismatch` 并自动 rebuild） | `test_projection_seq_mismatch_triggers_rebuild` |

新增事件常量：`CONTEXT_COMPACTED`、`MEMORY_RECORDED`、`PROJECTION_CHECKSUM_MISMATCH`、`LEARNING_INJECTED`（`core/events.py`）。
新增测试文件：`tests/core/context/test_v55_context_engineering.py`（7 项）。

### 补遗：第一次架构审查 P0/P1/P2 缺口（2026-11-21）

首轮 v5.5 只落地了"交叉复核四刀"，第一次架构审查列出的 P0/P1/P2 仍有 3 个 P0 停留在方案状态。本轮一并补齐：

| 项 | 问题 | 落地 | 测试 |
|---|---|---|---|
| P0-A 回放顺序 | `FactorMemory.rebuild`/`LineageGraph.rebuild` 按 event_type 分组回放，跨类型时序错乱 | 改为按 EventLog 物理 append 顺序回放（append-only 日志的天然因果序） | `test_factor_memory_rebuilds_in_append_order_not_event_type` 等 |
| P0-B 状态机分叉 | `SkillStore.__init__` 只重建投影不重建状态机，重启后写倒退事件 | `SkillStateMachine.apply_event/rebuild`，构造时按事件流重建 | `test_skill_store_state_machine_rebuild_after_restart` |
| P0-C 权重事件化 | `retire`/`update_state` 的 `weight_multiplier` 只写内存，投影层看不到 | 权重进 `factor_state_transition.payload`；状态不变仅降权写 `factor_weight_updated`；`FactorMemory.apply_event` 消费 | `test_weight_change_is_eventized_and_projected` 等 |
| P1 作用域 | Event 无 session/user/tenant/run，全局日志无法隔离 | 作用域写入 payload 保留键 `_scope`（天然进哈希链、向后兼容）；`EventLog.append(..., scope=)`、`query(..., scope=)` 子集匹配 | `test_event_scope_is_hashed_and_filtered` |
| P2 清理 | `PromptStore.retract` 空实现、Learnings 无去重、v3.4 遗留无弃用标记 | `retract` 按 hash 撤回 + 写 `prompt_retracted`；`append` 内容去重；`SharedMemory`/`RuntimeEngine` 加 `DeprecationWarning`；修 `_format_working` 丢 output_hash | `test_prompt_store_retract_and_dedup` 等 |

新增测试文件：`tests/core/test_p0p2_gaps.py`（8 项）。

### 裁定总表

| 刀 | 批评要点 | 裁定 | 并入条款 |
|---|---|---|---|
| Ⅰ | Learnings 进 prompt 改变输出分布 = 新开一条会被结果筛选的搜索维度，必须计入 N | 接受 | 增量 1 |
| Ⅱ | 静默截断改 fingerprint、破血统 | 部分接受（"绝不**静默**截断"≠"绝不截断"；超预算必须降级，但要显式化） | 增量 2 |
| Ⅲ | "两套二选一"前提错——两套都是死代码，问题是"以哪套 schema 复活" | 接受 | 增量 3 |
| Ⅳ | checkpoint 增量位点是缓存，必须可被全量重放证伪 | 接受 | 增量 4 |

### 增量 1：Learnings 接线与 N 记账同步（对应刀Ⅰ）

**问题**：`BaseAgent._inject_learnings` 的 `learnings_provider` 默认 `None` 且全项目零传入，`prompt_builder.build_prompt_with_learnings` 无生产调用点——L7 已晋升 Learnings 进不了主干 prompt。但"接线"不是纯工程：Learnings 一旦改变 LLM 输出分布，就等于新开一条会被结果筛选的搜索维度，必须计入 N，否则会重演"N 最后一米空着"。

**设计约束**：

1. `counted_in_n` 由 `trial_counter` 派生，**禁止生产者自报**（与 v5.4 口径唯一原则一致）。
2. Learnings 生效的那一期，`SearchBatchCounter` 的 N 必须 +1 且可被断言；`effective_n`、`cluster_id` 沿用 v5.4 定义。
3. 接线只打通读路径，不改变 NarrativeGate / ProxyScreener / VaGGate 的任何闸门规则（与 v5.4"来源只影响配额与记账"同构）。

**落地**：orchestrator 在阶段 4 构造 `MultiAgentNetwork` 时注入 active learnings provider；在同阶段用 `GovernanceLayer.record_trial` 记录一条 `screening_level=L2_ENCODED`、`provenance=learning_injected` 的试验。

**验收断言**：构造一个带 active Learnings 的 `SkillStateTracker`，跑一次 prompt 组装与记账，断言 (a) Learnings 文本出现在最终 prompt，(b) `prompt_hash` 随 Learnings 变化（证明进入血统主键而非被覆盖），(c) 该批 `get_trial_n()` 增加 1 且 `counted_in_n=True`。

### 增量 2：上下文裁剪走显式压缩事件（对应刀Ⅱ）

**问题**：token 全靠 `len(str)//4` 估算，`Session.max_context_tokens=128000` 定义后从未被检查；没有 compaction、没有工具结果截断、没有按优先级裁剪。

**设计约束**（不可让步）：

1. **绝不静默截断**。任何送入 LLM 的内容删减都必须落成一条显式 `context_compacted` 事件，含压缩前后 hash，可从事件流重算。
2. **System Prompt 与契约层不可裁**；只允许裁工作记忆、会话摘要、工具结果。
3. 真实 token 计数照收（替换 `len//4`），超预算必须有降级路径，否则 OOM——但降级走 `BudgetGuard` 的显式压缩钩子，不 circumvent 指纹纪律。

**落地**：新增 `ContextAssembler` 统一按 `role + mode` 组装上下文（叙事 / Learnings / 因子记忆摘要 / 工具 schema / 预算），裁剪时写 `context_compacted`；`AuditedLLMClient` 的 fingerprint 基于压缩后内容计算并与事件引用对齐。

**验收断言**：构造一个必然超预算的上下文，断言 (a) 产出 `context_compacted` 事件且前后 hash 可复算，(b) System Prompt 原文完整保留，(c) 压缩后 prompt 的 fingerprint 与事件中记录的一致。

### 增量 3：以投影模式为骨架复活记忆层（对应刀Ⅲ）

**问题**：两套记忆系统并存且都是死的——v5.1 `core/session`（`SessionManager` 只在测试/README，README 自标"骨架实现"）、v3.4 `SharedMemory`（挂在 `RuntimeEngine._call_llm` 的 `NotImplementedError` 上，全项目无人实例化）；真正跑的 `MultiAgentNetwork.run()` 不注入任何记忆，`SessionManager.append_*` / `SharedMemory.update_*` 零生产调用。

**设计决策**：

1. 这不是"从两个活的里选一个"，而是"以哪套 schema 复活"。以 `SessionProjection` 的 `rebuild() + apply_event()` 为**唯一骨架**——理由是它与 `EventLog` 投影纪律一致（可回放、可对账），`FactorMemory`、`LineageGraph`、`SkillStore` 均用此模式。
2. v3.4 `SharedMemory` 整体废弃；`runtime_engine.py` 循环式编排废弃，保留 `network.py` 流水线式编排（与第 8 节"明确不做的事"一致）。
3. 复活后的三层记忆职责：working 留内存（本轮循环）、session 落事件（本轮摘要）、long_term 用已验证 Learnings（走 `SkillStateTracker`，与 `SessionProjection` 同模式）。

**验收断言**：跑一轮后，断言 (a) 新建 session 写 `session_created`、关闭写 `session_closed`，(b) `SessionProjection.rebuild()` 恢复的会话状态与增量投影一致，(c) 三层记忆各有至少一条生产写入事件，不存在零调用的方法。

### 增量 4：增量位点配抽样全量重放校验（对应刀Ⅳ）

**问题**：所有投影构造时全量 `rebuild()`，无增量位点；若直接加 `last_seq` 位点而不校验，位点损坏会造成"静默的投影错误"，与"applied.verified 永不翻转"是同一类隐患。

**设计约束**：

1. 增量位点是**可失效的缓存**，必须能被证伪：每 K 期或每次启动，对若干 session 做全量 replay 并与增量结果比对，不一致即告警并强制重建。
2. 位点损坏不得静默吞掉——写 `projection_checksum_mismatch` 事件，升级人工审查权重。

**落地**：为 `SessionProjection`（及 `FactorMemory`/`LineageGraph`）加 `last_seq` 与抽样重放钩子；校验逻辑与位点更新在同一个 `EventLog` 事务边界内。

**验收断言**：人为损坏一个 `last_seq`，断言 (a) 抽样重放触发并检出不一致，(b) 写 `projection_checksum_mismatch` 事件，(c) 投影自动 rebuild 后与全量重放结果一致。

### 两条新增 P0 验收用例

1. **注入断言**（对应增量 1、3）：Learnings 文本进入最终 prompt 且 `prompt_hash` 随之变化；三层记忆各有生产写入者。
2. **post_hoc 上下文层隔离**（增量外补漏）：构造一个含 `post_hoc` 因子的上下文，断言决策类 Agent 的 prompt 中不出现其结论字段——v5.4 的 `pre_registered/post_hoc` 只在 N 记账与报告层区分，未在上下文组装时做物理隔离，LLM 在生成阶段就可能看到不该用于决策的事后信息。

### 推进顺序

```
增量 3（记忆骨架复活） ──┐
                          ├──> 增量 2（ContextAssembler + 显式压缩） ──> 两条 P0 验收
增量 1（Learnings+N）  ───┘
增量 4（位点校验，可并行、独立验收）
```

每批结束单独跑该批断言。增量 1 的第一条验收必须是"Learnings 生效期 FDR 分母 +1 可被断言"，否则按刀Ⅰ 的原话——等于把"N 最后一米空着"原样搬进新模块。

---

## 0. 现状诊断（动手前必读）

### 0.1 一句话结论

各阶段的**组件大多存在**，缺的是把它们串起来的编排，以及三个让整条链路"看起来在跑、实际统计失效"的断点。

### 0.2 流程阶段 → 代码落点对照

| 阶段 | 流程要求 | 现有组件 | 状态 |
|---|---|---|---|
| 0 | 冻结阈值 / 数据契约 / invariant 注册 | `core/config.py` 的 `FrozenThresholds`、`GLOBAL_THRESHOLDS`；`data_contract.md` | 部分：`frozen_params.py:116` 的 `commit_grading` 无调用者，参数是运行时常量而非哈希锚定 |
| 1 | 确定性 ResearchPolicy 打分 + 配额 | `core/research/research_policy.py:66`、`main_tier/l3_evolution/research_policy.py:80`（**两套并存**） | 有组件，无 `direction_selected` 事件，无生产调用方 |
| 2 | Narrator 生成可证伪叙事 | `Narrative` 数据结构、`narrative_gate.py:51-86` 校验、`hypothesis_pool.py:65` 重建 | **完全缺失生成者**：全仓库无 `Narrator` / `generate_narrative` |
| 3 | 代理粗筛（成本闸门） | `l5_vag/proxy_screener.py:43` `ProxyScreener`，含 COLD_START/WARM/MATURE 级联 | 仅测试调用，无生产调用方 |
| 4 | L2 编码 + Schema/沙箱 | `l2_agents/network.py` `MultiAgentNetwork` | 组件完整（本轮已统一 LLM），未接主链路 |
| 5 | 回测沙箱 + regime 分层 | `l4_sandbox/sandbox.py:32` `SandboxLayer`、`l5_vag/layered_backtest.py` | 组件存在，未接主链路；真实数据源 `core/data/source.py:182,218` 的 `load` 是 `NotImplementedError` |
| 6 | DSR/FDR 统计门 | `l5_vag/gate.py:26` `VaGGate`，四道检查 + N 口径 | 实现完整，但 **N 恒为 0**（见 0.3） |
| 7 | 消融与归因 | `ablation/` 目录、`l5_vag/marginal.py` | 有组件，未接主链路 |
| 8 | Shadow 观察期 | `candidate_tier/shadow_output.py:14,22`、`run_shadow.py` | 骨架：硬编码因子的 shadow 演示，判据不进主干晋升 |
| 9 | Promotion 转正 + 血统封版 | `l6_skillstore/factor_lifecycle.py:74` `FactorLifecycleManager`、`skill_store.py` | 有 active→retired 状态机，但无 CANDIDATE/SHADOW；`FactorMemory` 无生产写入者 |
| 10 | L7 反馈进化 | `l7_agent_evolution/` 全部 | 骨架：learnings 未注入 L2 prompt；`prompt_gate` 有时间窗与 `verified` 缺陷 |

### 0.3 三个静默失效（P0，必须先修）

**失效 1：N 分母永远是 0**

调用链 `GovernanceLayer.record_trial`（`main_tier/l0_governance/governance.py:97`）→ `TrialCounter.record_trial`（`main_tier/l0_governance/trial_counter.py:22`）→ `SearchBatchCounter.record`（`core/stats/trial_counter.py:67`）在**生产代码中没有任何调用者**。而 `VaGGate.evaluate`（`l5_vag/gate.py:84`）用 `self.gov.get_trial_n(batch_id)` 做 DSR/FDR 分母。N=0 意味着多重检验校正完全没生效——"系统越自主、统计门越严"的设计承诺落空。

附带问题：`TrialCounter.record_trial` 签名只有 `(batch_id, hid, net_sharpe, n_obs, consume_backtest)`，缺 `screening_level`；而 `SearchBatchCounter.record` 有该参数。流程明确要求"被代理打分筛掉的也计入 N"，参数不通透就做不到。

**失效 2：流程事件名没有落地**

`direction_selected` / `narrative_proposed` / `proxy_screened` / `l2_encoded` / `backtested` 只在 `core/stats/trial_counter.py:24-30` 作为 `ScreeningLevel` 枚举值定义，生产代码实际写的是 `trial_recorded`、`vag_decision`、`factor_state_transition`。血统链和 N 口径对不上。

**失效 3：状态投影只建不更新**

`FactorMemory`（`core/memory/factor_memory.py:34`）、`LineageGraph`（`core/lineage/lineage_graph.py:33`）、`SessionProjection` 都只在构造时 `rebuild()`，事件流追加后视图陈旧。因子转正写了 `factor_state_transition` 事件，但没有任何代码把它投影回 `FactorMemory`——而流程的"转正即成为下一轮去重参照物"依赖这个投影。

### 0.4 编排层总断点

`orchestration/orchestrator.py:164-184` 的 7 个节点全是 `return ctx` 桩：

```
_l0_check_budget / _l1_narrative_gate / _l2_agent_coding /
_l4_sandbox_check / _l5_vag_gate / _l6_factor_memory / _l3_elite_pool
```

且 `orchestration/run_single_round.py:49` 调用的是 `orchestrator.run(round_idx)`，而类中只有 `run_research_cycle()`——入口本身就是断的。节点顺序也与流程不符（缺方向/叙事/代理筛/消融/Shadow，`l3_elite_pool` 却排在最后）。

---

## 1. 改造总原则

1. **契约先行，代码跟随**：先统一事件名表和数据契约，再接线。否则接完还要返工。
2. **不重写已有组件**：`ProxyScreener`、`VaGGate`、`MultiAgentNetwork`、`FactorLifecycleManager` 都有真实逻辑，改造是"调用 + 参数透传 + 状态衔接"，不是重写。
3. **每个阶段必须留结构化事件**：失败也要写，理由必须可回查。这是流程的硬约束，也是后续消融和 L7 打分的数据源。
4. **N 口径唯一**：所有筛选点统一走 `GovernanceLayer.record_trial`，禁止任何模块自行计数。
5. **冷启动降级显式化**：无历史 / 无因子库 / 无真实数据时，跳过就写 `*_skipped=true`，不静默。
6. **收敛而非并存**：两套 `ResearchPolicy`、两套编排范式（network 流水线 vs runtime_engine 循环）收敛到一套。

---

## 2. 批次一：让 N 分母与事件名真实（P0）

**为什么先做**：这是整条链路的"真相层"。N 不真实，后面所有门控结论都不可信；先接链路只会放大假阳性。

### 2.1 新增 `core/events.py`：事件名常量表

集中定义流程事件名，消除散落字符串：

```python
DIRECTION_SELECTED   = "direction_selected"
NARRATIVE_PROPOSED   = "narrative_proposed"
PROXY_SCREENED       = "proxy_screened"
L2_ENCODED           = "l2_encoded"
BACKTESTED           = "backtested"
GATE_DECISION        = "gate_decision"
ABLATION_DONE        = "ablation_done"
SHADOW_STARTED       = "shadow_started"
SHADOW_ENDED         = "shadow_ended"
PROMOTED             = "promoted"
RETRACTED            = "retracted"
STAGE_UPGRADED       = "stage_upgraded"
```

同时在 `core/events/__init__.py`（若建包）re-export。保留 `trial_recorded`、`vag_decision`、`factor_state_transition` 作为**内部审计事件**，与流程事件并存——不要删除，它们是现有测试的依赖。

### 2.2 修改 `core/stats/trial_counter.py`

- `ScreeningLevel`（L24-30）：保持现有五个层级，不要新增 `PROPOSED` 之外的计数层级。`PROPOSED` 不计 N 的规则（L83）是对的，与流程一致。
- `TrialRecord`（L33-53）：新增字段 `narrative_hash: str = ""`、`policy_hash: str = ""`、`dedup_skipped: bool = False`，用于冷启动降级留痕。
- `record()`（L67-86）：写事件名改用 `core.events.TRIAL_RECORDED` 常量；`to_dict()` 带上新字段。
- `ScreeningLevel` 的 `get_n()` L88-90 语义保持不变（按 hid 去重）。

### 2.3 修改 `main_tier/l0_governance/trial_counter.py`

`record_trial()`（L22）：

```python
def record_trial(self, batch_id, hid, net_sharpe, n_obs,
                 screening_level: ScreeningLevel,   # 新增，必填
                 narrative_hash: str = "", policy_hash: str = "",
                 dedup_skipped: bool = False,
                 consume_backtest: bool = True) -> TrialRecord:
```

- 把 `screening_level` 及新字段透传给 `self._counter.record(...)`。
- `consume_backtest` 的配额扣减只在 `screening_level >= BACKTESTED` 时执行——代理筛和编码阶段不应扣回测配额（这是流程"成本闸门"的本意）。

### 2.4 修改 `main_tier/l0_governance/governance.py`

`record_trial()`（L97-101）：签名加同样的参数并透传到 `self.trials.record_trial(...)`。

### 2.5 在五个筛选点插入记账调用

| 阶段 | 调用位置（新增） | screening_level | 备注 |
|---|---|---|---|
| 3 代理筛 | `l5_vag/proxy_screener.py` `screen()` 返回决策处 | `PROXY_SCREENED` | 被拒的也要记（流程要求"筛掉也计入 N"），`dedup_skipped=True` 当无因子库 |
| 4 编码 | `l2_agents/network.py:run()` 拿到 codegen 结果后 | `L2_ENCODED` | 失败的也记，带 `reason` |
| 5 回测 | 沙箱执行完毕写 `backtested` 事件处 | `BACKTESTED` | 带 `net_sharpe`、`n_obs` |
| 6 统计门 | `l5_vag/gate.py:evaluate()` 写 `vag_decision` 前后 | `ADMITTED`（仅通过时） | 拒绝的记为 `BACKTESTED` 即可，避免重复计数 |
| 10 复核 | `l7_agent_evolution/prompt_gate.py` `finalize()` | 独立 N | 用 `SearchBatchCounter` 另一 batch_id，不与因子 N 混 |

### 2.6 修改 `l5_vag/gate.py`：N  guarding

在 `evaluate()`（L63-84）取到 `n_trials` 后加 fail-closed 检查：

```python
if n_trials <= 0:
    # 冷启动首批允许放行，但必须记录"未做多重检验校正"并升级人工审查权重
    self.event_log.append("gate_no_trials", {...})
```

二选一：(a) 冷启动首批显式降级放行 + 强制标记 `needs_manual_review=True`；或 (b) 直接拒绝。流程的意思是前者（"冷启动时 DSR 门槛相对宽松，但随次数增加自动收紧"），推荐 (a)。

### 2.7 验收

- 新增测试：串起 `ProxyScreener → Network → Sandbox → VaGGate`，断言 `gov.get_trial_n(batch_id) == 被筛过的叙事数（含被代理筛掉的）`。
- 断言事件流里 `proxy_screened` / `l2_encoded` / `backtested` / `gate_decision` 按序出现。

---

## 3. 批次二：补 Narrator（P0）

**为什么必须补**：阶段 2 是冷启动第一轮唯一的因子来源。没有它，人工不提供 `Narrative` 时整条链路无输入（当前 `Narrative` 只在测试里手工构造）。

### 3.1 新增 `main_tier/l1_favor/narrator.py`

```python
class Narrator:
    """把 ResearchPolicy 分配的 (family, quota) 变成可证伪叙事。"""
    def __init__(self, llm: AuditedLLMClient, governance: GovernanceLayer,
                 event_log: Optional[EventLog] = None): ...

    def propose(self, family: str, quota: int, policy_result: ResearchPolicyResult,
                batch_id: str) -> List[Narrative]:
        ...
```

实现要点：

- Prompt 硬性要求三要素：**机制 + 可观测变量 + 预期符号**，缺一即由 `NarrativeGate` 拒绝（不要靠 LLM 自觉）。
- 叙事写进 `Narrative` 数据类（`narrative.py`，字段 `economic_logic` / `mechanism_family` / `falsifiable_statement`），用现有 `NarrativeGate.commit()`（`narrative_gate.py:51-86`）算 `narrative_hash` 并锁定。
- 每条写 `narrative_proposed` 事件（含 `narrative_hash`、`policy_hash`、`family`、`quota`），并以 `ScreeningLevel.PROPOSED` 调 `record_trial`（不计 N，但留 proposed 痕迹）。
- LLM 走上一轮已统一的 `AuditedLLMClient.complete_sync`，`role="narrator"`，temperature 建议 0.7（比 analyst 0.5 更发散）。

### 3.2 配套修改

- `StubLLMClient`（`l2_agents/llm_client.py`）：加 `role == "narrator"` 分支，返回符合 `Narrative` 三要素的 JSON。否则所有用 Stub 的集成测试会在这一步断掉。
- `core/config.py` `AGENT_CAPABILITIES`：加 `"narrator": {"llm_call", "narrative_propose"}`。
- `main_tier/l1_favor/__init__.py`：用现有 PEP 562 懒加载机制导出 `Narrator`（不要改成急切导入，会重新引入 l1↔l2 循环）。
- 收敛 `ResearchPolicy`：保留 `core/research/research_policy.py` 为唯一实现；`main_tier/l3_evolution/research_policy.py` 改为 re-export 或删除。两处的 `compute()` 签名不同（`core` 版见 L72-76），统一前先确认调用方。

---

## 4. 批次三：Orchestrator 总装（P0）

**这是"总开关"**。前两批做完后再接，否则接线时会带着错误统计跑通。

### 4.1 修改 `orchestration/orchestrator.py`

**补入口**：新增 `run(round_idx)` 方法作为 `run_research_cycle()` 的别名/包装，兼容 `run_single_round.py:49` 的调用。签名需接受 `session_id` 与 `context`，或显式改 `run_single_round.py` 的调用——二选一，别两边都留。

**替换 7 个空桩为 11 个真实节点**，按流程顺序：

| # | 节点名 | 动作 | 写的事件 |
|---|---|---|---|
| 0 | `l0_freeze_and_invariants` | 校验 `FROZEN_*` 哈希、invariant 层就位 | `invariants_verified` |
| 1 | `l1_research_policy` | `ResearchPolicy.compute()` → 配额队列 | `direction_selected` |
| 2 | `l1_narrator` | `Narrator.propose()` 逐 family | `narrative_proposed` |
| 3 | `l1_proxy_screen` | `ProxyScreener.screen()` + 记账 | `proxy_screened` |
| 4 | `l2_agent_coding` | `MultiAgentNetwork.run(narrative, commitment)` | `l2_encoded` / `codegen_failed` |
| 5 | `l4_sandbox_and_backtest` | `SandboxLayer.check/execute` + regime 分层 | `backtested` |
| 6 | `l5_vag_gate` | `VaGGate.evaluate()` | `gate_decision` |
| 7 | `l5_ablation` | 消融变体检验 | `ablation_done` |
| 8 | `l6_shadow` | 影子序列注册 | `shadow_started` |
| 9 | `l6_promotion` | 状态机 + 血统封版 | `promoted` / `retracted` |
| 10 | `l7_evolution_tick` | 条件触发 grader/reflector | `prompt_learning_verification_result` |

**Saga 补偿**：给每个有副作用的节点配 `compensation`（追加 `saga_step_compensated` 事件），尤其是 5/6/9——回测写入、门控决策、转正状态。

**CircuitBreaker/Bulkhead**：当前 `SagaExecutor.execute()`（L43-72）没有用到 `self.circuit_breaker` 和 `self._bulkheads`。接线时至少在 LLM 节点外包一层 `get_bulkhead(role)`；但注意 `Bulkhead.acquire()`（L115）是 non-blocking，失败要有明确降级路径，不能静默跳过。

### 4.2 修改 `orchestration/run_single_round.py`

- L49 的 `orchestrator.run(round_idx)` 对齐到新方法。
- 构造 `Orchestrator` 时注入依赖：`governance`、`llm`（`create_llm_client()`）、`event_log`、`sandbox`、`gate`、`skill_store`。当前只构造了部分（见该文件 L30-50）。

### 4.3 验收

- 端到端冒烟测试：StubLLM + 合成数据跑完一轮，断言 11 个事件按序出现、N > 0、无 `NotImplementedError`。
- 用这个测试替代各模块各自的 FakeLog 假通过。

---

## 5. 批次四：接通已有组件（P1）

| 阶段 | 文件 | 具体改动 |
|---|---|---|
| 1 | `core/research/research_policy.py` | `compute()` L72 加冷启动降级：当 `pool_family_counts` 全 0 且 `recent_decay_signals` 空时，退化为 `GLOBAL_FAMILY_REGISTRY` 先验配额，并在 `policy_inputs` 里标 `cold_start=True` |
| 3 | `main_tier/l5_vag/proxy_screener.py` | `screen()` 接 Orchestrator；冷启动无因子库时，`dedup` 分支跳过并写 `dedup_skipped=True`；`CascadeStage.decide()`（L74-78）的升档条件从模块常量改为 `FROZEN_*` 哈希锚定 |
| 4 | `main_tier/l2_agents/network.py` | 已被上一轮 LLM 改造统一；只需在 Orchestrator 节点里正确构造并注入 `commitment`，并把 `all_calls` 里的 `LLMCallRecord` 并入事件流 |
| 5 | `main_tier/l4_sandbox/sandbox.py` | `check()` L41 加 PIT/未来函数静态检查（流程要求）；`execute()` L58 输出 regime 分层指标，供 `VaGGate.evaluate(regime_sharpes=...)` 使用 |
| 5 | `core/data/source.py` | `CSVDataSource.load` L182 / `APIDataSource.load` L218 从桩改为最小可读实现，支持 `as_of` 参数；`ParquetDataSource` 已真实实现，冷启动优先用它跑通链路 |
| 6 | `main_tier/l5_vag/gate.py` | 已完成四道检查；只需接 N 与事件名（批次一），并把 `regime_sharpes` 真正用于叙事一致性判定（L202 目前用单相关系数伪造 `ic_series`，见 L196-197） |
| 7 | `ablation/` | 选一个入口（建议 `ablation/promotion.py` 或新建 `ablation/runner.py`），对通过门控的因子生成 3 类变体：去子成分 / 换参数 / 换数据源；写 `ablation_done`，不稳健则退回 CANDIDATE |
| 8 | `candidate_tier/shadow_output.py` + `run_shadow.py` | 把硬编码因子的 shadow 演示改为消费真实 `promoted` 候选；`ShadowOutput` 加 `started_at`/`ends_at`/`threshold`，到期写 `shadow_started`/`shadow_ended` |
| 9 | `main_tier/l6_skillstore/factor_lifecycle.py` + `skill_store.py` | 扩展 `FactorState`（L26-32）加 `CANDIDATE` / `SHADOW`；`register()` L92 初始状态改为 `CANDIDATE`；`promote()` 在 shadow 达标后转 `ACTIVE` 并写 `promoted`；血统封版用 `content_hash.py` 固化整条链 |
| 9 | `core/memory/factor_memory.py` + `core/lineage/lineage_graph.py` | 加 `on_event(event)` 增量投影钩子（构造时 rebuild 保留，用于冷启动）；订阅 `promoted` / `factor_state_transition` / `ablation_done`，让因子池成为真正的投影视图 |
| 10 | `main_tier/l7_agent_evolution/prompt_gate.py` | 修 `verified` 永不置 True（L158）、时间窗字典序比较（L185,188）、`EventLog.query(filter=...)` 不支持（serialization.py L31,58）；把 `get_active_learnings` 真正注入 `l2_agents/prompt_builder.py`（L14 已有 `is_shadow()` 过滤） |

### 关于表达式生成的收敛

当前三路并存：LLM codegen（`l2_agents/codegen.py`）、模板硬编码（`ablation/minimal_kernel.py:64-81`）、字符串遗传（`l3_evolution/evolution.py:385`）。方案：

- 生产链路只走 LLM codegen + DSL AST 白名单。
- 模板保留在 `ablation/`，仅作基线对照，不进主链路（避免"硬编码模板冒充挖掘结果"）。
- 字符串遗传要么升级为 `FactorExpression` AST 变换（复用 `l3_evolution/factor.py:9`），要么明确标注为实验性并在文档中降级。
- 同步修 `codegen.py:88,117-119`：prompt 广告的 `skewness_20`/`ema_20` 等字段不在 `ALLOWED_FIELDS` 白名单里，会导致 LLM 按提示生成的表达式被自己的 AST 门拒绝。

---

## 6. 批次五：冻结与数据契约（P1，可与批次四并行）

1. `main_tier/l7_agent_evolution/frozen_params.py:116` `commit_grading()` 加生产调用：在阶段 0 节点调一次，写 `params_committed` 事件（含哈希）。把 `validate()` 里的 `assert` 改为显式校验（`python -O` 下 assert 失效）。
2. `docs/data_contract.md` 落地为代码：`core/data/contract.py`，定义 Parquet schema、`as_of` 语义、PIT 过滤函数；`SandboxLayer.check()` 引用它做静态合规检查。
3. 级联升档条件（流程阶段 5 的 COLD_START/WARM/MATURE）写成冻结表 `FROZEN_CASCADE_TIERS`（窗口 / 池 / 频率 / 算力预算 / 升档判据），`stage_upgraded` 事件引用其哈希，禁止 Agent 临场决定。

---

## 7. 验收标准（整条链路的 Definition of Done）

1. **可运行**：`pytest` 全量收集 0 错误；新增端到端冒烟测试用 StubLLM + 合成数据跑完一轮 11 阶段，无空桩、无 `NotImplementedError`。
2. **统计真实**：`gov.get_trial_n(batch) > 0` 且等于被筛过的叙事数（含代理筛掉的）；`VaGGate` 的 FDR 分母来自该 N。
3. **血统完整**：每个阶段失败都有结构化事件与 `rejection_reason`；`promoted` 事件的因子能用 `LineageGraph` 重放完整链路。
4. **状态一致**：`FactorMemory` 的 active 因子集合 == `FactorLifecycleManager.get_active_factors()`。
5. **闭环接通**：L7 的 active learning 出现在下一轮 `Narrator` / `AnalystAgent` 的 prompt 里（可断言 prompt 文本包含 learning 内容 hash）。
6. **冷启动降级留痕**：无历史 / 无因子库 / 无真实数据时，事件里显式有 `dedup_skipped=true` / `cold_start=true` / `stage_upgraded` 从最低档起步。

---

## 8. 明确不做的事（避免范围蔓延）

- 不重写 `VaGGate`、`ProxyScreener`、`MultiAgentNetwork` 的既有算法逻辑。
- 原计划不修全量 128 个既有测试失败；收尾批次已将兼容性与实现缺口清零，现为 0 failed。
- 不接真实 LLM API / 真实行情源到生产（只把桩改为最小可读实现，供链路跑通）。
- 不把 `runtime_engine.py` 循环式编排与 `network.py` 流水线式编排同时接入——二选一，留后者。

---

## 9. 建议推进顺序

```
批次一（N + 事件名）  ──┐
                        ├──> 批次三（Orchestrator 总装） ──> 批次四（接组件） ──> 验收
批次二（Narrator）    ──┘                                      │
                                                               └── 批次五（冻结/契约，可并行）
```

每批结束单独跑一次该批的验收断言，不要攒到最后一起调——N 和事件名的问题一旦被后续代码掩盖，排查成本会指数上升。
