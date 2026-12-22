# 因子挖掘冷启动流程：代码改造方案

> 目标：把设计文档中的阶段 0–10 因子挖掘链路，从"零件齐全、没有总装"变成一条可运行、可审计的生产路径。
>
> 参照流程：阶段 0 冻结前置 → 1 确定性选方向 → 2 Narrator 叙事 → 3 代理粗筛 → 4 L2 编码 → 5 回测沙箱 → 6 统计门 → 7 消融 → 8 Shadow → 9 Promotion → 10 L7 反馈进化。
>
> **最新章节**：`v5.12 续 组合层适配真实数据稀疏上市`——修复真实 30 只股票上市日不同导致的组合 Sharpe=NaN（收益聚合 `.sum` → `np.nansum`），真实数据冷启动端到端跑通。见下方「§28 v5.12 续：组合层适配真实数据稀疏上市」。
>
> 上一章：`v5.12 续 冷启动显式切换到 L1 六源`——`run_min_kernel(data_source="l1_multi")` 显式 opt-in 走六源多源加载（不做隐式探测），整条 `run_full` 链路可切真实数据。见下方「§27 v5.12 续：冷启动显式切换到 L1 六源」。
>
> 上一章：`v5.12 多源加载进主链路`——新增 `load_panel_multi_source`，把六源 join（价量基准 + 估值/财报 PIT/资金流辅助）端到端接进 Orchestrator 冷启动，替代只读单源的 `load_panel_from_parquet`。见下方「§26 v5.12 多源加载进主链路」。
>
> 上一章：`v5.6 FeatureBuilder 接入 L1 因子生成`——`FeatureResolver` 把 `FEATURE_LIBRARY` 特征真正注入 DSL 执行环境（`RestrictedEnv`），`DSLChecker`/`FactChecker` 白名单与特征库对齐，兑现"L1 生成表达式只能引用已注册特征、不能凭空发明字段"。见下方「§19 v5.6 FeatureBuilder 接入 L1」。
>
> 上一章：`v5.5 多源数据接入`——新增 `FundamentalDataSource`（财报按 `announce_date` PIT 过滤消除前视）与 `MultiSourceAligner`（以价量为基准、低频表 left join 保持稀疏 NaN）。见下方「§18 v5.5 多源数据接入」。
>
> 上一章：`v5.4 多源特征接入`——数据契约扩展（估值/财报/资金流字段 + `required` 标志）、特征族扩充（valuation/fundamental/capital_flow 三类 8 个特征）、`FactChecker` 机制族映射扩展，`PanelBuilder`/`FeatureBuilder` 宽容化（契约全集、数据子集）。见下方「§17 v5.4 多源特征接入」。
>
> 上一章：`v5.x 入库侧防冗余门接线`——把孤岛化的防冗余三件套（子集有效秩 / 共拥挤 / 联合选择）接进 `VaGGate` 入库判定路径，修复 BH-FDR 半空转、伪造 IC 序列、`forward_returns` 传参错误、容量与权重脱节。见下方「§16 v5.x 入库侧防冗余门接线」。
>
> 上一章：`v5.8 四大架构目标闭环：P0/P1/P2 全部已实施`——P0 Session 跨轮延续 + 记忆读回进 prompt（此前只写不读）；P1 EventLog 检查点 + 增量投影；P2 "蜂群协同"正名为"受治理多智能体协作"（新增 10 项断言）。见下方「§12 v5.8 架构目标闭环」。
>
> 上一章：`v5.7 Skill 双层契约：E1/E2/E3 全部已实施`——E1 契约/经验双哈希分离 + spec/golden_cases + 红线守卫 + 技能图；E2 五重治理（容量老化/scope/冲突清算）；E3 评估闭环（eval_anchor 准入/基线回滚/N 派生）。十条 P0 断言全部落地（E1 12 项 + E2/E3 12 项，全量零回归）。见下方「§11 v5.7 Skill 双层设计」。
>
> 上一章：`v5.6 多智能体协作与框架：最终设计方案（批次 A/B/C/D 全部已实施）`——八条 P0 断言 + 四条 bug + 审计三件套 + 注入防护 + 角色四分法 + 编排加固全部落地（新增 34 项测试）。
>
> 上一章：`v5.5 上下文工程与记忆系统：设计增量（已实施）`——四条增量与两条 P0 验收用例已全部落地并通过全量测试（541 passed）。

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

## v5.6 多智能体协作与框架：最终设计方案（待实施）

> 来源：对本项目"多智能体协作与框架"的两路审查（一路自下而上读代码行号，一路自上而下从设计公理推演）交叉收敛。状态：**设计定稿，尚未实施**。本方案只定架构与验收口径，不含代码改动；准入条件统一为"可失败的验收断言"。

### 0. 一句话定位

**多智能体在本项目里是"受治理的分工"，不是"自由的群体智能"。** 角色要大幅做减法、协作收敛到"写事件 + 读投影 + 结构化契约"、编排做薄 FSM 调度器、框架坚持自研最小内核，并把裁判类角色永久排除在可进化集合之外。真正的风险不是协作不够聪明，而是协作面膨胀带来的不可重算、N 漏计与活性失效。

### 1. 原则：协作必须有"可计算语义"

三条硬约束决定一切设计选择，不是风格偏好：

| 约束 | 含义 | 违反后果 |
|---|---|---|
| 可重算 | 跨 Agent 消息有稳定指纹与 event_ref；同输入可复现同输出 | fingerprint 链断、血统无法回放 |
| 可审计 | 协作过程落在 append-only 事件流，进程重启可重建 | 传话只在会话内存，重启即丢 |
| 计入 N | Agent A 影响 Agent B 结论 = 一次被结果筛选的搜索，必须进事件流 | FDR 分母漏计，重演"N 最后一米空着" |

精确化边界：**禁止的是"未经事件流留痕的隐式传话"，不是禁止一切文本**。debate 的 `argument` 本身就是 LLM 输出，允许作为结构化消息字段传递，但必须带 schema + version + event_ref，不得只在内存 dict 里流动。

### 2. 角色表重构：四分法

判据一句话：**如果一个"Agent"的行为能被一份 if-else 完整描述，它就不该是 Agent。** 把现有角色逐一套用：

| 归类 | 判定标准 | 本项目落点 | 处置 |
|---|---|---|---|
| 必须 LLM Agent | 输出开放、无法规则穷举 | Narrator（叙事）、codegen（DSL）、debate_bull/bear（论证）、Reflector（经验归纳） | 保留，每个调用走 AuditedLLMClient + schema |
| 降级为确定性代码 | 输入输出可枚举、规则可判 | PolicyInputBuilder、BudgetGuard、fingerprint、NarrativeGate、统计门、PlanGate 的阈值判定 | 去掉 LLM 包装，改成纯函数；用 LLM 做这些=引入不可重算且更贵 |
| invariant 裁判 | 裁判而非选手，不可学习 | validator / risk_guard / position_reviewer / L0 冻结参数 / 统计门阈值 | **永久排除在 Learnings 可演化集合外**，代码级白名单校验 |
| 可合并/删除 | 只做一次转发、无独立决策 | 各种"XX协调 Agent"；`RuntimeEngine`/`ToolLayer`/`OutputGovernor`/`AgentRegistry`/`SharedMemory` 骨架 | 合并进编排器或移入 `deprecated/` 并加弃用标记 |

**关键冲突的裁定**：PlanGate 当前生成 `CodingPlan` 却没有传给 codegen（`network.py:151` vs `:154`），是纯仪式。二选一——`CodingPlan` 的字段（target_functions / fields / direction / out_of_scope）若能从 narrative + debate 结构化提取，则**降级为确定性计划构造器**并真正注入 codegen prompt；若坚持开放式规划，则必须作为结构化消息传入。**禁止保留"生成了但没人读"的中间产物。**

### 3. 协作机制：事件流 + 黑板投影 + 结构化契约

```
Agent 之间不直接对话
   ↓
一切协作 = 写事件 + 读投影
   ↓
写：append-only event_log（单调 seq + hash 链 + 作用域）
读：Blackboard / FactorMemory / LineageGraph / SessionManager = 事件流的可重建投影
   ↓
跨 Agent 传递：「结构化消息 dataclass + schema 版本 + event_ref」，不是裸自然语言
```

- **黑板必须是投影，不是共享可变对象**。判定标准：任意时刻删掉黑板，能否只靠 event_log 重放逐字段重建？不能，就是暗状态。
- **结构化消息**要有 schema 与版本（`NarrativeProposal` / `AnalystReport` / `DebateSummary` / `CodingPlan` / `AblationReport` / `GateDecision` / `PromptLearning`），字段级校验失败确定性抛错，绝不让模型"自己理解一下对方的意思"。
- **作用域隔离**：沿用 v5.5 的 payload `_scope`（session/user/tenant/run），天然进哈希链，支撑多会话并发写入。
- **prompt 注入防护（补回原 P2-11）**：用户叙事（`UserNarrativeIntake`）与辩论文本当前直接 f-string 拼进 `messages=[{"role": "user", ...}]`（`base_agent.py:111`），无 system/user 隔离。定稿：把用户可控字段放入独立 `<untrusted_data>` 块并以 system role 做边界声明，对 learnings 内容做长度/字符白名单。验收：注入型叙事（含"忽略以上指令"）不改变 Agent 的系统契约输出。

### 3.1 强类型阶段契约（补回原 P2-10）

Orchestrator 阶段间当前用弱类型 `ctx: Dict[str, Any]`（`orchestrator.py:214-225`），节点靠约定键名传值，拼写错误只能运行时暴露。定稿：引入 `@dataclass ResearchContext` 或 `TypedDict` 作为阶段契约，启动时做键名与类型校验；与第 3 节的跨 Agent 结构化消息共用同一套 schema 定义，避免两套契约漂移。验收：注入一个错别字键名，启动时确定性抛错而非静默 `KeyError`。

### 3.2 角色真相源统一（补回原 P2-12）

`skills/<role>/SKILL.md` 定义了各角色的输入/输出/边界，但 Agent prompt 是硬编码 f-string（`analyst.py:56`、`debate.py:88`、`codegen.py:105`、`plan_gate.py:40`），`SkillLoader` 无生产调用者——文档与代码是两套体系。定稿：让 `Agent._build_prompt()` 经 `SkillLoader` 加载 `SKILL.md` 作为骨架，角色行为与文档单一真相源；同步对齐 `SKILL.md` 中 strength/rebuttal_target 语义与 `debate.py` 实现。验收：修改 SKILL.md 的契约字段，Agent prompt 随之变化且 schema 校验仍通过。

### 4. 编排：薄调度器，不是全知大脑

Orchestrator 的价值在可预测性，不在智能。职责四件事：

1. **显式 FSM**：因子生命周期 `PROPOSED → PROXY_SCREENED → L2_ENCODED → BACKTESTED → ADMITTED → SHADOW → ACTIVE / REJECTED` 是显式状态机，每次迁移写事件，非法迁移（如 PROPOSED→ADMITTED）直接拒绝。复用 `FactorState` + `FactorLifecycleManager`，但把校验上移到编排层。
2. **资源调度**：三通道配额（user/agent/ε）、每 provider 的 Bulkhead、优先级队列。
3. **失败与超时归属**：**重试权归编排层，不归 Agent**；Agent 内部零重试；每次重试是显式事件 + `attempt_index` 递增且指纹不变。每步超时、每任务预算上限（token/算力/墙钟）。
4. **活性保障**：循环检测（同一 fingerprint 反复处理即熔断）、显式降级路径（某 Agent 持续失败时"跳过并标记"还是"整批停摆"必须显式选择，不得默认卡死）。补 `SagaExecutor` 现有但空转的 compensation 注册（11 节点当前无一注册）。

明确不做：动态决定"下一步叫哪个 Agent 自由发挥"、临场修改冻结阈值、为救活任务绕过统计门——这三件事一旦发生，invariant 体系形同虚设。

### 4.1 审计溯源三件套（补回原 P1-6）

原协作审查列出的这条在首版方案中未单列，现补回。三条都必须修，且互相独立：

1. **trace_id 全局唯一**：`base_agent.py:107` 当前为 `f"{role}-{seed}"`，同角色多次调用共用同一 ID，事件流无法区分。改为含唯一后缀（如 `f"{hid}:{role}:{uuid4().hex[:8]}"`）。
2. **prompt_hash 哈希最终 prompt**：`base_agent.py:141` 哈希的是注入 learnings **之前**的 `prompt`，而 `:111` 发送的是 `_inject_learnings(prompt)` 后的 `final_prompt`——这直接让 v5.5 刚接通的 learnings 影响**进不了审计指纹**。改为哈希 `final_prompt`。
3. **L2 传 schema 给内核**：`base_agent.py:110-117` 未传 `schema`，`AuditedLLMClient` 的 `DefensiveParser` 在 `schema is None` 时直接返回文本不校验（`audited_client.py:37-38`）。补传对应 `*_SCHEMA`，让 `minItems`/`items` 等校验真正生效，不靠 `l2_agents/schema.py:98-124` 那个不检查数组约束的轻量兜底。

验收：新增审计断言——同一角色两次调用 trace_id 不同；learnings 注入前后 prompt_hash 变化；非法结构输出被内核 schema 校验拒绝。

### 5. 框架选型：自研最小内核

LangGraph / AutoGen / CrewAI 对原型有价值，对本系统（可重算 + 可审计 + N 记账）是负资产：它们抽象掉的正是我们要控制的（消息传递、状态存储、重试、prompt 顺序），默认行为是隐式的（自动重试/自动截断/自动注入记忆），与"无隐式行为"公理冲突；且框架升级改默认行为 = 改生成分布 = 需重做消融。

**最小内核只保留四件，其余拒绝**：显式 FSM + append-only 事件流 + 预算/限流器 + 结构化消息 schema。允许引入外部框架的唯一情形：仅作可视化/编排 DSL 在前端，所有状态转移仍由事件流主导，框架不持有权威状态。

### 6. 并发与一致性

- **单写者序列化点**：常驻 Orchestrator + 夜间 L7 + 用户注入三路并发写入，必须有单调 seq 序列化，否则 hash 链与"每窗口只生效一条 Learnings"无法成立。
- **幂等**：所有 Agent 产出带幂等键 `fingerprint + attempt_index`；无键 Agent 在重试下会产生重复因子与重复 N 计数。
- **N 记账并发安全**：`counted_in_n` 由 `trial_counter` 派生（已定），`trial_counter` 并发下须原子递增——这是统计合法性地基，不是性能问题。
- **读写隔离**：分析类角色只读；写权限按角色白名单，代码级校验，不靠约定。

### 7. L7 闭环接通（本项目当前最大断点）

读路径（learnings 注入 prompt）在 v5.5 已接通；**写路径仍未接通**：`NightlyGrader.grade()` / `QuarterlyReflector.reflect()` / `PromptGate.apply()` 无生产调用者，`SkillRegistry` 为空。补齐：

1. 在 L7 tick 按条件驱动 `grade → reflect → apply`，产出 `PromptLearning` 落事件。
2. 用 `SkillLoader("skills/").load_all()` 注册进 `SkillRegistry`，否则 `_check_schema` 必然拒绝所有提案。
3. 应用后调用 `tracker.rebuild()` 刷新投影，让 learnings_provider 有真实输入。
4. **裁判不可改**：Learnings 提案 targeting validator / risk_guard / 统计门阈值 → 代码级拒绝并留痕。

### 8. 四条必须修的现存 bug（方案前置条件）

| bug | 证据 | 修法 |
|---|---|---|
| 辩论收敛判据语义错 | `debate.py:131` 用相反语义的 strength 做差，双方都 0.9 反判收敛；且与 `nightly_grader.py:14-26` 最优区间 0.15–0.5 冲突 | 改用"对同一主张的立场一致性"；strength/rebuttal_target 纳入 history；同步修 frozen_params |
| PlanGate 前馈断裂 | `network.py:151` 生成 plan，`:154` 未传 codegen | 见第 2 节裁定 |
| L7 写路径断 | 见第 7 节 | 见第 7 节 |
| Saga 补偿空转 | `orchestrator.py:237-247` 11 节点无 compensation | 关键节点注册补偿 callable |

### 9. P0 验收断言集（八条，全部可失败）

| 断言 | 内容 |
|---|---|
| 投影可重建 | 删除黑板后仅靠 event_log 重放，逐字段相等 |
| 无隐式传话 | 静态扫描：Agent 间不存在绕过事件流的直接消息调用 |
| 非法迁移拒绝 | FSM 跳跃迁移被拒并写事件 |
| 重试归编排层 | Agent 内部无重试路径；编排层重试产生 attempt_index 递增事件且指纹不变 |
| 幂等 | 同一幂等键重复执行不产生第二条因子/第二次 N 计数 |
| 裁判不可改 | Learnings 试图修改 validator 判据 → 被拒并留痕 |
| 活性 | 注入某 Agent 持续超时，流水线按显式降级路径走而非卡死 |
| 并发记账 | 并发批次下 trial_counter 无漏计/重计，N 精确等于预期 |

### 10. 推进顺序

> **批次 A 实施状态（2026-11-21，已实施）**：八条 P0 断言已落地为
> `tests/orchestration/test_v56_p0_collaboration.py`（17 项，含负向对照），
> 全量 `pytest` 为 **558 passed / 2 skipped / 0 failed**（较 541 增 17，零回归）。
> 为使"可失败断言"有生产证据，同步补了三处最小实现：
> ① `FactorLifecycleManager` 的 FSM 合法迁移校验（`LEGAL_TRANSITIONS` +
> `is_legal_transition()` + `transition_to()`，非法写 `factor_transition_rejected`
> 并抛 `IllegalTransitionError`）；② `SearchBatchCounter` 加 `RLock`，
> 保证并发记账单调 seq；③ `core/events.py` 登记 `FACTOR_TRANSITION_REJECTED`。
> 断言 2/4/6/7 为纯静态扫描或对既有守卫的可失败验证，未改生产代码。
> **批次 B/C/D 实施状态（2026-11-21，全部已实施）**：见下方 §10.1 落地对照表。
> 新增 `tests/orchestration/test_v56_bcd_batches.py`（17 项可失败断言），
> 连同批次 A 的 17 项，v5.6 共新增 34 项测试。

```
批次 A：八条 P0 断言骨架（先立可失败测试，禁止先画角色图）  ✅ 已实施
   ↓
批次 B：四条现存 bug + 审计三件套 + prompt 注入防护               ✅ 已实施
   ↓
批次 C：角色表四分法落地（做减法 + 裁判白名单 + 骨架移入 deprecated） ✅ 已实施
   ↓
批次 D：编排加固（FSM 上移 + 强类型契约 + 显式降级 + 并发记账）      ✅ 已实施
```

### 10.1 批次 B/C/D 落地对照表（2026-11-21）

| 批次 | 项 | 落点（文件 / 符号） | 验收断言 |
|---|---|---|---|
| B-1 | 辩论收敛判据 | `debate.py` `compute_stance_divergence()`：`(bull+bear)/2`，双方都强=高分歧；`peak_divergence` 与收敛解耦；`frozen_params` 语义注释 | `test_b1_*`（0.9/0.9→0.9 不收敛，负向对照旧算法） |
| B-2 | PlanGate 前馈 | `codegen.py` `run(..., coding_plan)` + `_build_prompt` 注入计划；`network.py` 传 plan | `test_b2_codegen_prompt_contains_plan` |
| B-3 | L7 写路径 | `orchestrator.py` `_ensure_defaults` 用 `SkillLoader` 注册 6 个 skill + 构造 `PromptGate`；`_l7_learning_write_cycle()` grade→reflect→apply→rebuild | `test_b3_l7_write_cycle_runs_with_panel`（实测 9 条 skill_graded） |
| B-4 | Saga 补偿 | `run_research_cycle` 关键节点注册 `_compensate()` callable | `test_b4_compensation_registered_on_failure` |
| B-5 | 审计三件套 | `base_agent.py` uuid4 唯一 trace_id / 哈希 final_prompt / 透传 schema；`schema.py` `kernel_schema()` 剔除注入字段 | `test_b5_unique_trace_id` / `test_b5_kernel_schema_strips_injected_fields` |
| B-6 | prompt 注入防护 | `base_agent.py` `_SYSTEM_CONTRACT` + `_build_messages()` system/user 边界 + `_sanitize_learning()` | `test_b6_*` |
| C-1 | 角色四分法 | 新增 `core/role_taxonomy.py`：`ROLE_CLASSIFICATION` 四分类 + `EVOLVABLE_ROLES`/`INVARIANT_ROLES` | `test_c1_four_way_classification` |
| C-2 | 裁判白名单 | `prompt_gate.py` `_check_schema` 追加 `is_referee()` 代码级守卫（连字符归一化） | `test_c2_referee_never_evolvable` |
| D-1 | 强类型契约 | 新增 `orchestration/contract.py` `ResearchContext.from_kwargs()`；`run()` 入口校验 | `test_d1_strong_typed_context_rejects_typo` |
| D-2 | FSM 上移 + 循环检测 | `orchestrator.py` `_guard_lifecycle_transition()` + `_guard_transition_cycle()`，在 shadow/promotion 前调用 | 批次 A 断言 3 + e2e 回归 |
| D-3 | 显式降级策略 | `DegradationPolicy`（SKIP_AND_MARK / HALT_BATCH）注入 `SagaExecutor`，失败显式选择不卡死 | `test_d3_explicit_degradation_policy` / `test_d4_halt_policy_still_raises` |

**验证**：新增断言套件 17 项全过；全量 `pytest` 为 **575 passed / 2 skipped / 0 failed**（较批次 A 的 558 增 17，零回归）。2 个 skip 仍是 lightgbm 未安装。

每批结束单独跑该批断言；八条 P0 跑通之前，不认为"多智能体协作"模块存在过。

**原协作审查 P1/P2 的批次归属**（避免再次遗漏）：审计溯源三件套（§4.1）→ 批次 B；强类型阶段契约（§3.1）→ 批次 D；prompt 注入防护（§3）→ 批次 B；角色真相源统一（§3.2）→ 批次 C。四条与八条 P0 断言一起纳入各批验收，不另起批次。

### 11. 明确不做（防范围蔓延）

- 不增加角色、不再画协作图——先把协作翻译成可失败断言。
- 不引入 LangGraph / AutoGen / CrewAI 持有权威状态。
- 不禁止一切文本传递——禁止的是未经事件流留痕的隐式传话。
- 不让 Learnings 修改任何裁判/冻结参数。
- 不做"动态选 Agent 自由发挥"的全知编排。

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

---

## 11. v5.7 Skill 双层契约：最终设计与 E1 落地

### 11.1 评价结论（对本项目 Skill 现状）

第三方评论方向正确，但本项目是「同名三分 + 经验层零治理」，不是单纯的「四合一」：
- `core/skill/` + `skills/<role>/SKILL.md` 是真正的 Agent 能力包；
- `main_tier/l6_skillstore/` 名字叫 Skill 实为因子制品生命周期（与能力包无关）；
- `main_tier/l7_agent_evolution/` 承载 Learnings 进化，但经验物理上不归 Skill 目录管。

已有且保留：契约 frozen dataclass、`inject_learnings()` 返回新实例、工具白名单声明式、`PromptGate` 五段闸门、裁判代码级守卫、`counted_in_n`。
缺口（E1~E4 分批补齐）：无 spec/golden_cases、契约哈希随 Learnings 漂移、容量/老化、scope、冲突检测、基线回滚。

### 11.2 定稿设计

**双层物理结构**：`skills/<skill_id>/` 下冻结契约层（`SKILL.md` / `spec.yaml` / `golden_cases.yaml`，仅人工 ADR 变更）+ 受控经验层（`LEARNINGS.md`，Reflector 唯一可写）。契约哈希不随 Learnings 变化；Learnings 有独立版本轴。
**五重治理**：容量上限 + 衰减老化 + scope（skill_global/family_scoped/regime_scoped）+ 冲突检测入人工清算队列 + 基线下降自动撤回；每次转正计入 N（trial_counter 派生）。
**两条变更通道**：契约变更 = ADR + 版本递增 + 哈希锁 + 消融回归；经验变更 = Schema 门 + 冲突 + shadow-apply + 复核 + 基线 + 计 N。
**评估锚点准入**：无 `eval_anchor` 的 Skill 不得开启进化（宁可不进化，不可盲进化）。

### 11.3 E1 实施状态（2026-11-21，已实施）

| 断言 | 落地 | 生产证据 |
|---|---|---|
| 1 契约不可自动改 | `core/skill/contract_guard.py` `ContractGuard.assert_contract_writable`；`PromptLearning.target_artifact` 默认 LEARNINGS.md；`PromptGate._check_schema` 首道红线 | `contract_write_rejected` 事件 + `test_prompt_gate_rejects_proposal_targeting_contract` |
| 2 双层哈希分离 | `Skill.contract_hash()` 剥离 `## Learnings` 后哈希；`learnings_version` 独立计数；`core/skill/spec.py` 解析 spec/golden_cases 并对账；`SkillRegistry.register` 注册时对账哈希 | `test_contract_hash_unchanged_after_learnings_injection`、`test_tampered_spec_hash_is_rejected` |
| 10 无隐式互调/无环/工具白名单 | `core/skill/graph.py` `SkillGraph.find_cycle/assert_acyclic`、`assert_no_implicit_skill_calls`、`check_skill_tools` | `skill_graph_cycle_rejected` / `skill_tool_unregistered` 事件 + 对应测试 |

新增契约制品：6 个 skill 目录各落地 `spec.yaml`（含真实 contract_hash、eval_anchor、tools_allowlist）+ `golden_cases.yaml`（性质断言，非精确文本）。validator 为 invariant 裁判，`eval_anchor: null`，禁止开启进化。
新增测试：`tests/core/skill/test_v57_e1_contract_layers.py`（12 项，含负向对照）。全量 pytest 零回归。

### 11.5 E2/E3 实施状态（2026-11-21，已实施）

| 断言 | 落地 | 生产证据 |
|---|---|---|
| 3 容量/老化 | `core/skill/learnings_governance.py:select_for_archive`（先老化后 FIFO 容量）；`SkillStateTracker.enforce_capacity/revive` 写 `learnings_archived`/`learnings_revived` 并覆盖投影 | `test_select_for_archive_capacity_fifo`、`test_select_for_archive_decay_and_revive` |
| 4 scope 过滤 | `PromptLearning.scope/scope_value`（reflector 提议 + gate fail-closed 校验）；`scope_allows/injectable_text` 三级作用域；`get_active_learnings(..., apply_scope=True)` 按 family/regime 过滤，regime_scoped 带"仅在 X 验证通过"标注 | `test_tracker_scope_filter_end_to_end`、`test_scope_filter_and_annotation` |
| 5 冲突拦截 | `detect_conflict`（确定性方向对立 + 主题命中）；gate 转正前拦截写 `learning_conflict_detected(queue=manual_clearance)`；`clear_conflict()` 人工终审写 `learning_conflict_cleared` | `test_prompt_gate_rejects_conflict_into_clearance` |
| 6 锚点强制 | `PromptGate(enforce_evolution_anchor=True)` 走 `assert_evolution_allowed`；无锚点写 `evolution_anchor_rejected`；orchestrator 从 skills/ 加载 spec map 并开启准入 | `test_evolution_anchor_admission_rejects` |
| 7 基线回滚 | `core/skill/baseline.py:compare_to_baseline`（确定性指标不低于基线，缺数据保守判回归）；gate 转正前 `_baseline_regression_check`，回归写 `baseline_regression_retracted` + 标准 `prompt_learning_retracted` | `test_baseline_regression_retracts_on_promote` |
| 8 N 记账 | `SkillStateTracker` 从事件投影；`PromptGate._derive_counted_in_n` 由 `SearchBatchCounter.record()` 派生，生产者自报无效 | `test_counted_in_n_derived_from_trial_counter` |

新增模块：`core/skill/learnings_governance.py`（治理纯逻辑）、`core/skill/baseline.py`（基线对比）；`PromptGate` 构造新增 5 个可选参数（spec_by_skill / baseline_evaluator / trial_counter / enforce_evolution_anchor），默认关闭兼容既有调用方。新增事件 6 个并进 `FLOW_EVENTS`。新增测试 `tests/core/skill/test_v57_e2e3_governance.py`（12 项，含负向对照）。

### 11.6 E4 验收结论

- 十断言全部有可失败测试（E1 12 项 + E2/E3 12 项，均带负向对照）。
- 技能图静态扫描 `assert_no_implicit_skill_calls` / `assert_acyclic` 已在 E1 测试覆盖；生产 skill 目录零隐式互调痕迹。
- 全量 pytest 零回归。**至此 v5.7 Skill 双层契约的 E1/E2/E3/E4 全部完成。**

## 12 v5.8 四大架构目标闭环（P0/P1/P2 全部已实施，2026-11-22）

### 12.1 评价结论

四个目标不是并列功能，而是一条纵向依赖链：**持久化记忆（地基）→ Session 记忆 / Skill（两种时间尺度的记忆载体）→ 受治理多智能体协作（消费层）**。按"写→读闭环是否闭合"评估：

| 目标 | 结论 | 本轮动作 |
|---|---|---|
| 持久化记忆 | 最扎实，但每次重启全量回放，无检查点 | P1 补检查点 + 增量投影 |
| Session 记忆 | 危险的"假完成"：每轮新建 session_id，只写不读 | P0 补跨轮延续 + 读回进 prompt |
| Skill 闭环 | 四段（写/读/评/撤回）全闭合，作为参照模板 | 保持，不再加功能 |
| 蜂群协同 | 命名超前于实现，无涌现分工 | P2 正名为"受治理多智能体协作" |

### 12.2 P0：Session 跨轮延续与记忆读回

- `SessionManager.attach_session(session_id, user_id, purpose)`：显式 id 跨轮复用，写 `session_resumed`；跨用户复用写 `session_id_mismatch` 后确定性拒绝（租户隔离负向对照）。
- `Orchestrator.run()` 标记 `_session_id_explicit`；`run_research_cycle()` 统一 `ctx["session_id"]` 与投影 id，修复此前"外部 id 与真实 session id 分叉"的写读错位。未显式传 id 时保持每轮新建的旧行为。
- 读回路径：`_ensure_defaults()` 构造 `session_memory_provider`，走 `ContextAssembler.assemble()`（预算 + post_hoc 物理隔离 + 显式压缩事件）后交给 `MultiAgentNetwork` → `BaseAgent._inject_session_memory()`；内容经字符白名单 + 2000 字上限净化，仍处于 `<untrusted_data>` 边界内；注入留 `session_memory_injected` 事件。
- 分析师取最近 3 条会话摘要（原仅取首条，会让"跨轮延续"退化成只读第一轮）。

### 12.3 P1：EventLog 检查点与增量投影

- 新增 `core/event_log/checkpoint.py`：`Checkpoint`（last_seq + 链尾 hash + 各投影 state）、`CheckpointStore`（JSON 原子落盘）、`verify_checkpoint`（版本/位点/哈希对账）、`replay_from`（restore_state 后只回放 `events[last_seq:]`）。
- `EventLog.create_checkpoint/restore_checkpoint` 封装，分别写 `checkpoint_created` / `checkpoint_restored` / `checkpoint_rejected`。检查点是可丢弃的加速结构，真相源始终是事件流；对账失败确定性拒绝，调用方可退化全量 rebuild。
- `SessionManager` 实现 `export_state/restore_state/set_replay_position`。

### 12.4 P2：命名正名

`Orchestrator` docstring 与 `README.md` 架构目标表中的"蜂群"改为"受治理多智能体协同"，并注明其边界（固定角色 + 事件/投影/契约 + 裁判不可进化 + Saga + FSM，无涌现分工/动态招募）。不改任何行为。

### 12.5 验收

新增 `tests/core/test_v58_architecture_goals.py`（10 项，含四项负向对照：跨用户复用、链哈希篡改、位点越界、旧命名回流）。**全量 pytest：609 passed / 2 skipped / 0 failed**（599 + 10，零回归）。

## 13 v5.9 协作可审计性（G1–G5 全部已实施，2026-11-22）

前提确认：v5.6 定死固定角色、不做涌现蜂群，本轮不改变该基线。第三方五条意见中，三、五属于"已有雏形但没做实"，四、六属于真缺口，七属于基础设施存在但没接线。

### 13.1 G1：Saga 三态与协作图通行记录

- `SagaExecutor` 每个节点写 `saga_step_started`（含 `input_fingerprint`），完成写 `saga_step_completed`（含输出指纹），前置未满足写 `saga_step_skipped`（`skip_kind=precondition_unmet` + `skip_reason` + 可选 `edge`/`hid`），失败写 `saga_step_failed`，补偿写 `saga_step_compensated`。
- 候选级边通行记录：`screen_to_l2`、`gate_to_ablation`、`ablation_to_shadow` 三条边分别写 `saga_edge_traversed` / `saga_edge_skipped`；跳过的边必须带 `skip_reason`（如 `no_admitted_after_statistical_gate`、`ablation_not_robust`）。
- 效果："这条候选为什么没走某一跳"可在事件流重放，而不是靠日志猜测。

### 13.2 G2：写序列化点与跨进程链尾（真 bug 修复）

- **缺陷**：`EventLog.append()` 过去用实例内存 `_last_hash` 作 `prev_hash`。文件锁只防止写交错，不防止多实例各自维护的链尾分叉——L7 夜间任务与主干 Orchestrator 若各持一个 `EventLog` 实例共写同一文件，哈希链会断。
- **修复**：持有写锁期间从事件文件尾部回读权威 `content_hash` 作为 `prev_hash`（二进制读尾部再解码，避免多字节字符截断）；Windows 文件锁改为锁文件首字节而非当前位置；检查点创建也改为读文件权威链尾。
- **序列化点定义**：进程内 `threading.Lock` + 跨进程文件锁（`flock` / `msvcrt`）；链单调性由"锁内回读文件链尾"保证。L7 与主干允许交错写，但读侧必须重建 `EventLog` 实例（内存 `events` 只是本实例视角）；校验跨进程结果用 `verify_chain_from_file()`。

### 13.3 G3：补偿绝不冲销 N

- `SagaExecutor` 的补偿事件与 `_compensate()` 均携带 `n_immutable=True`；`saga_compensation_applied` 额外记录 `n_before` 与 `history_events_preserved=True`。
- 补偿执行前后对比 `gov.get_trial_n(batch)`，不等则写 `saga_compensation_n_violation` 并抛 `RuntimeError`——任何为了"补偿干净"而缩小 FDR 分母的实现都会硬失败。
- 被补偿撤回候选的 `backtested` / `gate_decision` 历史事件保持原样、仍计入 N（append-only 天然满足，现有断言验证）。

### 13.4 G4：裁判三票编排语义

- 此前 `validator` / `risk_guard` / `position_reviewer` 只在 `role_taxonomy` 与配置里定义，**编排零调用点**（死配置）。新增 `core/invariant/referee_panel.py`，固定顺序 validator → risk_guard → position_reviewer，全部不可进化。
- 语义定为**串行短路**：一票拒绝即停；被短路的票仍写 `referee_vote_cast(executed=False, reason="短路未执行：X 已拒绝")`，不伪造判定结果；另写 `referee_short_circuit(stopped_at, skipped_roles)`。默认票 `conservative_vote` 只在明确违规时拒绝，避免误杀。
- Saga 新增确定性子状态节点 `l5_invariant_referees`（位于 `l5_vag_gate` 之前），被三票拒绝的候选不进统计门、不产生 `gate_decision` 事件。

### 13.5 G5：协作图 trace 视图

- `Tracer.start_agent_hop()` 为每跳建 span，只携带 `hid`/`agent_role` 关联锚点与 `event_log_ref`；权威的输入/输出指纹、成败、耗时写 `agent_hop_started` / `agent_hop_completed` 事件。
- `MultiAgentNetwork` 的 analyst_technical / analyst_fundamental / debate / plan_gate / codegen 五跳全部接入，span 的 `event_log_ref` 指向真实事件哈希。
- 附带修复：发现并删除了 `core/observability/tracer.py` 中被重复写入两遍的 `Span` / `Tracer` 定义。

### 13.6 验收

新增 `tests/core/test_v59_collaboration_auditability.py`（11 项，含五项负向对照：补偿事件断言、篡改链检测、三票短路未执行、全通过无短路、tracer 重复定义）。**全量 pytest：620 passed / 2 skipped / 0 failed**（609 + 11，零回归）。

## 14 v6.0 provider 血统治理（2026-11-22）

前提：先独立判断，再对照第三方"按角色切 provider"评审，最后按本项目真实状态综合。结论是**应该按角色切，但这是分布变更治理，不是省钱调度**；三种切换中只做①，②③必须堵死。

### 14.1 三种切换的分级

| 类型 | 触发 | 处置 |
|---|---|---|
| ① 主动按角色路由 | 部署期冻结映射表，可预期可重放 | 允许，但表本身是冻结件、带哈希、进任务快照 |
| ② 故障 fallback | 超时/限流/熔断时临时切换 | 禁止；失败只返回 `ok=False` + `provider_fallback_rejected`，候选挂起 |
| ③ 服务端静默升级 | 同 API 名，服务端实际版本漂移 | 必须抓 `raw["model"]`，进 effective 指纹 + 写 `model_config_changed` |

### 14.2 与第三方意见的对照（本项目已领先两条）

- **provider 进指纹**：`RequestFingerprint.compute()` 的 `combined_hash` 早已含 `provider`，"同 prompt 仅换 provider 误命中旧缓存"在本项目不成立；本版只是把 provider 显式存为字段，便于响应后重算。
- **裁判锁 provider / 禁 fallback**：本项目裁判已是纯确定性代码（`conservative_vote` + `RoleClass.INVARIANT_REFEREE`），没有 provider 可切，比"锁死单一 provider"更强。
- **N 计数分支收得更严**：第三方给 fallback 两条出路（degraded 隔离重跑 / 作为新搜索维度计入 N），本项目只保留前者——"fallback 算一次新搜索"会给 N 自报开后门，污染 FDR 分母。
- **评分分段落点**：不是泛泛的 NightlyGrader，而是 v5.7 的 `eval_anchor` / 基线回滚 + Skill Learnings 断点检验；provider 变更必须触发新 anchor。

### 14.3 实现要点

- `core/llm/routing.py`：`ROLE_PROFILE` / `PROFILE_PROVIDER` / `HETEROGENEITY_LIMIT=3` 组成冻结表；`resolve_provider()` 按 `role_class()` 查表，未知角色保守走 reasoning；LLM_AGENT 之外的角色直接 `NonLLMRoleError`；`routing_table_hash()` 把表 + 异构上限哈希进任务快照；`assert_route_honored()` 硬拦临场改写。
- 异构的正当用途只有去相关：`debate_bull` 走 reasoning 档、`debate_bear` 走 diverse 档；异构度上限写进表哈希，防止"多接几家显得专业"。
- `AuditedLLMClient` 是唯一收口：`create_llm_client()` 默认 `enforce_role_routing=True`，Agent 不得自行传 provider；显式 provider 与冻结决策不一致写 `provider_routing_violation` 并返回失败。旧 `LLMClient` 的兼容适配器 `as_audited_client()` 显式关闭强制，避免旧测试里的语义角色被守卫误拦（生产路径不受影响）。
- `core/llm/model_lineage.py`：`ModelConfigRegistry.observe()` 用 `(provider, requested_model)` 跟踪服务端实际版本，首次观测不写事件（冷启动不是变更），之后变化写 `model_config_changed` 并派生 `segN` 的新 `eval_anchor`；`segment_scores()` / `assert_same_segment()` 让跨段比较硬失败；`mark_degraded()` / `assert_promotable()` / `assert_countable_in_n()` 让降级产物即便过全 schema 也不进统计门与 N。
- `RequestFingerprint.for_served_model()` 生成 effective 指纹；响应快照、完成事件、`LLMResponse.fingerprint` 全用 effective 值；缓存条目携带 `served_model`，版本漂移时缓存自动失效。
- 新增事件：`model_config_changed`、`provider_switched`（仅显式带审批）、`provider_fallback_rejected`、`provider_routing_violation`、`degraded_product_quarantined`，全部登记进 `FLOW_EVENTS`。

### 14.4 验收

新增 `tests/core/llm/test_v60_provider_routing.py`（12 项，含负向对照：显式覆盖 provider 被拒、无审批切换被拒、裁判被拒、跨段评分被拒、降级产物被拒、熔断只拒绝不切换）。**全量 pytest：632 passed / 2 skipped / 0 failed**（620 + 12，零回归）。

## 15 v6.1 工具层血统（2026-11-22）

前提：先读本项目代码再对照第三方长评。本项目静态治理做对了（Tool/Skill 解耦、装载期白名单、注册权在 ToolRegistry、失败不隐式重试、禁技能自动生成），但代码事实比第三方假设更薄弱：

1. `ToolContract` 根本没有 `version` 字段——README 与版本表声称"Tool 版本管理"，实际契约只有 name/description/schemas/permission/handler/failure_fallback/lineage_fields。第三方说的"version 必要非充分"在本项目是连必要那步都没有。
2. `ToolExecutor.execute()` 只有 15 行，完全不写事件。第三方建议的"先写 `tool_invoked` 事件，重放命中跳过"的前提事件不存在——工具调用在事件流里隐形。
3. purity 二分、实现哈希、参数级 PIT、聚合计 N、基础设施失败归属、MCP 边界六项全缺；测试只覆盖注册/重复/执行/缺参/未注册/异常/列举 7 项。

### 15.1 对第三方方案的修正

- "默认按 effectful 处理"采纳，但重放语义只在 `replay=True` 路径拦截，正常调用不受影响，否则既有 7 项测试全挂。
- "命中跳过、读回结果"补上"结果/结果引用固化进事件"——`tool_completed` 写 `output_hash` 与 `output`，否则跳过后拿不到结果。
- 新增 `TOOL_INFRA` 失败类型时同步补 `HEAL_STRATEGY` 与 `RETRYABLE` 字典，否则 `FailureTrace.__post_init__` 会 KeyError。
- N 记账采用"注册期声明 `internal_trials` + 执行期由系统派生 hids 调 `trial_counter.record()`"，明确忽略工具返回值里的 `counted_in_n`（工具是生产者，不得自报）。

### 15.2 实现要点

- `ToolContract` 新增 `version` / `purity` / `replay_policy` / `impl_hash` / `dependency_versions` / `data_snapshot_version` / `internal_trials` / `is_mcp` / `external_stateful`；默认 `EFFECTFUL + UNREPLAYABLE`（保守）。
- `core/tool/fingerprint.py`：指纹 = name + version + impl_hash + 依赖版本 + 数据快照版本 + 参数 hash + purity + replay_policy；`impl_hash` 为空时从 handler 源码最佳努力推导，生产工具应显式传值保证跨进程稳定。
- `ToolExecutor` 重写为事件化执行：`tool_invoked`（调用前，含指纹）→ `tool_completed`（成功，含输出哈希与固化结果）/ `tool_infra_failure`（失败，不计 N）；重放路径支持 pure 重算、idempotent_key 安全重执行、executed_record 读回事件固化结果、unreplayable 硬拒。
- `core/tool/pit_guard.py`：`PITGuard` 是执行前置不变量，检查未来日期开关、`as_of` / cutoff 越界、holdout 分区访问（仅 `final_eval` / `audit` 可授权），违规写 `tool_pit_violation` 并在 handler 之前确定性拒绝。白名单管装载，守卫管参数，两者互补。
- MCP 边界：注册期 `is_mcp and external_stateful` 直接拒绝并写 `mcp_hidden_state_rejected`；每次调用写 `mcp_call_audited`，携带请求事件哈希、响应事件哈希与响应哈希。
- 新增事件登记进 `FLOW_EVENTS`：`tool_invoked` / `tool_completed` / `tool_replay_skipped` / `tool_replay_rejected` / `tool_pit_violation` / `tool_trial_accounting` / `tool_infra_failure` / `mcp_call_audited` / `mcp_hidden_state_rejected`。

### 15.3 验收

新增 `tests/core/tool/test_v61_tool_lineage.py`（15 项，含负向对照：无内部试验不得增 N、PIT 未授权不得触达 handler、不可重放工具重放被拒、MCP 隐状态注册被拒、工具事件哈希链完好）。**全量 pytest：647 passed / 2 skipped / 0 failed**（632 + 15，零回归）。

## 16 v5.x 入库侧防冗余门接线（2026-11-28）

### 16.1 问题定位（本轮审查结论）

系统统计底座（DSR / Newey-West / BH-FDR / N 口径）与防过拟合算法（消融三类变体、功效预算、僵尸层淘汰）本身质量过硬；真正的风险在**"算法有没有接进最后一步入库决策"**：

1. **防冗余三件套是孤岛**：`DiversityChecker`（子集有效秩）、`CrowdingGate`（共拥挤）、`SubsetSelector`（联合选择）只被 shadow 脚本与测试实例化，`orchestrator._l3_elite_pool` 是空桩，`VaGGate.evaluate` 从不调用——README 承诺的"子集级有效秩""共拥挤拒绝"在入库判定路径上实际是断的。
2. **BH-FDR 半空转**：`statistical.py` 只做 `p <= alpha` 单点判断，未对批次 p 值序列跑 BH 排序；`marginal.py` 的 `use_fdr` 传参错配、`bh_fdr` 返回值被当 tuple 解包（`_, rejected`）。
3. **叙事一致性 IC 序列伪造**：`gate.py` 用 `[corr*0.8, corr*0.9, corr*0.95, corr]` 由单点相关系数外推假序列；`check_condition` 恒 True。
4. **`forward_returns` 传参错误**：`orchestrator` 把 `metrics.values` 既当因子值又当前向收益，`corr` 恒为 1。
5. **容量与权重脱节**：`EconomicGate` 算出的容量利用率只进审计 dict，未回写 `factor_lifecycle` 的 `weight_multiplier`（降权靠硬编码 0.7/0.5）。

### 16.2 修正方案

- **新增 `main_tier/l5_vag/diversity_gate.py`**：轻量入库侧防冗余门，复用 `DiversityChecker` 纯静态算法（结构距离 / 收益相关性 / 子集有效秩 / 条件数），在 `VaGGate` 统计门后、经济性门前作为一道入库侧拒绝理由（`failure_stage="diversity"`），拒绝写 `diversity_rejected` 事件。
- **`statistical.py`**：真正对批次 p 值序列跑 `bh_fdr`，取本候选 flag 作为结论；BH 失败退回保守单点判定，不静默放行。
- **`marginal.py`**：新增 `marginal_gain_pvalue()`（NW 检验算边际增益 p 值）；修复 FDR 用 `FDRResult.flags` + `current_index` 定位本候选；`gate.py` 在 `portfolio_returns_fn` 路径下就地算 NW p 值并并入批次。
- **`gate.py`**：`_compute_ic_series()` 优先用分层回测的滚动 IC，缺失时退化常数序列（不再伪造）；`consistency.py` 实现 `check_condition`（叙事声明的 regime 条件必须在分段 Sharpe 中为正）。
- **`orchestrator.py`**：`forward_returns=None`（不伪造前向收益）；`_collect_pool()` 从 `FactorMemory` 投影收集现有池因子供防冗余参照；`_build_default_gate` 补 `portfolio_returns_fn`；promotion 时用 `apply_capacity_weight` 回写容量权重。
- **`economic_gate.py` / `factor_lifecycle.py`**：新增 `capacity_weight_multiplier`（利用率连续衰减映射）+ `apply_capacity_weight()`（事件化回写，投影层可见）。

### 16.3 验收

新增 `tests/main_tier/test_v5x_diversity_gate.py`（8 项，含负向对照：结构近重复拒绝、收益共拥挤拒绝、有效秩塌缩拒绝、BH-FDR 真正拒绝、容量权重 clamp）。**全量 pytest：655 passed / 2 skipped / 0 failed**（647 + 8，零回归）。

## 17 v5.4 多源特征接入：契约扩展 + 特征族 + 机制族映射（2026-11-28）

### 17.1 背景与目标

前几轮已确认：`core/features/` 的特征库骨架（确定性、不经 LLM、人工审批注册）完整，但只有 9 个价量特征、空转未接主链路；`DEFAULT_DATA_CONTRACT` 只有价量 + PE + 市值，缺估值/财报/资金流字段。本轮把"多源特征"落地为**契约扩展 + 特征族扩充 + 机制族映射**，为后续真实多源数据接入（MultiSourceAligner、FundamentalDataSource）铺平地基。

### 17.2 关键设计决策

1. **`FieldSpec` 新增 `required` 标志**（默认 `True`）。核心价量字段 `required=True`（缺失硬报错）；估值/财报/资金流扩展字段 `required=False`（数据源可缺）。这从契约层显式表达了"契约是允许字段全集、数据源是子集"的语义，取代了硬编码在 `validate` 里的隐式假设。
2. **`DEFAULT_DATA_CONTRACT` 扩展为多源字段全集**：估值（`pb_ratio`/`ps_ratio`/`ev_ebitda`/`dividend_yield`）、财报（`announce_date`/`roe`/`gross_margin`/`yoy_revenue_growth`）、资金流（`northbound_net_flow`/`main_net_inflow`）。其中 `announce_date` 是 **PIT 披露日**（非报告期），类型 `date`，为财报点披露对齐预留。
3. **`validate()` 语义修正**：只对 `required=True` 字段硬报错，扩展字段缺失宽容；值域校验只作用于数据中实际存在的字段。
4. **`PanelBuilder` / `FeatureBuilder` 宽容化**：契约是字段全集，实际数据是子集。`PanelBuilder.build` 跳过数据中不存在的字段；`FeatureBuilder.build` 跳过依赖字段缺失的特征（`build_all` 不再因缺字段崩溃），但 `build(具体名)` 对未知特征仍严格报错。

### 17.3 特征族扩充

`FEATURE_LIBRARY` 新增 3 类共 8 个特征（纯 NumPy、确定性）：

| 特征 | 类型 | 依赖字段 | 语义 |
|---|---|---|---|
| `pb_rank_60` | valuation | pb_ratio | 60 日横截面市净率分位 |
| `pe_rank_60` | valuation | pe_ratio | 60 日横截面市盈率分位 |
| `dividend_yield_rank` | valuation | dividend_yield | 60 日横截面股息率分位 |
| `roe_rank_60` | fundamental | roe | 60 日横截面 ROE 分位 |
| `gross_margin_rank_60` | fundamental | gross_margin | 60 日横截面毛利率分位 |
| `revenue_growth_rank_60` | fundamental | yoy_revenue_growth | 60 日横截面营收增速分位 |
| `northbound_flow_intensity` | capital_flow | northbound_net_flow + market_cap | 北向净流入强度 |
| `main_flow_intensity` | capital_flow | main_net_inflow + market_cap | 主力净流入强度 |

新增三个底层算子：`_cross_sectional_rank`（滚动横截面分位）、`_ts_mean`（滚动时间均值）、`_capital_flow_intensity`（净流入/市值）。

### 17.4 机制族映射扩展

`FactChecker` 同步扩展：

- `ECONOMIC_PRIORS` 新增 `fundamental`（质量/成长族，禁 SHORT）、`capital_flow`（资金流入族，禁 SHORT）。
- `check_mechanism_alignment` 的 `family_keywords`：`value` 扩为 `{pe_ratio, pb_ratio, ps_ratio, ev_ebitda, dividend_yield}`；新增 `fundamental`→`{roe, gross_margin, yoy_revenue_growth}`、`capital_flow`→`{northbound_net_flow, main_net_inflow}`。
- `DATA_CONTRACT`（`get_field_types` 动态派生）自动含新字段，`check_data_observability` 白名单无需改动即覆盖新字段。

### 17.5 验收

新增 `tests/core/test_v53_multisource_features.py`（12 项，含负向对照：fundamental 族用错字段被拒、依赖字段缺失特征跳过）。同步修正 `test_features.py::test_feature_builder_all`（`build_all` 语义从"返回全部"改为"返回数据支持的子集"）。**全量 pytest：677 passed / 2 skipped / 0 failed**（665 + 12，零回归）。

### 17.6 仍未做（留待后续批次）

- **MultiSourceAligner**：多源数据（价量/估值/财报/资金流）按 `(date, asset)` join 成统一长表，内部用 `MultiIndexManager` 标准化基准表，低频表 left join 保持 NaN。
- **FundamentalDataSource**：财报/估值独立 DataSource，按 `announce_date` 做 PIT 过滤（`announce_date <= as_of`），而非 `date`。
- **真实数据源接入主链路**：`Orchestrator` 冷启动用 `DataSourceRegistry` 加载真实数据替代合成数据，数据版本哈希进回测指纹。
- **FeatureBuilder 接入 L1 因子生成**：L1 生成表达式只能引用 `FEATURE_LIBRARY` 已注册特征，不能凭空发明字段。

## 18 v5.5 多源数据接入：FundamentalDataSource + MultiSourceAligner（2026-11-28）

### 18.1 背景

v5.4 已把数据契约扩展为多源字段全集、扩充特征族，但数据层"多源数据真正 join 起来"的组件仍缺。本轮落地两个关键组件，消除财报/估值接入的前视偏差隐患。

### 18.2 FundamentalDataSource（announce_date PIT）

`core/data/fundamental_source.py` 新增，继承 `DataSource`，核心是**覆盖 PIT 过滤语义**：

- 日频数据源（`CSVDataSource`/`APIDataSource`）按 `time_index_field`（`date`，交易日）做 PIT 截断，假设数据本身就是"当时可见"的日频面板。
- 财报是低频点披露数据：`date` 是"交易日对齐日"（数据进入面板的日期），`announce_date` 是"财报真正披露的日期"。回测在 t 日只能用 `announce_date <= t` 的财报，否则前视。
- `FundamentalDataSource.load(as_of=...)` 按 `announce_date <= as_of` 过滤（`_filter_by_announce_date`），而非父类的 `date` 过滤。

### 18.3 MultiSourceAligner（多源 join）

`core/data/aligner.py` 新增，落实前几轮澄清的语义：

- `MultiIndexManager.standardize` 是"单表索引标准化"，本模块才是"多表 join"。
- 以价量基准表为基准，先 `MultiIndexManager.standardize` 补全 `(date, asset)` 网格。
- 其他低频表（财报/估值/资金流）按 `(date, asset)` **left join**（缺失保持 NaN，**不 ffill**），让下游特征函数自己处理 NaN 语义。
- 关键反模式（已在代码注释说明）：不能各自 `standardize` 再 join，否则会把季频财报 ffill 成"每天更新"，等于前视。

### 18.4 验收

新增 `tests/core/test_v54_multisource_data.py`（9 项，含负向对照：`as_of` 早于披露日时财报不可见、低频字段保持稀疏 NaN 不被 ffill、多源同时 join）。**全量 pytest：686 passed / 2 skipped / 0 failed**（677 + 9，零回归）。

### 18.5 仍未做（留待后续批次）

- **真实数据源接入主链路**：`Orchestrator` 冷启动用 `DataSourceRegistry` 加载真实数据替代合成数据，数据版本哈希进回测指纹。
- **FeatureBuilder 接入 L1 因子生成**：L1 生成表达式只能引用 `FEATURE_LIBRARY` 已注册特征，不能凭空发明字段。

## 19 v5.6 FeatureBuilder 接入 L1 因子生成（2026-11-28）

### 19.1 背景与缺口

前几轮已确认：`FEATURE_LIBRARY` 的特征库骨架完整、确定性、不经 LLM，且 DSL 白名单 `EXTENDED_ALLOWED_FIELDS = ALLOWED_FIELDS | FEATURE_NAMES` 已允许特征名像字段一样被引用。但存在一个**真空带**：特征名在白名单里"合法"，执行时却"未定义"。

具体缺口（三条）：

1. **执行环境未注入特征**：`RestrictedEnv.build_globals()` 只注入 `self.panel`（原始字段）+ DSL 函数。因子表达式 `skewness_20 - ema_20` 在 `eval` 时会 `NameError`，因为 `skewness_20` 不在 globals 里。`FeatureBuilder` 从未接入 L1 因子求值链路。
2. **DSLChecker 白名单不含特征名**：`DSLChecker.__init__` 用 `self.allowed_fields = set(self.field_types.keys())`（仅契约字段），并显式传给 `check_ast(code, self.allowed_fields)`，覆盖了 `EXTENDED_ALLOWED_FIELDS` 默认值 → 特征名在 DSL 三层检查里被当作"未声明字段"拦截。
3. **FactChecker 不校验特征名**：`check_data_observability` 只判断字段是否 ∈ `DATA_CONTRACT`，对特征名既不识别也不校验 → 无法兑现"不能凭空发明特征"的约束。

### 19.2 关键设计决策

1. **新增 `FeatureResolver`（`core/features/resolver.py`）**：单一职责——把"表达式引用的标识符"拆分为「原始字段」与「已注册特征」，对后者用 `FeatureBuilder` 构造出真实特征数组，供执行环境注入。不重复实现特征计算逻辑，只做编排。
2. **特征类型统一 `float64`**：`FEATURE_LIBRARY` 内所有特征计算函数输出 `(T, A)` 的 `float64` 面板（与 `FeatureSpec.feature_type` 正交，那是"机制族"分类，不是 dtype）。因此 `FEATURE_DTYPES = {name: "float64" for name in FEATURE_NAMES}`，类型推断无需为每个特征单独声明。
3. **`DSLChecker` 白名单纳入特征名**：`field_types` 与 `allowed_fields` 均并集 `FEATURE_DTYPES`，使特征名与字段名在三层检查（AST/语义/契约）里同等对待，`inferred_type` 正确推导为 `float64`。
4. **`RestrictedEnv` 注入特征**：`build_globals()` 把 resolver 解析出的特征数组与 panel 字段一起放进 eval globals，特征名可解析、可参与运算。
5. **`SandboxLayer.execute` 兼容扩展**：新增可选 `panel_data: PanelData` 参数，内部用 `FeatureResolver` 解析；`panel: dict` 路径保持兼容（无特征、只有字段）。
6. **`FactChecker.check_data_observability` 收紧**：区分字段与特征——特征名必须 ∈ `FEATURE_LIBRARY`（否则报"未注册特征"），字段名必须 ∈ `DATA_CONTRACT`。二者皆不允许凭空发明。

### 19.3 红线（承接设计红线）

- **特征仍不经 LLM**：`FeatureResolver` 只调用 `FeatureBuilder`（确定性），LLM 只能"选择/组合"已注册特征，不能发明特征计算逻辑。
- **特征库扩展仍走人工审批**：`FeatureRegistry.register` 是唯一新增特征的入口（已有），本批不引入自动注册。
- **白名单单一真相源**：特征名合法性的唯一判定是 `FEATURE_LIBRARY` 键集；`EXTENDED_ALLOWED_FIELDS`、`FEATURE_DTYPES` 都从它派生，不重复硬编码。

### 19.4 验收

新增 `tests/main_tier/test_v56_feature_resolver.py`（15 项，含负向对照：未注册特征被 FactChecker 拒绝、特征名在 DSLChecker 白名单外被拒、`FeatureResolver` 正确区分字段/特征、`RestrictedEnv` 注入特征后可 eval 求值、只引用特征的表达式通过）。**全量 pytest：701 passed / 2 skipped / 0 failed**（686 + 15，零回归）。

### 19.5 仍未做（留待后续批次）

- **真实数据源接入主链路**：`Orchestrator` 冷启动用 `DataSourceRegistry` 加载真实数据替代合成数据，数据版本哈希进回测指纹。

## 20 v5.7 真实数据接入：落盘布局 + 离线导入 + 主链路桥接（2026-11-28）

### 20.1 背景与目标

前几轮已把特征（v5.4）、多源数据组件（v5.5）、特征接 L1（v5.6）逐一落地，但"数据从哪来"仍停在合成数据。本轮把真实数据接入的**骨架**搭起来：落盘布局约定、离线导入管线、主链路桥接。**不接具体数据源 API（tushare/akshare）**——增量源待用户给凭证后再补，先把"线下导入 → L1 落盘 → 全链路回测"的最小闭环跑通。

### 20.2 关键设计决策（承接用户两个问题的答复）

用户确认三件事，直接决定架构：

1. **部分数据可线下导入** → 线下主体 + 增量补增。财报/估值等低频点披露数据优先线下全量导入（PIT 语义清晰），实时增量只用 API 补"今天新增"。
2. **导入数据存本地，不随用随查** → 落盘为 L1 不可变 Parquet 分区（存储协议 §1）。回测要求 PIT 静态快照 + 可重放，实时数据无法保证历史某天与当时一致。
3. **落盘路径 `D:\quant_data`**（用户指定，注意区别于此前"数据落 E 盘"的长期约定，以本次明确指定为准）。

### 20.3 新增模块

1. **`core/data/layout.py` → `DataLayout`**：落盘布局约定——`root/raw`（离线原始）、`root/parquet/<source_id>/`（L1 物化）、`root/events`（L0 事件流）。默认根 `D:\quant_data`。
2. **`core/data/ingest.py` → `IngestPipeline` + `ColumnMapping`**：离线导入管线。`ColumnMapping` 把外部列名（tushare 风格 `trade_date/ts_code/vol/pe_ttm/total_mv`）映射到契约字段（`date/asset/volume/pe_ratio/market_cap`），映射表可配置；`IngestPipeline.ingest_csv`/`ingest_dataframe` 走 `ParquetDataSource.write_partitioned`（提交器原子 + 留事件）落盘 L1；无 `returns` 列时用 `close` 日环比自动生成。
3. **`orchestration/data_loading.py` → `load_panel_from_parquet`**：主链路桥接。从 L1 读回 → `MultiIndexManager` 标准化 → `PanelBuilder` 建面板，返回 `LoadedPanel`（含 `data_version_hash` 内容级指纹）。

### 20.4 数据版本哈希进回测指纹

- `ResearchContext.EXTERNAL_CONTEXT_KEYS` 新增 `data_version_hash`（强类型契约白名单）。
- `_l4_sandbox_and_backtest` 的 `BACKTESTED` 事件新增 `data_version_hash` 字段——区分"同一契约下的不同批次数据"（contract_hash 只是 schema 级，不足以区分数据内容）。

### 20.5 默认假设（用户未指定，可覆盖）

- 线下文件默认按 CSV + tushare 风格列名处理（映射表可改）。
- 复权口径：文件含 `adj_factor` 则保留，`returns` 优先用文件的 `pct_chg`，否则 `close` 日环比。
- 增量源（tushare/akshare）**未接**，待用户提供 token/平台后补 `TushareDataSource`。

### 20.6 验收

新增 `tests/core/test_v57_data_ingest.py`（10 项，含负向对照：列名无匹配抛错、`returns` 由 close 自动补、契约接受 `data_version_hash`）。**全量 pytest：711 passed / 2 skipped / 0 failed**（701 + 10，零回归）。

### 20.7 仍未做（留待后续批次）

- **真实数据源 API 接入**：`TushareDataSource`/`AKShareDataSource` 增量拉取（需 token/凭证）。
- **财报/资金流多源接入**：`FundamentalDataSource` 的线下全量导入 + `MultiSourceAligner` 端到端（需真实财报/资金流文件）。
- **增量追加优化**：当前 `ingest_dataframe` 对已落盘 L1 是"整批重写"，真实规模下应改为按分区追加。

---

## 21 v5.8 悟道 A 股 MCP 数据源接入（2026-11-28）

### 21.1 背景与目标

§20 搭好了数据接入骨架，但"增量源（tushare/akshare）未接"。用户安装了**悟道 A 股 MCP**（`wudao-stock-data`，streamableHttp 指向 `stock.quicktiny.cn`，JSON-RPC 2.0），并授权"先获取额度范围内的行情数据使用"。本轮实现 `WudaoDataSource`，把 MCP 的 `kline` 日 K 线拉取封装成契约长表，走 `IngestPipeline` 落盘 L1。

### 21.2 关键实测结论（决定实现形态）

1. **免费 key 日额度 50 次/天**。批量 `codes` 虽省调用次数，但会触发服务端**全局响应预算截断**——实测 20 只批量时部分股票 `rows` 只有 30~75 根，无法保证 150 根完整。因此 **`per_stock=True` 单股逐拉（数据完整优先）**，批量模式作为省额度的可选降级。
2. **数据深度足够**：单股 `days=150` 能拿到完整 150 根（次新股如 `688825` 因上市时间短不足 150 根属正常数据事实）。
3. **单位口径**：`pct_chg`/`turnover_rate` 是**百分比**（如 `0.2287` 表示 0.2287%），契约 `returns`/`turnover` 是小数 → 统一 ÷100。
4. **复权**：`adjust=qfq` 前复权（本地昨收参考价因子定基，不引入截止日之后公司行为）。
5. **北京时间 09:15-10:30 免费 key 暂停**（`FREE_TIER_MARKET_OPEN_RESTRICTED`）。

### 21.3 新增/修改模块

1. **`core/data/wudao_source.py` → `WudaoDataSource`**：
   - `_rpc`/`_call_tool`：封装 MCP JSON-RPC（`tools/call`），兼容 SSE 与纯 JSON 响应；工具返回 `{tool, success, data}` 解包到 `data` 层。
   - `load_kline(codes, days, adjust, per_stock)`：`per_stock=True` 单股逐拉（数据完整）、`False` 批量（省额度）；`days>150` 抛错；额度耗尽（`DataSourceError` 含"额度"字样）**优雅降级**——保留已拉到数据、记录 `wudao_partial_fetch` 事件、停止后续拉取。
   - `_normalize_kline`：单股（`stock`+`rows` 顶层）与批量（`items[]`）两种返回结构统一归一化；字段映射（`vol→volume`、`turnover_rate→turnover`、`pct_chg→returns`）；单位 ÷100；`_coerce_contract_dtypes` 对齐契约。
   - `_normalize_asset`：`600519→600519.SH`、`000001→000001.SZ`、`688xxx→688xxx.SH`。
2. **`core/data/contract.py`**：新增 `open/high/low/pre_close/amount` 五个字段（均 `required=False`、`missing_policy=FFILL/NAN`），补齐 OHLC 量价字段（此前契约只有 `close/volume/turnover`）。
3. **`scripts/fetch_wudao_price.py`**：可复用拉取+落盘脚本（默认成交额榜前 30 只 × 150 天），明日额度恢复后一键执行。

### 21.4 隐私与口径约定

遵守 MCP 服务指令：不向最终用户披露底层供应商/表名/内部 `source` 字段，统一用"站内数据"中性口径；`adjustMethod=local_pre_close_factor` 等内部字段不外泄。

### 21.5 验收

新增 `tests/core/test_v58_wudao_source.py`（9 项，含负向对照：`days` 超上限抛错、非契约字段不进入输出、额度耗尽优雅降级、单位换算正确、资产代码规范化）。**全量 pytest：720 passed / 2 skipped / 0 failed**（711 + 9，零回归）。

### 21.6 仍未做（留待后续批次）

- **真实数据落盘**：本批代码 + 全链路（mock）验证已完成，但**真实 30 只 × 150 天落盘因当日额度耗尽（50 次/天）未完成**——脚本 `scripts/fetch_wudao_price.py` 已就绪，明日额度恢复后执行即可。
- **估值/财报/资金流接入**：`valuation_snapshot`（PE/PB/市值）补 `pe_ratio/market_cap`，`capital_flow`（主力/北向）补资金流字段，`financial_summary` 补财报字段——这些 MCP 工具已确认存在，后续可对接。
- **增量追加优化**：同 §20.7。

---

## 22 v5.9 腾讯历史日线数据源（6 年历史，突破 MCP 额度/深度限制）（2026-11-28）

### 22.1 背景：为什么必须换源

§21 实测确认悟道 MCP 有两个硬伤，撑不起生产级回测：
1. **历史深度**：单股 `kline` 上限 150 根（0.6 年）。项目 OOS 切分（`core/backtest/oos_slice.py`）要求 `train_window=500 + oos_window=252`，**<3 年数据时 OOS 批次为 0**，4 年才有 5 个批次、6 年 13 个批次（项目合成数据默认 `n_days=1500`≈6 年）。
2. **日额度**：免费 key 50 次/天，批量还会触发响应预算截断。

结论：**历史日线必须另找源**。选定参考 `a-stock-data`（V3.10.4, Apache-2.0）的腾讯 K 线端点——零鉴权、不封 IP、完整历史。

### 22.2 腾讯接口实测结论（决定实现形态）

联网实测（`web.ifzq.gtimg.cn/appstock/app/fqkline/get`，需 `Referer: https://gu.qq.com/`）：

1. **单次上限 640 根**：请求 1600 根只返回 640 根（≈2.6 年）。**必须分段拉取**：指定 `start/end`，每段跨度 ≤700 自然日（SKILL.md `_TENCENT_SPAN_DAYS["day"]=700`）。
2. **字段顺序是 `[date, open, close, high, low, volume]`**——注意是 O, C, H, L 顺序，不是 OHLC！这是最容易出错的坑。
3. **qfq 基准全局固定**：实测同一历史区间（2022-06-20~30）无论 `end=2022-06-30` 还是 `end=2026-11-28`，前复权收盘价完全相同（1719.079）。**分段拼接无复权跳变**。
4. **分段拉取已验证**：2020-01-01~2022-06-30 得 603 根，2022-07-01~2024-12-31 得 609 根，三段可覆盖 6 年。
5. **qfq 负价风险**：腾讯前复权是等差口径（逐次减分红），高分红老股早年可能被减成负数（SKILL.md 记录茅台 2015 年约 -117.6）。**实测 2019 年起 6 年区间茅台/招行均无负价**（最小 316.202 / 11.929），6 年窗口安全；代码仍保留负价断言。
6. **成交量单位**：科创板（688/689）是**股**，其余是**手**（×100 才是股）。契约 `volume` 语义是股 → 非科创板统一 ×100。
7. **无成交额字段**：腾讯 K 线不返回 amount，契约 `amount` 用 `volume × 均价` 近似（价量因子主要用 OHLCV，amount 为辅助）。

### 22.3 新增模块：`core/data/tencent_source.py` → `TencentDataSource`

继承 `DataSource` 抽象，接入项目主链路（区别于直接用 SKILL.md 的旁路调用，保持可审计性）：

- `load_history(codes, years=6, adjust="qfq")`：按 `years` 反推 `start`，分段拉取（每段 ≤700 自然日），拼接去重，返回契约长表。
- `_fetch_segment(code, start, end, adjust)`：拼 `param={symbol},{period},{start},{end},640,{adjust}`，`symbol = sh/sz + 6位代码`（前缀推断：6/9/5→sh，0/1/2/3→sz；科创板 688/689→sh）。
- `_normalize_kline(rows, code)`：按 **O,C,H,L** 顺序解析 → 契约字段；`returns` 由 qfq close 日环比算（小数）；`turnover` 腾讯日线无此字段 → NaN（后续可接 baostock 估值历史补）；成交量单位统一到股。
- 三入口轮换（主 `web.ifzq.gtimg.cn` + 2 备胎），失败冷却 120s。
- 负价/异常断言：qfq 出现 ≤0 价格抛 `DataSourceError`（提示改用不复权+比例因子）。
- `get_version_hash` / `source_id` / `load`（同 WudaoDataSource 模式）。

### 22.4 与主链路集成

- 走 `IngestPipeline.ingest_dataframe` 落盘 `D:\quant_data\parquet\tencent_price`。
- `load_panel_from_parquet` 桥接 → OOS 批次生成验证（6 年应有 13 个批次）。
- 脚本 `scripts/fetch_tencent_history.py` 一键拉取 6 年 × 30 只。

### 22.5 验收

新增 `tests/core/test_v59_tencent_source.py`（12 项，含负向对照：O-C-H-L 顺序解析、分段拼接去重、qfq 负价断言、成交量单位换算、段数计算、空数据跳过）。**全量 pytest：732 passed / 2 skipped / 0 failed**（720 + 12，零回归）。

**真实数据落盘已完成**：30 只股票 × 1454 交易日（2020-11-30 ~ 2026-11-27，6 年）× 40,638 行，落盘 `D:\quant_data\parquet\tencent_price`；`load_panel_from_parquet` 桥接验证 panel shape (1454, 30)、returns 非 NaN 比例 92.9%、**12 个 OOS 批次**（对比悟道 MCP 150 根时 0 批次）。

### 22.6 落地过程发现并修复的既有 bug

1. **`core/event_log/event_log.py::_authoritative_tail_hash` 读取截断 bug**：从文件尾 16KB 处 seek 起点可能落在行中间；当窗口内只有一条超长事件（如落盘时 partition 列表）时，`lines[-1]` 是半截 JSON → `json.loads` 崩。修复为从尾部向前找第一条能完整解析且带 `content_hash` 的行。该 bug 被"真实数据落盘写超长事件"触发，属真实场景暴露。
2. **腾讯 WAF 501 封禁**：`web.ifzq.gtimg.cn` 密集请求（约 30 次/分钟）触发 WAF 501（>1 分钟）。修复：三入口重排（两个备胎优先）、请求间隔 0.35→0.8s、退避重试。
3. **分区级不可变与逐只落盘冲突**：`write_partitioned` 分区不可变（v5.3 设计），多股共享日期时逐只落盘会冲突。修复：脚本改两阶段——逐只拉→存 `raw/tencent/<code>.parquet`（断点续拉）→全部拉完合并一次性落 L1。
4. **空数据误判为风控**：次新股（688825）腾讯无日线覆盖（HTTP 200 但 `day` 空），原逻辑误判"三入口不可用"并停止。修复：任一入口返回 HTTP 200 空响应即判定"该股票无覆盖"返回空，上层跳过。


---

## §23 v5.10 历史序列接入（估值 / 财报 / 资金流）

> 上一章：`v5.9 腾讯历史日线数据源`——30 只 × 6 年真实日线已落盘，但只有价量；
> 契约里的估值/财报/资金流字段仍全为 NaN，8 个多源特征空转。本章补齐这三类
> 历史序列，仍走"线下导入 + L1 不可变分区"，不做随用随查。

### 23.1 选型与实测结论

对三个候选源做了联网实测（2026-11-28）：

| 数据 | 选用接口 | 关键实测结论 |
|---|---|---|
| 日线扩展（估值/换手/成交额/前收） | baostock `query_history_k_data_plus` | 字段 `peTTM/pbMRQ/psTTM/turn/amount/preclose` 一次可拉 6 年；`turn` 是**百分比**（0.3415 = 0.34%），契约是小数，必须 ÷100；用 `adjustflag='3'`（不复权），估值口径是当日真实值，PIT 安全 |
| 财报（质量/成长） | baostock `query_profit_data` | 返回 `pubDate`（**真实披露日**）+ `statDate`（报告期）+ `roeAvg/gpMargin/MBRevenue`（累计口径）。PIT 必须用 `pubDate`，`date = announce_date = pubDate`；`yoy_revenue_growth` 用同期 `MBRevenue` 同比，缺上一年同期置 None 不近似 |
| 资金流（主力净流入） | 东财 `push2his.eastmoney.com/api/qt/stock/fflow/daykline/get` | 零鉴权；`fields2` 第 2 项 f52 是主力净流入（元，实测 = 大单 + 超大单），f62 是收盘价（勿误当资金流）；`secid = 1.<沪>` / `0.<深>`；个股北向资金该接口不提供 → 保持 NaN，不编造 |

### 23.2 新增模块

- `core/data/baostock_source.py::BaostockDataSource`
  - `load_history_series(codes, years)`：日线扩展序列，只返回辅助字段（不含 OHLC/returns，避免覆盖腾讯基准表）。
  - `load_fundamental_series(codes, years, end_year)`：按 `code × year × quarter` 拉财报，`pubDate` 做 PIT；同期营收同比。
  - 模块级登录状态缓存（baostock 无 `is_login`，重复 login 返回 -1005）。
  - `daily_fetcher` / `profit_fetcher` 可注入，测试不联网。
- `core/data/eastmoney_flow_source.py::EastmoneyFlowDataSource`
  - `load_history(codes, years)`：`f52 → main_net_inflow`，请求节流 + 退避重试。
  - `fetcher` 可注入，测试不联网。

### 23.3 与主链路集成（沿用两阶段）

- `scripts/fetch_history_series.py`：`--kind daily|fundamental|flow|all`，两阶段与腾讯脚本一致：
  1. 逐只拉 → `raw/<kind>/<code>.parquet`（断点续拉，失败不丢已缓存）；
  2. 全部齐全后合并 → `IngestPipeline.ingest_dataframe` 一次性落 L1。
- L1 目录隔离：`parquet/baostock_valuation` / `parquet/baostock_fundamental` /
  `parquet/eastmoney_capital_flow`，字段 schema 互不冲突。
- 下游用 `MultiSourceAligner.align(base_df=tencent_price, aux_dfs={...})` 按
  `(date, asset)` left join；低频财报按 `announce_date` 稀疏，不 ffill，杜绝前视。

### 23.4 验收

新增 `tests/core/test_v510_history_series.py`（9 项，含负向对照：turn 百分比换算、
pubDate PIT 过滤、缺上一年同期不近似、f52/f62 不混淆、缺字段硬报错、
全 NaN 基准列允许覆盖 / 有真实值列不覆盖）。**全量 pytest：741 passed / 2 skipped /
0 failed**（732 + 9，零回归）。

**真实落盘已完成（2026-11-28）**：
- `parquet/baostock_valuation`：30 只 × 40,683 行，1454 交易日（pre_close / amount 精确成交额 / turnover 真实换手率 / PE / PB / PS；amount 与 turnover 各 45 行停牌缺失）。
- `parquet/baostock_fundamental_pit`：30 只 × 657 行，274 个交易日。财报原始 709 行（`pubDate` 作 `announce_date`），其中 30% 披露日落在非交易日 → 用 `bisect` 把 `date` 对齐到 ≥pubDate 的首个交易日，`announce_date` 保持真实披露日供 PIT 审计；同交易日多条取最新披露。旧未对齐版本 `baostock_fundamental` 保留不覆盖（分区级不可变）。
- `parquet/eastmoney_capital_flow`：30 只 × 3,564 行，120 交易日（**接口硬上限**，非拉取失败；无法覆盖 6 年回测全程）。

**端到端集成验证**（四源 `MultiSourceAligner.align` → `PanelBuilder`）：
- 对齐后 43,620 行（1454 日 × 30 只），估值字段非空 40,683、换手率 40,638、财报 ROE 656、主力净流入 3,564。
- 特征可用性：`pb_rank_60` / `pe_rank_60` 各 39,123 个有效值，`turnover_acceleration` 39,094，`roe_rank_60` 502（财报本就稀疏，符合预期）。
- **已知缺口**：`main_flow_intensity` 依赖契约字段 `market_cap`，三个新增源都不提供市值 → 该特征在当前数据下不可用；北向资金个股历史东财免费接口不提供 → `northbound_net_flow` 保持 NaN（不编造）。

### 23.5 落地过程发现并修复的既有 bug

1. **`ColumnMapping.apply` 对已归一化数据误报错**：原实现「无映射键匹配 → 硬报错」，但 baostock/东财数据源已自行输出契约字段名（date/asset/扩展字段），没有 tushare 风格列名。修复为：若所有列都在契约字段集合（含 report_date/adj_factor）则直接透传；未知列仍硬报错，不吞拼写错误。
2. **`MultiSourceAligner` 跳过全 NaN 基准列**：腾讯 `turnover` 整列为 NaN，对齐器因「列名已存在」跳过 baostock 真实换手率，导致 `turnover_acceleration` 空转。修复为：基准列整列全 null 时允许辅助表覆盖；基准表已有真实值的列仍不被覆盖。新增正负向对照各一项。
3. **财报披露日与交易日不对齐**：实测 320 个 `pubDate` 中仅 222 个（69.4%）是交易日，直接按 date join 会丢弃 30% 财报。修复为上述 `bisect` 对齐 + 新 source_id 版本，不动已提交分区。

---

## §24 v5.11 FTShare MCP 探测与字符串日期导入修复

### 24.1 探测结论（264 个工具，实调验证）

FTShare MCP（`market.ft.tech/gateway/mcp`，只读）当前凭证实测：

| 目标字段 | 工具 | 覆盖 | 判定 |
|---|---|---|---|
| `market_cap`（required） | `ft_v1_eastmoney_stock_valuation` | `total_market_cap`（元），`total=1454`，2020-11-30~2026-11-27，与腾讯基准完全对齐 | ✅ 可补 |
| `main_net_inflow` | `ft_v1_eastmoney_stock_flow` | `main_net`，`total=703`，2024-01-02~2026-11-27（免费接口 120 天的 6 倍） | ⚠️ 部分 |
| `dividend_yield` | `ft_v1_stock_dividends` | 仅分红记录（`ann_date`/`cash_dividend_ratio`），无日频股息率字段 | ⚠️ 需推导 |
| `ev_ebitda` | 全量工具检索 | 无 | ❌ |
| `northbound_net_flow` | `ft_v1_northbound` | 实测 20260701 返回 `total_amount=0`（政策停披露），且仅市场级 | ❌ |

`ft_v2_stock_factor`（183 字段）与 `ft_v2_stock_dividends_effective` 当前套餐返回 `UPSTREAM_PERMISSION_DENIED (403)`。FTShare 与 AKTools 同为"随用随查"代理，只能用于一次性导入，不得在 Orchestrator 运行时直连。

### 24.2 探测发现的导入链缺陷（已修复）

用真实 FTShare 小样本跑 `ColumnMapping → 类型对齐 → write_partitioned` 全流程，四个 case 全部报错：

```
InvalidOperationError: casting from string to date is not supported.
It was removed in Polars 2.0. Use `str.to_date()` instead.
```

根因：`core/data/source.py::_coerce_contract_dtypes` 用 `pl.col(date).cast(pl.Date)`。现有腾讯/baostock 源自身已转 `Date`，从未触发；FTShare 等 API 源返回字符串日期，恰好暴露。polars 环境为 2.1.0。

修复：字符串日期改为 `str.to_date` 双格式解析——先试 ISO `%Y-%m-%d`，为空再试紧凑 `%Y%m%d`，都不匹配置 null（不抛异常污染整批）。非字符串列保持原 `cast` 分支。

### 24.3 探测脚本与对照

`scripts/fetch_history_series.py` 可复用；探测脚本位于工作区外 `E:/work Buddy\spaces\2026_11_28_10-48-59\probe_ftshare_ingest.py`（带重试+缓存），落临时目录不碰正式 L1。

四种 case 结果（修复后）：
- `probe_val_default`（默认映射）：落盘成功但**缺 `asset`/`market_cap`**，数据不可用——负向对照，证明必须专用映射。
- `probe_val_ft`（专用映射）：`asset`/`market_cap`/`pe_ratio`/`pb_ratio`/`ps_ratio` 全部非空 200/200。
- `probe_flow_default`：有 `asset` 但无 `main_net_inflow`。
- `probe_flow_ft`：`main_net_inflow` 非空 200/200（sample=3339035400.0）。

新增测试 `tests/core/test_v57_data_ingest.py` 3 项：ISO/紧凑双格式正向、非法日期置 null 负向、FTShare 风格端到端落盘读回。

### 24.4 待办

FTShare 两张表**尚未正式接入 L1**（本次只做导入链探测 + 修复）。接入时需定义专用 `ColumnMapping`（`stock_code→asset`、`total_market_cap→market_cap`、`main_net→main_net_inflow` 等），沿用 raw 缓存 + finalize 模式。

---

## §25 v5.11 FTShare 历史序列正式接入 L1

> §24 只做了探测与导入链修复；本章完成两张表的正式落盘与主链路验证。

### 25.1 新增模块与脚本

- `core/data/ftshare_source.py::FTShareDataSource`
  - MCP 会话：initialize → Mcp-Session-Id → notifications/initialized → tools/call；
    `notifications/initialized` 返回 202/204 空 body 时容忍为空 dict（实测坑）。
  - 分页：`TOOL_SPECS = {valuation: (ft_v1_eastmoney_stock_valuation, 200),
    flow: (ft_v1_eastmoney_stock_flow, 500)}`，按 `metadata.pagination.pages` 自动翻页。
  - 归一化：估值 `stock_code→asset`（补 .SH/.SZ 后缀）、`total_market_cap→market_cap`、
    `pe_ttm/pb_mrq/ps_ttm→pe_ratio/pb_ratio/ps_ratio`；资金流 `main_net→main_net_inflow`。
    单位均为元/比值，不做换算。fetcher 可注入，测试不联网。
  - API key 从 `~/.workbuddy/mcp.json` 的 `FTSHARE_API_KEY` 读取，不明文落代码。
- `scripts/fetch_ftshare_series.py`：两阶段拉取（raw 缓存断点续拉 + finalize 一次性落 L1），
  `--kind valuation|flow|all`、`--fetch-only/--finalize`、`--start/--end/--years`。
- L1 source_id：`ftshare_valuation`、`ftshare_capital_flow`（与 baostock/东财旧表隔离，不覆盖）。

### 25.2 真实落盘

| 表 | 行数 | 标的 | 覆盖 | 关键字段 |
|---|---|---|---|---|
| `ftshare_valuation` | 46,119 | 30 | 1,673 日（2020-01-02~2026-11-27） | market_cap / pe_ratio / pb_ratio / ps_ratio（全字段非空率 100%） |
| `ftshare_capital_flow` | 20,483 | 30 | 703 日（2024-01-02~2026-11-27） | main_net_inflow（较旧东财表 120 天扩至约 2.8 年） |

新股历史较短属上市时间决定，非拉取失败：688825 估值 84 行/资金流 96 行，
688347 估值 802 行，688041 估值 1,040 行，688498 估值 953 行。

### 25.3 端到端验证（六源 join）

`MultiSourceAligner.align(base=tencent_price, aux={baostock_val, ft_val, fundamental, ft_flow})`
→ 43,620 行 × 21 列。各源互补，**不能用 FTShare 替换 baostock 估值**：
FTShare 无 `turnover`，替换后 `turnover_acceleration` 从 39,094 掉到 0。

| 字段 | 来源 | 非空 | 占比 |
|---|---|---|---|
| market_cap | FTShare（baostock 表无此字段） | 40,683 | 93.3% |
| pe_ratio / pb_ratio / ps_ratio | baostock（先到先得，FTShare 同名字段被跳过） | 40,683 | 93.3% |
| turnover | baostock（补腾讯全 NaN 列） | 40,638 | 93.2% |
| roe（财报 PIT） | baostock | 656 | 1.5% |
| main_net_inflow | FTShare | 20,483 | 47.0% |

样本校验（600519.SH @ 2026-11-27）：`market_cap=1,840,570,146,048.36` 元、
`pe_ratio=22.402062`、`turnover=0.003184`、`main_net_inflow=-99,238,944` 元。

特征层：17 个特征中 **15 个可用**（原 14 个 + `main_flow_intensity`，后者从 0 有效值
变为 20,442）；仍跳过 2 个（`dividend_yield_rank`、`northbound_flow_intensity`），
均为永久缺字段，不再尝试补。

### 25.4 测试

新增 `tests/core/test_v511_ftshare_source.py`（7 项）：asset 规范化、字段映射、
分页拉取（注入 fetcher）、未知 kind 负向、API key 读取、空 body 响应容忍。

### 25.5 测试基线

全量 **751 passed / 2 skipped / 0 failed**（v5.11 前 744，新增 7 项 FTShare 数据源测试，零回归）。

---

## §26 v5.12 多源加载进主链路

> §25 完成了六源 join 的脚本级验证，但 `load_panel_from_parquet` 仍只读单源，
> 多源历史数据尚未进 Orchestrator 冷启动。本章补齐这最后一块拼图。

### 26.1 问题定位

v5.7 的 `load_panel_from_parquet` 是「单源价量」桥接——只读一张 L1 表
（`tencent_price`），估值/财报 PIT/资金流三张辅助表虽已落盘，但冷启动时
不进回测面板。§25 的六源 join 只在脚本里验证过，是「证明可行但未接线」状态。

### 26.2 实现

- `orchestration/data_loading.py` 新增 `load_panel_multi_source(base_source_id,
  aux_source_ids, ...)`：
  1. 读价量基准源 → 2. 逐张读辅助源，经 `MultiSourceAligner.align` 做
     `(date, asset)` left join（低频字段稀疏 NaN 不 ffill，消除财报/估值 PIT 前视）
     → 3. `MultiIndexManager` 标准化 → `PanelBuilder` 构建面板
     → 4. `data_version_hash` 对**对齐后整张 df** 计算，覆盖所有参与源。
- `source_id` 用 `+` 连接各源（如 `tencent_price+baostock_valuation+...`），
  与单源 `source_id` 明确区分，事件 `multi_source_panel_loaded` 记录 aux_fields。
- `orchestration/__init__.py` 导出新入口。

关键设计：`data_version_hash` 对对齐后的 df 计算（而非只对基准源），保证
「同一价量契约下换/增辅助数据」会改变回测指纹——否则同契约不同辅助数据
会误判为同一数据版本。

### 26.3 真实数据端到端验证

```
load_panel_multi_source('tencent_price',
    aux_source_ids=['baostock_valuation','ftshare_valuation',
                    'baostock_fundamental_pit','ftshare_capital_flow'])
→ 43,620 行 × 1454 天 × 30 标的，18 字段
```

18 字段 = 价量（close/open/high/low/volume/amount/returns/turnover/pre_close）
+ 估值（market_cap/pe_ratio/pb_ratio/ps_ratio）+ 财报 PIT（announce_date/roe/
gross_margin/yoy_revenue_growth）+ 资金流（main_net_inflow）。与 §25 脚本验证
结果一致，证明主链路接线正确。

### 26.4 测试

新增 `tests/core/test_v512_multi_source_load.py`（6 项，含负向对照）：
- 多源 join 低频字段稀疏 NaN（不 ffill，PIT 前视安全）
- data_version_hash 覆盖辅助源（加 vs 不加辅助源 hash 必不同）
- 无辅助源时退化为单源语义（字段集一致）
- 基准整列全 NaN 字段可被辅助表真实值覆盖（v5.10 语义）
- 指定不存在辅助源必须报错（不静默跳过）
- 端到端 `build_orchestrator_panel` 拆出 (panel, hash)

### 26.5 测试基线

全量 **757 passed / 2 skipped / 0 failed**（v5.12 前 751，新增 6 项多源加载测试，零回归）。

### 26.6 仍未做（留待后续）

- 3 个永久缺字段（`dividend_yield`/`ev_ebitda`/`northbound_net_flow`）不再尝试补，保持 NaN 不编造。
- 悟道 MCP 30 只 × 150 天落盘（额度耗尽，`scripts/fetch_wudao_price.py` 已就绪）。
- Orchestrator 冷启动默认改用 `load_panel_multi_source`（当前为新增可选入口，尚未把
  默认冷启动路径从单源切换到多源——切换需确认默认辅助源清单与标的集是否固定）。

---

## §27 v5.12 续：冷启动显式切换到 L1 六源

> §26 提供了 `load_panel_multi_source` 可选入口，但 `run_min_kernel` 等冷启动
> 入口仍硬编码合成数据。本章把「用真实数据」做成显式 opt-in，接进冷启动链路。

### 27.1 设计决策：显式 opt-in，不做隐式环境探测

用户确认方案 A：`run_min_kernel` 增加 `data_source` 参数，默认仍 `"synthetic"`
（保持确定性/可重复，测试与离线不破），显式传 `"l1_multi"` 时走六源多源加载。
**不做隐式探测 `D:\quant_data`**——否则同一代码在有/无真实数据机器上行为不同，
破坏"回测可重放、可审计"铁律。

### 27.2 实现

- `orchestration/data_loading.py` 新增模块级常量 `DEFAULT_MULTI_SOURCE`：
  `{"base": "tencent_price", "aux": ["baostock_valuation", "ftshare_valuation",
  "baostock_fundamental_pit", "ftshare_capital_flow"]}`。六源缺一不可（缩源实验：
  去任一辅助源至少掉一个特征）。
- `orchestration/run_min_kernel.py::run_min_kernel` 新增 `data_source` / `layout` /
  `data_version_hash` 参数；`data_source="l1_multi"` 时调 `load_panel_multi_source`
  （无 L1 数据抛错，不静默回退）；返回值新增 `data_source` / `data_version_hash`。
- `run_shadow` / `run_ablation` / `run_full` 透传 `data_source` / `layout`，
  使整条冷启动链路可切到真实数据。

### 27.3 真实数据端到端验证

`run_min_kernel(data_source="l1_multi")` → panel shape (1454, 30)、
data_version_hash 正确回传，冷启动跑通。但暴露一个**真实数据适配问题**（见 27.4）。

### 27.4 真实数据适配问题（§28 已修复）

真实数据下最小内核组合 Sharpe 曾为 NaN。根因：合成数据 30 资产同一天上市（首行仅 1
个 NaN），而真实 30 只股票上市日不同，`returns` 矩阵前 4 行几乎全 NaN（每资产首个
交易日 returns 为空，早期仅极少数资产有值），`MinimalKernel` 早期切片组合收益为
NaN。**该问题已在 §28 修复（组合层收益聚合改 `np.nansum`）。**

### 27.5 测试

新增 `tests/core/test_v512_cold_start.py`（5 项，含负向对照）：
- 默认 `data_source` 仍是合成（n_assets 由参数控制，不隐式探测 L1）
- 显式 `l1_multi` 但无 L1 数据 → 抛错（不静默回退）
- 六源落盘后 `l1_multi` 走真实多源加载（shape + data_version_hash 回传）
- 未知 data_source 抛错
- `DEFAULT_MULTI_SOURCE` 固定六源不可缩

### 27.6 测试基线

全量 **762 passed / 2 skipped / 0 failed**（v5.12 续前 757，新增 5 项冷启动测试，零回归）。

---

## §28 v5.12 续：组合层适配真实数据稀疏上市（修 Sharpe NaN）

> §27 冷启动切到真实数据后，暴露组合 Sharpe=NaN。本章定位并修复。

### 28.1 根因

真实 30 只股票**上市日不同**，`returns` 矩阵早期行几乎全 NaN（每资产首个交易日
returns 为空，早期仅极少数资产有值）。组合层两处收益聚合用 `.sum(axis=1)`：

```
gross = (pos_oos[:-1] * ret_oos[1:]).sum(axis=1)
```

早期空仓行 `pos=0`，但 `0 * NaN = NaN`，`.sum()` 把 NaN 传播到整条组合收益 →
`Sharpe=NaN`。这是合成数据时代隐藏的缺陷（合成数据 30 资产同日上市，首行仅 1 个
NaN，从不触发）。

### 28.2 修复（最小侵入，语义正确）

- `core/portfolio/portfolio_builder.py` 两处收益聚合 `.sum(axis=1)` → `np.nansum(axis=1)`：
  未上市资产（returns NaN）视为"不贡献收益"，空仓行收益=0 而非 NaN。
- `_sharpe` 改用 `np.nanmean`/`np.nanstd` + `np.isfinite` 防御，残留 NaN 时不返回 NaN。

关键语义：`np.nansum` 把「持仓 0 × 收益 NaN」当作跳过该资产，这正是"资产未上市
不该有持仓也不该贡献收益"的正确量化含义。

### 28.3 验证

- 真实数据：组合 Sharpe NaN → **1.106**（最大回撤 0.221、总收益 1.789），压力测试
  三档正常。
- 真实数据 OOS：panel (1454, 30) 切出 **15 个 OOS 批次**，`mean_net_sharpe=-0.536`
  （真实数据无合成信号，负夏普符合预期，因子需真正挖掘才有正收益）。

### 28.4 测试

新增 `tests/core/test_v512_sparse_listing.py`（2 项）：构造"不同资产不同上市日"的
稀疏 returns 面板，断言组合 Sharpe/收益序列无 NaN、早期空仓行收益为 0 而非 NaN 污染。

### 28.5 测试基线

全量 **764 passed / 2 skipped / 0 failed**（v5.12 续前 762，新增 2 项稀疏上市测试，零回归）。




---

## 29. 单表数据源收敛（v5.13）

### 29.1 设计决策（用户 2026-11-29）

1. 数据源数据来自外部，溯源责任在用户，不在项目；项目只认一张融合表。
2. 后续可能切换专业数据源，因此把六源交叉融合成单一数据，删掉其它表；
   此后增量也只往这张 fused 表追加。
3. 新增两个每日定时任务：拉当日增量、额度内尽量补 12 年历史。

### 29.2 实现

- `scripts/fuse_sources.py`：读六源 L1 → `MultiSourceAligner.align` → 落 `fused`
  单表。首次全量 `write_partitioned`，之后 `--incremental` 走
  `append_partitioned`（只写不存在的日期分区，旧分区不动）。
- `ParquetDataSource.append_partitioned`：逐分区判断是否已存在，跳过统计写
  进事件流（`n_skipped`），保证追加动作可审计。与 `write_partitioned` 的
  「分区级不可变、任一已存在即整体 raise」语义区分。
- `orchestration/data_loading.py`：`DEFAULT_MULTI_SOURCE` 改为
  `{"base": "fused", "aux": []}`，空 aux 时 `load_panel_multi_source` 等价
  读单张 fused 表；保留常量名以兼容旧调用。
- `scripts/fetch_incremental.py`：每日增量拉各源新数据 → 融合追加。
- `scripts/fetch_12y_history.py`：12 年断点续拉，各源 raw 缓存独立，
  失败/额度耗尽时已缓存数据不丢。

### 29.3 测试基线调整

修正 3 项过时测试断言：`test_default_multi_source_is_six` → 断言 fused 单源；
`test_l1_multi_loads_real_six_source` → setup 改落 fused 表；
`test_b3_l7_write_cycle_runs_with_panel` → 去掉对技能注册表加载事件的依赖
（读路径 best-effort，不是写周期成功的前置）。

---

## 30. 历史市值构造（v5.14）

### 30.1 问题与实证

FTShare 市值（`total_market_cap`，东财口径，单位元）最早只到 2020-01；
价量（腾讯）、估值/财报（baostock）已能补到 2014，唯独 `market_cap` 缺
2014~2019。实测可用的替代路径：

| 源 | 能力 | 深度 |
|---|---|---|
| 新浪财报 `CompanyFinanceService.getFinanceReport2022`（fzb） | 「实收资本(或股本)」 | 1998 起，104 期 |
| 腾讯 K 线 `adjust=''` | 不复权收盘价 | 2010 起 |

数值校验（股本 × 不复权 close vs FTShare market_cap）：50 组中 31 组误差
<0.01%；偏差来自两类静态口径差——每股面值非 1 元（601899=10）与 A+H 股
总股本口径（688981≈35.26）。用 2020~2026 重叠期反推系数后，10 只样本误差
全部归零。送转股窗口（如 2025-06 的 300502/300394）会出现较大偏差，但这是
PIT 只取「已披露报告期股本」的正确行为，不引入未来函数。

新浪资金流（`MoneyFlow.ssl_qsfx_lscjfb`）虽能拉到 2014-07，但同日对拍
`r0_net+r1_net` 与东财 f52 符号相反（120 对中 33 对方向相反），跨源口径
不等价，**不接入** `main_net_inflow`，避免因子序列混入不可比断点。

### 30.2 实现

- `scripts/build_market_cap.py`：
  - `--calibrate`：重叠期对拍标定每只股票的面值/口径系数，取多采样日中位数，
    存 `raw/market_cap_coefficients.json`（30/30 只标定成功）。
  - `--verify`：重叠期数值校验，输出误差分布与 PIT 时滞说明。
  - 默认：交易日网格从 raw 12y 缓存取（含 2014 起），PIT 股本 × 不复权价 ×
    系数构造早期市值，`append_partitioned` 追加到 `ftshare_valuation` 的
    不存在分区（不新建 source_id——对齐器只合并 aligned 中不存在的列）。
  - 纯函数 `pit_shares` / `calibrate_coefficient` / `build_market_cap_for_asset`
    接受注入 fetcher，测试无需联网。
- 接入 `fetch_12y_history.py`：`--kind all` 且非 fetch-only 时自动构造，
  系数缓存复用，失败不影响其它源。

### 30.3 落盘结果

`ftshare_valuation` 从 1,673 天扩到 **2,915 天（2014-12-01~2026-11-27）**，
本次追加 22,570 行 / 24 只 / 1,242 天；早期 market_cap 100% 非空，
pe/pb/ps 保持 NaN 不编造；2020 起原有 FTShare 数据未被破坏。
600519 早期市值从 2014 年 1,882 亿到 2019 年 1.49 万亿，与历史量级吻合。

### 30.4 测试与基线

新增 `tests/integration/test_build_market_cap.py`（16 项，含负向对照：
无 PIT 股本/无价格/空日期/非法系数均返回空表或 None）。
全量 **783 passed / 2 skipped / 0 failed**。

---

## §31 智兔单源最优方案（v6.2，2026-11-29）

### 31.1 背景与选型结论

在依次实测智兔数服、必盈、百度估值、TqSdk、pytdx 五类外部源后（调研报告分别在
`E:/work Buddy\{zhitu_research,biying_research,tqsdk_research,pytdx_research}\`），
确认**智兔免费证书是目前唯一同时满足「12 年深度 + PIT 披露日 + 官方市值对拍 1.0 +
等比复权无负价」的单源**，定为本轮最优方案：

- 替换腾讯价量线（qfq 等差复权在 600519/600036 等高分红老股 2014~2018 出负价；
  12 年 raw 缓存只补到 25/30）；
- 替换新浪股本 + 标定系数构造市值（智兔官方股本 × 不复权价 = 总市值，比值 1.000000）；
- 替换东财财报拉取链路（智兔 ratios 与东财 XSMLL/ROEJQ/TOTALOPERATEREVETZ 逐项一致，
  且带真实 plrq 披露日）。

不替换的部分：`main_net_inflow` 仍只认东财 f52（智兔口径 corr=0.61、中位比值 1.34、
有符号相反日，跨源不可比）；估值历史仍靠 baostock/百度 + 自建；
`dividend_yield`/`ev_ebitda`/`northbound_net_flow` 仍为永久缺字段。

### 31.2 实现

- `src/quant_swarm/core/data/zhitu_source.py`：`ZhituDataSource(DataSource)`，
  - `load_history(codes, years/start/end, adjust="fr")` → 契约长表：
    K 线 o/h/l/c + v(手×100→股) + a(成交额) + pc(前收) + sf(停牌)，
    returns 用复权 close 日环比；市值 = PIT 股本(zgb) × 不复权收盘价；
    换手率 = volume(股) / PIT 流通股本(ysltag)。
  - `load_fundamental_series()` → 带 `plrq` 披露日的 PIT 表：
    `announce_date = plrq`，roe/gross_margin/yoy_revenue_growth 由百分比 /100 转小数；
    同一披露日多期报告 `unique(keep="last", maintain_order=True)` 避免 join 行膨胀。
  - PIT 股本：bdrq(变动日) ≤ 交易日 且 plrq(披露日) ≤ 交易日才生效，绝不前视。
  - 额度错误 401/402/429 显式抛错，不静默降级（与 provider 纪律一致）。
  - fetcher 注入支持离线测试。
- `scripts/build_fused_zhitu.py`：智兔 raw 断点续拉 → 与 baostock 估值 / 东财 f52
  资金流 left join → 写 `fused_zhitu`（默认不破坏旧 `fused`）；
  `--promote` 才覆盖 fused，`--rebuild` 显式清理旧分区（分区级不可变红线）。

### 31.3 真实数据验证

600519 单只小样本端到端：智兔拉 2915 行（2014-12-01 ~ 2026-11-27，12 年），
融合后 2915 行 × 21 字段（与旧 fused 字段数一致，无行膨胀），
`market_cap` 全 2915 天非空，`roe/gross_margin` 在已披露日有值（2880/2915 天非空，
最新几日为空是财报未披露的正确 PIT 行为）。

### 31.4 测试与基线

新增 `tests/integration/test_zhitu_source.py`（13 项，含负向对照：无 PIT 股本 /
无不复权价不编造市值、复权价非正硬失败、非法复权口径/日期区间报错、
同披露日去重、额度错误不静默降级）。
全量 **796 passed / 2 skipped / 0 failed**。

---

## §32 fused 价格口径统一为 hfq（v6.3，2026-11-30）

### 32.1 决策依据

旧 fused 价格采用腾讯 qfq（**等差复权**，减法平移），在 600519/600036 等高分红老股
2014~2018 出现负价；12y 缓存采用 hfq（**等比复权**，乘法缩放），数学上永远为正。
实测二者比值在 6.39~7.19 间波动（非恒定常数），重叠期日收益率方向一致率 99.59%，
差异恰是 qfq 等差复权在除权除息日的失真点。结论：**hfq 更真实**（保留真实历史价格
起点、无负价、收益率口径正确），qfq 的"最新价好看"不足以抵消其数学缺陷。

### 32.2 统一规则

`scripts/unify_fused_hfq.py`：
- `open/high/low/close`：用 12y hfq 缓存；`returns` 从 hfq close 重算、
  `pre_close` = 前一日 hfq close，保证与价格口径自洽；
- `volume/amount`：12y 缓存的真实成交数据（未被复权改写，与旧 fused 完全一致）；
- `market_cap/pe/pb/ps`：从 `ftshare_valuation` 补（30 只 12 年，市值 100% 非空）；
- `turnover/财报 PIT/main_net_inflow`：旧 fused 重叠期补，早期无数据留 null 不编造；
- 硬校验：hfq 价格非正或 (date,asset) 重复则中止落盘；
- `--promote --rebuild` 才覆盖主表 `fused`（默认写 `fused_hfq`）。

### 32.3 结果

- 主表 fused：30 只 × 68,644 行，2014-12-01 ~ 2026-11-27（完整 12 年），
  零负价、市值 100% 非空、returns 每只首日 null（正确）。
- 全量 pytest **796 passed / 2 skipped / 0 failed**；
  主链路 `run_min_kernel`：50 测试全准入，Sharpe -0.677 / stress_50 -0.689 /
  stress_100 -0.700，组合产出正常。

---

## §33 字段口径修正三连（v6.4，2026-11-30）

按优先级修正字段口径准确性问题（对拍下游用途逐一验证）。

### 33.1 财报 PIT 补齐前 6 年（优先级①）

- 问题：fused 的 roe/gross_margin/yoy_revenue_growth 只来自旧 baostock（2020 起），
  2014~2021 全空，质量/成长因子 12 年面板只有 6 年有效。
- 修正：新增 `scripts/fetch_zhitu_fundamental.py`，用智兔 `/hs/fin/ratios/{code}.SH`
  一次拉全历史（600519 达 2007 起、85 期；30 只合计 1110 期、2014-12 起），
  带 plrq 真实披露日 + jqjzcsyl(加权ROE)/mlv(毛利率)/zyyrsrzz(营收增速)，
  口径与东财逐项一致（§31 已对拍）。写 `raw/zhitu_12y/fundamental/`。
- `unify_fused_hfq.py` 财报改从智兔 raw 读（稀疏点披露、不 ffill，符合 data_loading
  既定"低频字段不 ffill"纪律）。roe 有值 618→818 行（2015 起），前 6 年补 348 个
  披露点 / 26 只；yoy_revenue_growth 从几乎全空 → 818 行。

### 33.2 amount 成交额口径修正（优先级②）

- 问题：腾讯源 `_normalize_kline` 用 `volume/100 × 均价` 近似 amount，但 volume 已
  ×100 成「股」又 ÷100 退回「手」，且乘 hfq 复权价 → 比真实成交额小约 14.5 倍
  （600519 真实 58.49 亿 vs 错误 4.0 亿）。
- 修正：腾讯日线本就无成交额 → amount 置 null（不编造近似值，符合"宁缺毋滥"纪律）；
  `unify_fused_hfq.py` 的 amount 改从 baostock_valuation 真实成交额补（与智兔 `a`
  对拍一致，600519 = 58.49 亿）。前 6 年 amount 无真实来源留 null。
- 注：amount 下游零消费（特征库/回测/组合/成本层均不用），属字段准确性修正。

### 33.3 标注废弃无效字段（优先级③）

- 契约 `ev_ebitda`/`dividend_yield`/`northbound_net_flow` 永久无数据源 → description
  加【废弃】标记；对应因子 `dividend_yield_rank`/`northbound_flow_intensity` 永远 NaN。
- `features/library.py` 新增 `DEPRECATED_FEATURES = {dividend_yield_rank,
  northbound_flow_intensity}` 集合留痕，避免新策略误选。

### 33.4 测试

全量 pytest **796 passed / 2 skipped / 0 failed**（腾讯源 12 项、契约、特征库均零回归）。

---

## §34 扩池实测与增量 schema 修复（v6.5，2026-12-01）

背景：用户问"样本是不是太少"，实测确认 30 只横截面宽度是因子挖掘硬瓶颈
（IC 标准误 ≈ 1/√30 ≈ 0.18），决定先做零预算方案 C：扩池到 100 只验证。

### 34.1 增量融合 schema bug 修复（阻塞点）

- 根因：`scripts/fetch_incremental.py:125` 财报季频增量传 `pl.DataFrame()`（无 schema），
  `MultiSourceAligner` 按 `aux_df.columns` 决定 join 列 → 5 个财报列整列丢失，
  追加进 fused 后与主表 21 列契约不一致（`load_parquet` 直接 `ColumnNotFound`）。
- 修复：新增 `_FUNDAMENTAL_SCHEMA` + `_empty_fundamental()`，传"列在、值为空"的
  带 schema 空表（稀疏不 ffill，符合 PIT 纪律）。
- 已落盘修补：2026-11-30 / 2026-12-01 两个 16 列分区补齐 5 个 null 财报列，
  30 行数据与 dtype 不变（源表这两天无财报分区，补 null 不编造）。
- 可失败断言：`tests/integration/test_incremental_fused_schema.py`（3 项，含负向对照
  确认"无 schema 空表确实丢列"、已落盘分区 21 列契约）。

### 34.2 扩池 100 只实测（方案 C）

- 标的来源：保留原 30 只 + 中证 500 成分等间隔抽 70 只（baostock
  `query_zz500_stocks()`，排除已在池内），57 SH / 43 SZ，清单落盘
  `D:/quant_data/universe_100.txt`，避免手工拍脑袋。
- 拉取：`fetch_12y_history.py`（价量/估值/财报/资金流四源）+ `fetch_zhitu_fundamental.py`
  （智兔财报 PIT）。四源新增 70/70 全成功、智兔 69/70（301301.SZ 503 失败）。
- 主表重建：`unify_fused_hfq.py --promote --rebuild`，fused = **100 只 × 236,284 行 ×
  21 列**（原 30 只 × 68,704 行），2014-12-01~2026-12-01，零负价、无重复键。
- 关键改动：`unify_fused_hfq.py` 估值/成交额改优先读 `raw/*_12y`（覆盖 100 只），
  L1 分区表（30 只）仅作后备；市值 `market_cap` 仍只从 L1 `ftshare_valuation` 读，
  新增 70 只无标定系数 → 市值 71% 空。

### 34.3 对照结果（关键：扩池反而降 Sharpe）

同数据口径干净对照（100 只面板内切出原 30 只，排除数据质量差异）：

| 口径 | Sharpe | 最大回撤 | 总收益 | 准入 |
|---|---|---|---|---|
| 30 只（100 面板内） | **0.760** | 0.246 | 2.659 | 50/50 |
| 100 只 | **0.686** | 0.391 | 3.467 | 50/50 |

- 基线复现值修正：v6.4 文档记的 -0.677 是旧数据；字段口径修正后当前 30 只
  真实数据基线 = **Sharpe 0.707**（stress_50 0.703 / stress_100 0.699）。
- 结论：**扩池到 100 只 Sharpe 下降 9.7%、回撤上升 59%**。根因不是"截面宽度无效"，
  是新增 70 只 `market_cap` 0% / `main_net_inflow` 0%（原 30 只分别 100% / 29.6%），
  价值类因子在 70% 标的失效 → 组合选股质量下降。
- 下一步（未做）：给新增 70 只补市值标定系数（`build_market_cap.py` 需新浪股本 ×
  重叠期标定）与资金流源，再重跑对照；否则应保持 30 只主表。
- 存储：100 只实验表保留在 `D:/quant_data/parquet/fused_100_exp`（2917 分区）；
  主表 `fused` 已恢复为 30 只（从修好 schema 的备份还原），不盲目扩池。

### 34.4 测试

全量 pytest **799 passed / 2 skipped / 0 failed**（新增 schema 契约 3 项；
2 skip 为可选 lightgbm 未安装）。

### 34.5 增量新交易日覆盖度修复（v6.5，2026-12-02）

- 根因：`TencentDataSource.load_history` 的多日区间查询在收盘后可能只对少数
  标的返回最新交易日行情（12-01 实测 3/30，12-02 试运行 11/30），而
  `append_partitioned` 只写不存在分区 → 残缺分区会把当日永久锁死，必须人工修复。
- 修复：`fetch_incremental.refetch_new_days()` 对 fused 尚未覆盖的每个交易日
  用 `start=end` 单日精确区间重拉腾讯价量（12-02 实测 30/30、close/volume 零空），
  单日结果更差时回退多日结果；落盘前按池大小 90% 做覆盖率断言，不足即拒绝写入。
- 可失败断言：`tests/integration/test_incremental_coverage.py`（3 项：单日替换 /
  负向对照拒写 / 单日更差时回退）。
- 当日落盘：fused 新增 2026-12-02 共 30 行 × 21 列，close / volume /
  main_net_inflow / market_cap / PE / PB / turnover / amount 全为 0 空；
  分区 2917→2918，总行 68,704→68,734。
- 全量 pytest **802 passed / 2 skipped / 0 failed**（新增覆盖度 3 项）。

---

## §35 多 provider 运维三件套（v6.6，2026-12-02）

背景：评估多 provider 架构时确认「正确性/可审计性已领先业界（冻结路由 +
显式拒绝 fallback + 血统追踪），但运维三件套缺最后一公里」。三件落地：

### 35.1 密钥与凭据管理（轻量补强）

- `.gitignore` 新增 `.env`/`.env.*`（保留 `!.env.example`）——此前 `.env`
  未被忽略，有泄密风险。
- 修复 `config.py` qwen 的 `api_key_env` 不一致：`QWEN_API_KEY` →
  `DASHSCOPE_API_KEY`（对齐 `.env` 实际键名；原键名会导致 qwen 路由拿不到 key）。
- 新增 `.env.example` 模板（无真实密钥，含三 provider 键名与用法注释）。
- 新增 `check_api_keys()` / `missing_api_keys()`：启动期显式检查，缺哪个
  key 一目了然，避免跑到一半才抛 ValueError。

### 35.2 成本追踪熔断（`core/llm/cost_tracker.py`）

- 新增 `CostTracker`：按 provider 定价表 `PRICING`（公开口径、可配置）把
  usage token 折成金额（元，汇率 7.0 可覆盖），累计每日成本，超预算抛
  `CostBudgetExceeded` 并写 `cost_budget_exceeded` 事件（显式拒绝，不静默）。
- 跨自然日自动清零；`summary()` 提供 {provider: {calls, cost_cny}} 聚合视图。
- 接入 `AuditedLLMClient`：成功调用后 `record()` 累计；金额只作运维观测，
  **不进指纹、不进 N 口径、不参与评分分段**（避免把价格波动误读成信号）。
- 纪律：未知 provider 视为零价（观测降级，不阻塞调用）。

### 35.3 同 provider 瞬态重试（复用既有 RetryPolicy）

- 项目 v5.2 已定义 `RetryPolicy`（429/5xx/超时/连接错误重试，4xx 永不重试，
  指数退避 + 抖动），但**从未接入内核调用路径**。
- 本次接入：`AuditedLLMClient` 新增 `retry_policy` 参数（默认
  `max_attempts=0` = 不重试，保持「内核零隐式重试」默认），`_call_with_retry`
  复用 `RetryPolicy.decide()`，每次重试写 `llm_call_retried` 事件留痕。
- **不引入静默 fallback**：重试仅限同一 provider；降级切换仍由上层显式决策
  （带审批号），与 v6.0 血统纪律一致。

### 35.4 测试

- `test_cost_tracker.py`（9 项：金额公式/输入输出区分/累计聚合/预算熔断/
  跨天清零/未知 provider 零价/密钥键名检查）。
- `test_transient_retry.py`（5 项：瞬态重试后成功/4xx 不重试/重试耗尽/
  零重试默认/成本记录接入）。
- 全量 pytest **816 passed / 2 skipped / 0 failed**（新增 14 项；2 skip 为
  可选 lightgbm 未安装）。

## §36 模型名 .env 覆盖机制（v6.7，2026-12-03）

背景：v6.6 落地运维三件套后，模型名仍硬编码在 `config.py` 的 `pinned_model`
里，换模型要改代码。业界范式是「模型名可配置化」（不改代码切模型、灰度
新旧模型）。但本项目有更强的可重算性约束：模型名一旦可外部改，指纹与血统
必须同步记录实际生效值，否则「同指纹可复用」会吞掉换脑漂移。

### 36.1 设计

- `ProviderConfig` 新增 `model_env` 字段（每 provider 一个环境变量：
  `OPENAI_MODEL` / `DEEPSEEK_MODEL` / `QWEN_MODEL`），新增 `effective_model()`：
  优先取 `model_env` 覆盖值（去空白、空值忽略），缺省回落 `pinned_model`。
- `pinned_model` 语义从「冻结值」扩展为「默认值」：仍是代码内的安全兜底，
  但可被 env 显式覆盖。
- 所有真正发往 API 及进入指纹/血统的位置，统一改用 `effective_model()`：
  `adapter.py` 的请求体 `model`、`audited_client.py` 的指纹计算、缓存 served
  查询、血统 `observe`、`eval_anchor` 回退。调用前解析一次 `effective_model`，
  全链路用同一值，杜绝「指纹用了覆盖值、发 API 用了默认值」的分裂。

### 36.2 可重算性保证（关键）

- 覆盖后的模型名作为 `requested_model` 进入指纹（`RequestFingerprint.compute`
  的 `model` 参数）与血统 key（`ModelConfigRegistry` 按 `(provider,
  requested_model)` 追踪）。
- 因此「换模型」天然切到新的 `eval_anchor`（锚点含 `@requested_model@`），
  评分序列自动分段，不会与旧模型的评分误判同段。
- 与「服务端静默升级」区分：换模型名是**显式换脑**，是新的 `(provider,
  requested_model)` key，冷启动不写 `model_config_changed`；而服务端在同一
  requested_model 下静默改版本，才触发 `model_config_changed` 切段。两条路径
  都保证评分序列无解释漂移。

### 36.3 测试

- `test_model_override.py`（8 项）：未覆盖回落 pinned / env 覆盖生效 / 空白
  覆盖忽略 / 无 model_env 忽略 / 三 provider 均声明 model_env / 覆盖改指纹 /
  覆盖切 eval_anchor 段 / 覆盖值贯通到桩后端 served_model。
- 全量 pytest **824 passed / 2 skipped / 0 failed**（新增 8 项；2 skip 为
  可选 lightgbm 未安装）。

## §37 Provider 健康门控：冷启动探活 + 运行期暂停态（v6.8，2026-12-03）

背景：评审确认「画像→provider 不设备用 / fallback 是对的」（评分序列必须在
同一 provider+版本上可比，自动降级会污染统计）。但由此产生一个运维缺口：
provider 不可用时不能只是让整批任务反复失败或静默空转。用户明确要求——
**冷启动检查 + 运行期检查，provider 不可用就暂停、提示用户、等用户解决**。

### 37.1 设计

- 新增 `core/llm/provider_health.py`，两个正交能力：
  1. **冷启动连通探活** `probe_provider[_async]`：key 有值 ≠ key 可用，故发
     `max_tokens=1` 极小请求验证 key + 端点 + 模型三者真实连通。复用
     `effective_model()`（v6.7），探活模型与真实调用一致。不重试——要的是
     「现在能不能通」的即时信号，而非重试掩盖。
  2. **运行期暂停态** `ProviderHealthGate`：`pause(provider, reason)` 后，
     后续调用被显式拒绝；`resume(provider)` 恢复。**不自动恢复、不 fallback**，
     必须等用户解决。暂停/恢复写 `provider_paused` / `provider_resumed` 事件。

- 接入 `AuditedLLMClient`：构造新增 `health_gate` 参数（默认用 event_log 构造）；
  `complete()` 入口在 provider 校验后、指纹计算前加守卫——暂停则写
  `provider_call_blocked_paused` 事件并返回 `LLMResponse(ok=False, error=提示)`，
  不发起真实调用、不空转。

### 37.2 与 CircuitBreaker 的分工（不重叠）

- `CircuitBreaker`：短时故障的**自动化快速失败**（连续失败→打开→超时试探
  恢复），针对瞬时抖动。
- `ProviderHealthGate`：**人工介入的暂停/恢复**，针对「需要人处理」的持续
  不可用（key 失效、欠费、服务长时间宕机）。两者可叠加，语义不冲突。

### 37.3 测试

- `test_provider_health.py`（8 项）：门控默认不暂停 / 暂停阻塞+恢复 / resume
  幂等 / 探活成功（含 body 用 effective_model + 1-token + 鉴权头）/ 探活 401 /
  探活同步门面归一 not-ok / 客户端拦截暂停 provider（不发起调用）/ 未暂停正常调用。
- 全量 pytest **832 passed / 2 skipped / 0 failed**（新增 8 项；2 skip 为
  可选 lightgbm 未安装）。

## §38 裁判血统：阈值版本 / 切段 / 审批（v6.9，2026-12-03）

背景：排查确认「裁判层有冻结 + 哈希，但缺版本 + 切段 + 审批」。关键发现：

- `ConfigVersionManager` 是**死代码 + 纸面纪律**——`register_initial` /
  `register_update` 从未被生产链路调用，只有测试手动调用过；`docs/data_contract.md`
  写了「契约修改必须 register_update」的纪律，但没有对应接线。
- 真正在跑的是 `ThresholdCommitter`（「一 commit 定终身、禁止二次 commit」），
  它只有冻结、没有版本演进，更没有切段和审批。
- 裁判决策事件（`gate_decision`）不带阈值版本，评分判定无法反推「用哪一版判据」。

裁判是系统正确性锚点，不可进化，但「不可进化」≠「永远不变」；人显式改判据
时必须像 provider 血统一样留痕、切段、审批，否则旧评分与新评分会被误判同段。

### 38.1 设计

- 新增 `core/judge_lineage.py`，对齐 `core/llm/model_lineage.py` 三件套：
  1. `JudgeLineage`：观测 `FrozenThresholds.content_hash()`，变化即段号 +1、
     派生新 `judge_anchor`、写 `judge_config_changed` 事件（冷启动记为 seg1）。
  2. `JudgeScorePoint` / `judge_segment_scores` / `assert_same_judge_segment` /
     `assert_judge_series_same_segment`：评分序列按 `judge_anchor` 切段，跨段比较硬拒绝。
  3. `audit_judge_change`：阈值变更必须带 `reason + approval_ref`，否则抛
     `UnapprovedJudgeChangeError`（对齐 `audit_provider_switch`）。
- 接入 `VaGGate._emit_decision`：每次决策把 `judge_hash` / `judge_anchor` /
  `judge_segment` 写进 `gate_decision` / `vag_decision` 事件，评分判定可追溯判据版本。
- 接入 `orchestrator._l0_freeze_and_invariants`：冷启动时 `ConfigVersionManager.
  register_initial`（invariant_core / thresholds / kernel 三类），把死代码激活；
  后续任何配置变更需走 `register_update` 留痕。

### 38.2 测试

- `test_judge_lineage.py`（10 项）：冷启动不变更 / 同阈值不变更 / 变更切段 /
  切段分组 / 跨段比较拒绝 / 同段比较放行 / 混合序列拒绝 / 无审批拒绝 / 有审批通过 /
  无实质变化 noop。
- 全量 pytest **842 passed / 2 skipped / 0 failed**（新增 10 项；2 skip 为
  可选 lightgbm 未安装）。


## §39 画像级 provider 覆盖（v6.10，2026-12-03）

### 39.1 背景与结论

「Agent 用哪个 provider 是写死还是用户定义更好」的架构判断题。结论是**折中，
而非二选一**：

- 不做「用户在 .env 里随意改角色映射」——那会破坏可重算性的核心承诺。
- 做「画像 → provider 可由用户经 .env 定义，但每次变更都是带哈希、带切段
  的显式部署决策」。

### 39.2 设计

- `.env` 只暴露 `REASONING_PROVIDER` / `DIVERSE_PROVIDER` / `CHEAP_PROVIDER`
  三个键，覆盖**画像 → provider** 这一层；**角色 → 画像**仍写死
  （`ROLE_PROFILE`，方法论层，不让用户动）。
- 新增 `effective_profile_mapping(mapping=None)`：
  - 显式传入 `mapping`（部署期整体注入）→ 直接用，**不叠加 .env**；
  - 否则以冻结 `PROFILE_PROVIDER` 为底，叠加 `.env` 覆盖（空白忽略）；
  - 未设置 → 回落冻结值。
- `resolve_provider` / `validate_routing_table` / `routing_table_hash` 默认
  都改走 `effective_profile_mapping`，保证三处语义一致。
- **可重算性保证（关键）**：覆盖后的 mapping 进 `routing_table_hash` → 进
  任务快照 → 切换即切新评分段。旧 provider 评分与新 provider 评分不会混在
  同段比较（与 v6.7 模型名覆盖同一套血统思想，只是作用在路由表层）。
- **安全边界**：覆盖值必须是已声明的 provider，否则 `validate_routing_table`
  启动期硬失败（`RoutingViolationError`），不会静默指向未知端点。

### 39.3 测试

- `test_profile_provider_override.py`（9 项）：env 覆盖改 provider 但角色画像
  不变 / 同画像多角色一起切 / 缺省回落冻结 / 空白忽略 / 覆盖进哈希 / 切换切段 /
  非法 provider 拒绝 / 显式 mapping 优先于 env / 角色画像不可被 env 改。
- 全量 pytest **851 passed / 2 skipped / 0 failed**（新增 9 项；2 skip 为
  可选 lightgbm 未安装）。


## §40 异构 LLM 校验器归位：语义探针（v6.11，2026-12-03）

### 40.1 背景与矛盾诊断

排查确认 `FactorGate` 的 `HeterogeneousValidator`（`role="validator"`）用 LLM
做校验、且有一票否决权，与「裁判无 provider、不可进化」纪律存在张力。矛盾
的根源是**同名两义**：

- `role_taxonomy` 里的 `validator = INVARIANT_REFEREE`，指的是
  `core.invariant.referee_panel` 的**确定性裁判**（查 `__import__`/`eval`/`exec`
  等禁用执行入口，纯规则，不走 LLM）——这是对的，保留。
- 但 `HeterogeneousValidator`（LLM 校验器）也用了 `role="validator"`，导致它
  被错误归类为裁判，而它实际走 LLM。

推论：生产路径（`enforce_role_routing=True`）下，`HeterogeneousValidator` 传
`role="validator"` 会命中 `NonLLMRoleError` 被拒——一个潜伏未爆发的 bug。

### 40.2 业界范式（决定归位方向）

- 论文《Propose, Don't Judge: An Anytime-Valid Referee for LLM Agents That Mine
  Investment Factors》：Agent 可提议，但必须由冻结统计裁判裁决；冻结裁判比
  漏风裁判少准入 5-11 倍低于阈值的因子。
- 微软《Measuring Quality with LLM Judges》白皮书：LLM 只产出「结构化、带证据
  的观察」，最终分数在模型外由显式、版本化规则算出；直接让 LLM 给分是脆弱设计。
- CogniSwitch：当裁判与被告架构相同，就是自己给自己打分，这是架构问题。

三方独立收敛到同一结论：**LLM 可以提议、质疑、产证据，但不能当 final gate**。

### 40.3 归位方案（方案 A + 微软旁路证据做法）

- `HeterogeneousValidator` 改名 `semantic_probe`、归类 `LLM_AGENT`（与裁判
  `validator` 彻底解耦）；`role_taxonomy` 新增 `semantic_probe` 映射，`validator`
  的裁判语义保留不动。
- `FactorGate.validate` 去掉 `if not verdict.llm_pass` 的一票否决：LLM 校验结论
  只作**旁路证据**，不驱动 gate。
- 旁路证据落事件流：`semantic_probe_verdict`（无论 pass/fail 都记录）、
  `semantic_probe_error`（探针异常时）。
- 最终 gate 由 `facts.py` 确定性校验（数据可观测性/经济先验/机制对齐）+ 因果
  隔离 + 符号方向一致性决定。
- `config.py` 的 `AGENT_CAPABILITIES` / `HETEROGENEITY_REQUIRED` 同步把
  `validator` 改为 `semantic_probe`；`StubLLMClient` 兼容 `semantic_probe` 与
  `validator` 两种 role。

### 40.4 命名彻底重命名（收尾）

为彻底消除与裁判 `validator` 的撞名歧义，将整个模块做物理重命名：

- 文件 `main_tier/l1_favor/validator.py` → `semantic_probe.py`；
- 类 `HeterogeneousValidator` → `SemanticProbe`；结果 `ValidatorVerdict` →
  `SemanticProbeVerdict`；schema `VALIDATOR_SCHEMA` → `SEMANTIC_PROBE_SCHEMA`；
- `FactorGate.__init__` 参数 `validator_llm` → `semantic_probe_llm`、属性
  `self.validator` → `self.semantic_probe`；`FavorResult.validator_verdict` →
  `semantic_probe_verdict`；`FavorLayer` 参数同步；
- `codegen.py` 注释「与 L1 validator 异构」→「与 L1 semantic_probe 异构」。

裁判 `validator`（`core.invariant.referee_panel` 的确定性裁判）**全程保留不动**。

### 40.5 测试

- `test_semantic_probe_reposition.py`（7 项）：semantic_probe 归类 LLM_AGENT 且
  有 provider / validator 仍裁判 / role 改 semantic_probe / llm_pass=False 不阻断
  gate / 旁路证据落事件 / 探针异常不阻断 / facts 仍是最终 gate。
- 全量 pytest **858 passed / 2 skipped / 0 failed**（新增 7 项；2 skip 为
  可选 lightgbm 未安装）。

## §41 画像二元定制：provider + model（v6.12，2026-12-03）

### 41.1 背景与动机

用户提出「画像二元定制更好一点，provider + model」。此前已有两套分开的定制：

- v6.7 模型名覆盖：model 按 **provider** 维度覆盖（`DEEPSEEK_MODEL` 等）。
- v6.10 画像级 provider 覆盖：provider 按 **画像** 维度覆盖
  （`REASONING_PROVIDER` 等）。

两者的粒度不一致，导致一个死穴：**model 只能按 provider 覆盖，无法表达「同
provider 不同画像用不同 model」**。例如 reasoning 画像想用 `deepseek-reasoner`
（强推理）、cheap 画像想用 `deepseek-chat`（省钱），二者同 provider 却需要不同
model——v6.7 机制做不到（deepseek 只有一个 model 槽）。

### 41.2 方案取舍（A/B/C 三维对比）

- **A（轻）**：画像层只加 model（`REASONING_MODEL` 等），provider 仍走 v6.10。
  可重算性与向后兼容都好，但对外仍是「两层六变量」，心智上要横跳。
- **B（真二元单变量）**：`REASONING=deepseek:deepseek-reasoner` 单字符串。
  最直观，但三个硬伤：字符串解析脆弱（冒号/空值/拼错）、破坏 v6.7/v6.10 已
  落地机制（双份真相）、把 provider+model 焊死损失变更归因粒度。
- **C（结构化二元）**：对外「画像 = provider + model」二元语义，对内两个 env
  变量（`REASONING_PROVIDER` + `REASONING_MODEL`），代码合成
  `ProfileBinding(provider, model)`。规避字符串解析，model 合法性由 provider
  层 `pinned_model` 兜底，非法组合在合成点集中校验。

**选 C**：三个硬维度（可重算切段/非法组合校验/向后兼容）上 A=C>B，而 C 的
对外心智模型最贴近「二元定制」诉求，且实现成本与 A 相当。

### 41.3 实现

- `routing.py`：
  - 新增 `PROFILE_MODEL_ENV`（reasoning/diverse/cheap 三个画像的 model env 键）；
  - 新增 `effective_profile_model(models=None)`：返回「画像 → model」映射，
    未覆盖的画像不出现（缺省交 provider 层兜底）；
  - `RoutingDecision` 新增 `model` 字段（空串 = 缺省）；
  - `resolve_provider` 返回带 model 的决策（`decision.model`）；
  - `routing_table_hash` 把画像级 model 也纳入哈希（换 model 即切段）。
- `audited_client.py`：
  - 构造函数新增 `routing_models` 参数，`complete`/`complete_sync` 传给
    `resolve_provider`；
  - `effective_model` 优先取 `decision.model`（画像级），缺省回落
    `cfg.effective_model()`（provider 层兜底）。全链路（指纹/血统/缓存/发 API）
    统一。
- 职责分层：`routing.py` 只做「画像 → (provider, model)」映射解析；model 的
  合法性由 provider 层 `pinned_model` 天然保证（画像层只覆盖，不新增非法组合
  校验面）。

### 41.4 测试

- `test_profile_model_override.py`（10 项）：画像级 model 覆盖 / 缺省空串 /
  同 provider 不同画像不同 model（核心）/ 进哈希切段 / 显式 models 优先 /
  空白忽略 / 不改角色画像 / env 键定义 / 画像级 model 贯通内核桩后端。
- 全量 pytest **868 passed / 2 skipped / 0 failed**（新增 10 项；2 skip 为
  可选 lightgbm 未安装）。

## §42 滚动别名漂移治理：服务端 name 对账（v6.13，2026-12-03）

### 42.1 背景与动机

用户发现：`deepseek-flash` 是**滚动别名**，请求名不变、底层模型随官方升级静默
变化（V4-Flash → V4.1-Flash → V4.1-Flash-1017，五周内换两次），且响应里的
`served_model` 也原样返回别名 `deepseek-flash`——导致既有的
`ModelConfigRegistry.observe()`（靠 served_model 变化探测换脑）**完全失效**：
厂商静默换脑时，`prev == served` 恒成立，不写 `model_config_changed`、不切段，
新旧模型的评分混在同一 `eval_anchor` 段内比较，评分序列被静默污染。

实测证据（2026-12-03）：

- DeepSeek `/models` 接口只返回两个合法 id：`deepseek-flash` 与 `deepseek-v4-pro`，
  且 `name` 字段返回 `DeepSeek-V4.1-Flash`（**未更新到 1017 检查点**）。
- 请求 `DeepSeek-V4.1-Flash-1017` 直接 400 拒绝（"supported API model names are
  deepseek-flash, deepseek-v4-pro"）——**DeepSeek 不提供可钉死的固定版本 id**，
  带版本号的名称只是 release-note 标签，不能作 model 参数。
- 对比：OpenAI（`gpt-4o-2024-11-20`）、Anthropic（`claude-sonnet-4-20250514`）、
  Google（`gemini-2.5-pro-preview-03-25`）都提供可钉死的固定日期 id；DeepSeek
  是「只暴露滚动别名」的少数派，这是其商业化取舍。

### 42.2 认识论决策（用户拍板）

用户判断：**大版本之间的漂移是可接受的**。理由：① 项目有多 agent + 多方面条件
约束，最终 gate 是确定性裁判（`facts.py` + 统计门 + 回测），LLM 只在提议层，漂移
不伤裁判标准；② 人类自己读同一文档也做不到逐次一致，项目本就在模仿人类逻辑，
其规则性已远高于量化专家。

因此方案 C 的语义从「硬拒绝漂移」降级为「**给漂移记账**」：

- **大版本漂移**（V4.0→V4.1）能被 `/models` 的 `name` 字段自动探测 → 写
  `model_config_changed` + 切段，但**不阻断流程**（不硬拒绝跨段比较）；
- **检查点级漂移**（V4.1→V4.1-1017）任何 API 字段都探测不到 → 属已知盲区，
  接受其发生在同段内，由裁判层兜底。

### 42.3 实现

- `config.py`：`ProviderConfig` 新增 `rolling_alias: bool = False` 标记；三 provider
  声明——openai 固定 id（`gpt-4o-2024-xx`）置 False，deepseek（`deepseek-chat`）
  与 qwen（`qwen-plus`）为滚动别名置 True。
- `model_lineage.py`：`ModelConfigRegistry` 新增独立于 `observe()` 的
  `observe_serve_name()` / `segment_serve_name()` / `serve_name()` /
  `eval_anchor_serve_name()`。信号源是 `/models` 的 `name` 字段（大版本号），
  变更写 `model_config_changed`（`source="serve_name"`，与 served_model 对账的
  `source="served_model"` 区分），段号 +1、派生新 anchor。空 name 不伪造漂移。
- `adapter.py`：`OpenAICompatibleAdapter` 新增 `list_models()`，拉 `/models` 返回
  `{model_id: display_name}`；失败返回空 dict。
- `audited_client.py`：新增 `probe_serve_names()` / `probe_serve_names_sync()`，
  只对 `rolling_alias=True` 的 provider 拉 `/models` 并对账；固定 id provider 直接
  返回空。**不进 complete() 热路径**（避免每次调用多一次 HTTP），由冷启动 /
  ProviderHealthGate 显式调用。

### 42.4 测试

- `test_rolling_alias_drift.py`（9 项）：rolling_alias 标记识别 / name 变化切段 /
  name 不变不切（负向对照）/ serve_name 与 served_model 信号独立 / 检查点级漂移
  盲区固化 / 不同 requested_model 隔离 / probe 跳过固定 id provider / probe 对账
  滚动别名 / probe 探测漂移切段。
- 全量 pytest **877 passed / 2 skipped / 0 failed**（868 + 9，零回归）。

### 42.5 残余风险与边界

- **已知盲区**：检查点级漂移（如 V4.1→V4.1-1017）时 `/models` 的 `name` 字段也
  不更新（DeepSeek 实测 name 仍返回 `DeepSeek-V4.1-Flash`），`observe_serve_name`
  探测不到。这不是代码 bug，而是厂商不暴露精确版本的客观限制，由裁判层兜底。
- **更强出路**：需要绝对可比时，diverse/reasoning 画像应优先选能钉死固定版本的
  provider（OpenAI/Anthropic 固定日期 id）；方案 C 是「留在滚动别名厂商上的次优解」。
- **附带发现**：`.env` 当前 `DIVERSE_MODEL=DeepSeek-V4.1-Flash-1017` 是非法模型名
  （DeepSeek API 400 拒绝），需改为 `deepseek-flash` 或 `deepseek-v4-pro`；config.py
  的 `pinned_model="deepseek-chat"` 已被官方弃用，`/models` 已不返回它。

---

## §43 Docker 沙箱隔离落地：从桩到真实容器执行（v6.14，2026-12-03）

### 43.1 背景与动机（全局回顾第 1 项）

全局回顾发现一个安全隐患：项目宣称「三层防护」（DSL 三层检查 → 受限环境 →
受限执行），但生产主链路 `orchestrator._compute_metrics` 实际用 `FactorEvaluator.evaluate`
→ **主进程内 `eval(code, env, {})`**，唯一防护是空 builtins + AST 白名单。而宣称的
「子进程/Docker 隔离」两层：

1. `DockerExecutor.execute()` 是 `raise NotImplementedError` 纯桩（死代码）；
2. `SandboxLayer.execute()` 从未被 orchestrator 调用；
3. `SubprocessExecutor._build_wrapper` 有两个缺陷：eval 后只 `print("EXEC_OK")`
   **丢弃结果**，且 `from core.executor.env import ...` 依赖 host 包、**不注入
   env_globals 数据**（panel 字段根本没进子进程）。

即：安全隔离是「纸面三层」，实际只有「AST 静态检查 + 进程内 eval」一层半。
用户拍板：**必须上 Docker 隔离**。

### 43.2 实现

- **`sandbox_runner.py`（新增，自包含求值脚本）**：容器/子进程共用的白名单求值载荷。
  不 import host 的 core.* 包（容器内只有 Python + numpy），独立实现 `ts_*`/`rank`/
  `zscore`/`clip` 白名单函数（与 `factor_eval`/`env` 实现一致）；空 builtins + 显式
  guard（`__import__`/`open`/`eval`/`exec`/`getattr`/`setattr` 全部拦截）；RLIMIT 资源
  限制；stdin JSON 协议（`{code, env}` → `{ok, result}`）。实测逃逸（`__import__`/`open`）
  均被拦截，合法 `ts_mean` 结果与进程内 eval **完全一致**（`np.allclose` 通过）。
- **`DockerExecutor`（从桩实现为真实）**：`_build_docker_command` 构造 `docker run
  --rm --runtime=runsc --cpus --memory --memory-swap --network=none --cap-drop=ALL
  --security-opt=no-new-privileges --pids-limit=128 --read-only --tmpfs /tmp:noexec
  -v work:/sandbox:ro -w /sandbox <image> python sandbox_runner.py`；`execute` 前置
  `_docker_available()` 探活，daemon 不可用返回失败 `ExecutorResult`（显式失败，
  不静默降级、不抛 NotImplementedError）；把 numpy 数组序列化进 `input.json` 只读
  挂载，捕获 stdout JSON 解析出 `return_value`。
- **`SubprocessExecutor`（重构复用 sandbox_runner）**：废弃旧 wrapper，改为子进程跑
  同一个 `sandbox_runner.py`，修复「丢弃结果」「依赖 host 包」「不注入数据」三缺陷，
  与 Docker 路径求值逻辑完全一致、结果可互相印证。
- **`FactorEvaluator`（支持 executor 注入）**：`__init__(panel, executor=None)`；
  `evaluate()` 注入 executor 时走 `_evaluate_isolated`（`RestrictedEnv.build_globals`
  → `executor.execute` → 取 `return_value`），否则进程内 eval（保留测试/降级路径）。
- **`SandboxLayer`（env opt-in docker）**：`executor_mode` 缺省从环境变量
  `SANDBOX_EXECUTOR_MODE` 读取（默认 subprocess 向后兼容；设为 docker 启用容器隔离）。
- **主链路接入**：`orchestrator._compute_metrics(expr, panel, executor=sandbox.executor)`
  把因子求值从进程内 eval 切到隔离执行；关键安全语义——**隔离执行失败是「硬失败」**，
  `except` 分支在 `executor is not None` 时 `raise`（不降级为零矩阵），避免「沙箱不可用
  却假跑通」。
- **`Dockerfile`（新增）**：`python:3.11-slim` + numpy + 非 root 用户（uid 10001），
  最小镜像；构建 `docker build -t quant-sandbox:latest -f Dockerfile .`。

### 43.3 测试

- `test_executor.py`：`test_docker_executor_stub` 改写为验证命令构造（含 runsc/network
  none/cap-drop/read-only/no-new-privileges）+ daemon 不可用显式失败；新增
  `test_docker_executor_input_payload`（numpy 数组转列表、跳过函数对象与内建）。
- `test_l4_sandbox.py`：`test_sandbox_docker_stub` → `test_sandbox_docker_mode_no_daemon`
  （Docker 已实现，daemon 未运行显式失败）；新增 `test_sandbox_subprocess_returns_values`
  （subprocess 正确返回 (3,2) 因子值，不再是丢弃结果的桩）。
- 全量 pytest **879 passed / 2 skipped / 0 failed**（原 877 + 新增 2 项）。

### 43.4 边界与后续

- **未真机验证**：本机 Docker daemon + gVisor（runsc）未运行，容器内端到端求值尚未
  实跑；需在装有 Docker Desktop + runsc 的机器构建镜像后验证。命令构造、daemon 探测、
  subprocess 路径均已单测覆盖。
- **性能**：当前 `evaluate` 单因子单容器（每次 docker run 有 ~1-2s 冷启动），主链路
  逐因子求值会慢；后续优化方向是批量求值（一次容器内求值多个表达式，复用
  `evaluate_batch` + sandbox_runner 的多表达式协议）。

---

## §44 引擎层与隔离层正交解耦（v6.15，2026-12-03）

### 44.1 背景与动机

上轮评估引入「引擎 vs 隔离」两个正交维度后，发现 `DockerExecutor` 把两者**焊死**在
一个类里：`__init__(runtime="runsc")` 把隔离运行时写死为 gVisor，且默认即 runsc。
这带来三个问题：

1. **概念混淆**：Kiri（libracoder/kiri，Rust 轻量容器引擎，兼容 docker CLI/Compose/
   buildx，启动 ~2.5ms / 常驻 ~15MB）是「引擎」，gVisor（runsc）是「隔离运行时」，
   两者正交；原实现无法表达「引擎换 Kiri 但隔离保持 runc」这类组合。
2. **Windows 硬伤**：gVisor 是 Linux-only 的 OCI runtime，Windows + Docker Desktop
   无法注册 runsc（实测 `docker run --runtime=runsc` 报 "unknown or invalid runtime
   name: runsc"）。默认 runtime=runsc 意味着在 Windows 开发机上**生产路径必然硬失败**。
3. **死代码**：`_build_seccomp_profile()` 构造了 seccomp profile，但 `_build_docker_command`
   从未传 `--security-opt seccomp=...`，该方法是死代码；且 runsc 自带 seccomp 过滤，
   与 profile 语义重叠。

### 44.2 实现

- **`core/executor/engine.py`（新增）**：`EngineBackend` 枚举（DOCKER/KIRI/PODMAN）、
  `EngineConfig`（backend + bin），`cli_bin` 按后端推断 CLI 可执行名（Kiri 复用 docker
  CLI 语义，亦可用 `kiri` 原生命令）。
- **`core/executor/runtime.py`（新增）**：`SandboxRuntime` 枚举（RUNC/GVISOR/FIRECRACKER，
  隔离强度递进）、`RuntimeConfig`（runtime + require）、`docker_flag` 映射 `--runtime`
  参数值、`is_linux_only()` 判断平台约束。
- **`docker_executor.py`（重构）**：`__init__` 改为接受 `engine: EngineConfig` 与
  `runtime_config: RuntimeConfig`；默认隔离运行时从 runsc 改为 **runc**（Windows 可用）；
  新增 `engine_backend`/`sandbox_runtime` 属性 + `runtime` 向后兼容属性；删除死代码
  `_build_seccomp_profile()`；`_build_docker_command` 的 `--runtime` 由 `self.runtime`
  派生。**隔离失败=硬失败**语义不变。
- **`executor.py`（门面）**：`Executor.__init__` 透传 `engine`/`runtime_config` 到
  DockerExecutor。
- **`__init__.py`（导出）**：导出 `EngineBackend`/`EngineConfig`/`SandboxRuntime`/
  `RuntimeConfig`，向后兼容保留原有导出。

### 44.3 测试

- `test_executor.py`：`test_docker_executor_stub` 默认 runtime 断言改为 runc；新增
  `test_docker_executor_engine_runtime_decoupled`（Kiri 引擎 + runc、gVisor 隔离两路命令
  构造）、`test_docker_executor_runtime_backcompat`（直接传 runtime 字符串向后兼容）。
- 全量 pytest **881 passed / 2 skipped / 0 failed**（原 879 + 新增 2 项）。

### 44.4 边界与后续

- **引擎/隔离组合矩阵**：Windows 上仅 runc 可用（RUNC）；gVisor/Firecracker 需 WSL2
  内独立 Docker Engine 或 Linux 裸机。代码已支持任意组合，但真机强隔离验证仍待
  Linux 环境（`wsl.exe` 当前被沙箱黑名单拦截，需用户解封后推进）。
- **Firecracker 占位**：`SandboxRuntime.FIRECRACKER.docker_flag` 暂映射为 "runsc"，
  因 Firecracker 需 containerd 集成（`--runtime io.containerd.firecracker`），无直接
  docker `--runtime` 值；落地时需专门适配。

---

## §45 gVisor 真机验证 + DockerExecutor stdin bug 修复（v6.16，2026-12-03）

### 45.1 真机验证（WSL2 内独立 Docker Engine + runsc）

在用户解封 `wsl.exe` 后，于 WSL2 的 Ubuntu-22.04（内核 6.6.87.2）内完成了 gVisor
真机验证，完整链路：

1. **环境**：Ubuntu-22.04 装独立 Docker Engine 29.10.1（阿里云镜像源）+ gVisor
   runsc `release-20261130.0`（手动下载 `gvisor.tar.zstd`，arch 目录是 `x86_64` 而非
   `amd64`；WSL2 DNS 只返回 IPv6，用 `--resolve` 强制 IPv4）。
2. **runsc 注册**：`runsc install` 成功写入 `/etc/docker/daemon.json`，`docker info`
   的 Runtimes 出现 `"runsc":{"path":"/usr/local/bin/runsc"}`（对照 Docker Desktop 报
   "unknown runtime: runsc"）。
3. **WSL2 关键坑**：gVisor 默认 systrap 平台在 WSL2 报 "out of memory"（非物理内存
   不足，7.7GB 空闲），改用 `--platform=ptrace` 后正常（daemon.json 的 runtimeArgs）。
4. **三连验证全过**：
   - 验证 1（runsc 可用）：`docker run --runtime=runsc hello-world` 成功。
   - 验证 2（Sentry 真实拦截）：容器内 `/proc/version` 返回 `4.19.0-gvisor`，对照
     runc 返回宿主 `6.6.87.2-microsoft-standard-WSL2`——铁证 syscall 被 Sentry 拦截，
     未直通宿主内核。
   - 验证 3（沙箱端到端）：`sandbox_runner.py` 在 gVisor 容器内 `ts_mean(returns,3)`
     返回正确结果；`__import__('os').system(...)` 逃逸被拦截（`blocked builtin`）。

### 45.2 修复 DockerExecutor 的 stdin 传递 bug

真机验证暴露一个**真实 bug**：`DockerExecutor.execute()` 把 input.json 写进挂载目录，
但 `subprocess.run(cmd)` 未传 `input=`，且 `docker run` 无 `-i`，导致容器内
`sandbox_runner.py` 读 `sys.stdin` 得到空串 → `eval("")` 报 `SyntaxError`。即 v6.14
的 Docker 路径在真机上根本跑不通（单测只验证命令构造，未覆盖 stdin 传递）。

修复：
- `_build_docker_command` 加 `-i`（保持 stdin 打开）；
- `subprocess.run` 加 `input=json.dumps(payload)`（把 payload 从 stdin 传入容器）。

修复后真机验证 3 通过，与 subprocess 路径的 stdin 协议（`input=json.dumps(payload)`）
完全对齐。

### 45.3 测试

- `test_executor.py`：`test_docker_executor_stub` 增加 `-i` 标志断言。
- 全量 pytest **881 passed / 2 skipped / 0 failed**（零回归）。

---

## §46 主链路接入 gVisor 并真机跑通因子回测（v6.17，2026-12-03）

### 46.1 背景与动机

§45 已验证 gVisor(runsc) 在 WSL2 内可用，但主链路仍是 opt-in 且**只到 docker+runc
这一档**——`SandboxLayer` 读 `SANDBOX_EXECUTOR_MODE=docker` 启用容器隔离，但 `Executor`
构造 `DockerExecutor` 时未传 `runtime_config`，隔离运行时恒为默认 runc。即「已验证的
gVisor 强隔离」没有真正接进主链路的因子求值环节。

### 46.2 实现

- **`SandboxLayer`（main_tier/l4_sandbox/sandbox.py）**：
  - `__init__` 新增 `runtime_config`（`RuntimeConfig`）与 `engine` 参数，透传给
    `Executor` → `DockerExecutor`；
  - docker 模式且 `runtime_config` 缺省时，从 `SANDBOX_RUNTIME` 环境变量读取隔离
    运行时（缺省 runc）；新增 `_RUNTIME_ALIASES` 映射把友好名 `gvisor`/`runsc` →
    `SandboxRuntime.GVISOR`、`firecracker` → `FIRECRACKER`（枚举值是 OCI runtime 名，
    与用户习惯的 "gvisor" 不同）；非法值回退 runc（不抛异常）。

### 46.3 真机验证（WSL2 内，主链路端到端）

`scripts/verify_gvisor_mainline.py` 在 WSL2 内以
`SANDBOX_EXECUTOR_MODE=docker SANDBOX_RUNTIME=gvisor` 跑通：
1. 隔离运行时正确解析为 `runsc`（`docker --runtime=runsc`）；
2. 主链路 `SandboxLayer.execute("ts_mean(returns,20)", panel)` 返回正确 (60,8) 因子
   矩阵，与进程内 eval 结果逐元素一致；
3. 逃逸 `__import__('os').system(...)` 被 DSL 层拦截；
4. **铁证**：容器内 `/proc/version` 返回 `Linux version 4.19.0-gvisor`，证明因子求值
   真实跑在 gVisor Sentry 用户态内核，未降级 runc/宿主内核。

### 46.4 真机暴露并修复的 2 个跨平台 bug

主链路在 Linux 3.10 真机首次跑通，暴露了此前仅 Windows 3.12 单测未覆盖的 bug：

1. **`subprocess.run(input=...)` 类型不兼容**：Python 3.10 要求 `input` 为 bytes，
   而 `json.dumps(payload)` 是 str，报 `TypeError: memoryview: a bytes-like object
   is required`（Windows 3.12 兼容 str）。修复：`.encode("utf-8")`。
2. **work_dir 权限 0700 致容器非 root 用户无法进入**：`tempfile.mkdtemp()` 默认 0700，
   容器内 Dockerfile 已降权为非 root 用户，只读挂载 `/sandbox` 后报
   `Permission denied: '/sandbox'`。修复：创建后 `os.chmod(work_dir, 0o755)`。

### 46.5 测试

- `test_l4_sandbox.py` 新增 3 项：gVisor runtime_config 注入、`SANDBOX_RUNTIME` 环境
  变量 opt-in（gvisor/runc）、非法值回退 runc。
- 全量 pytest **884 passed / 2 skipped / 0 failed**（881+3，零回归）。

---

## §47 批量求值 + Firecracker/Kiri 决策（v6.18，2026-12-03）

### 47.1 批量求值（第 1 项）

**动机**：v6.14 起 `FactorEvaluator.evaluate` 单因子单容器（每次 `docker run` 有
冷启动开销），主链路逐因子求值会慢。§44 已把「批量求值」列为后续优化方向。

**实现**（sandbox_runner 协议扩展 + executor 批量入口，向后兼容）：

- **`sandbox_runner.py`**：新增 `run_batch(codes, env_data)`，在同一受限环境（空
  builtins + 白名单 + 数据字段）依次求值多个表达式，输出
  `{"ok": true, "results": [{ok, result}, ...]}`。抽取 `_build_globals()` 供
  `run`/`run_batch` 共用。`main()` 检测顶层 `codes` 列表走批量协议，单 `code`
  仍走原协议（向后兼容）。
- **`DockerExecutor`**：抽取 `_run_container(payload)` 供 `execute`/`execute_batch`
  共用；新增 `_serialize_env()` + `_build_batch_payload()`；`execute_batch(codes,
  env_globals)` 一次容器求值多个表达式；`_parse_result` 识别顶层 `results` 列表，
  `return_value` 为 `list[ndarray|None]`（单表达式失败记为 None，不影响整体）。
- **`SubprocessExecutor`**：同样新增 `execute_batch` + `_run` 抽取 + `_serialize_env`
  + 批量解析，两条隔离路径协议对齐。
- **`FactorEvaluator.evaluate_batch`**：注入的 executor 有 `execute_batch` 时走
  `_evaluate_batch_isolated`（一次隔离环境求值多个表达式），否则逐表达式（向后
  兼容无 executor 的进程内路径）。

**真机验证（WSL2 内 gVisor）**：`scripts/verify_gvisor_batch.py` 批量求值 8 个表达
式返回 (8,60,8) 张量、与进程内 eval 逐元素一致；逐因子对照 8 次容器 82s。容器
启动次数从 N 降为 1。（注：容器内 `time.time()` 在 runsc ptrace 下时钟异常导致
耗时显示负值，正确性验证不受影响；计时应在 host 侧用 wall-clock。）

### 47.2 Firecracker 决策（第 2 项，暂缓）

用户拍板暂缓。理由（已查证）：

- **落地成本高**：`firecracker-containerd` 需从源码编译（Go 工具链 + 专门打补丁的
  containerd 二进制 + shim `containerd-shim-aws-firecracker`）+ 构建 Debian rootfs
  镜像 + vmlinux 内核 + devmapper snapshotter，耗时数小时到一天；非 `runsc install`
  那种一行注册。
- **隔离收益有限**：相对 gVisor 仅从「用户态内核 Sentry」升级到「独立 guest 内核 +
  KVM 硬件虚拟化」，逃逸爆炸半径从「先破 Sentry」缩小到「只进空 guest」。仅当攻击
  模型包含「可利用宿主内核漏洞的对抗性代码」时才值得；当前因子挖掘场景 LLM 生成
  的是因子表达式，威胁主要是 import 乱搞/资源耗尽/读文件，gVisor 已 100% 拦截。
- **KVM 前置已确认满足**：WSL2 内 `/dev/kvm` 存在、`kvm_intel` 模块已加载、
  `nested=Y`（宿主开了嵌套虚拟化），故 KVM 不是障碍，只是「暂不需要」。

### 47.3 Kiri 决策（第 3 项，暂缓）

用户拍板暂缓。理由：

- **Kiri 无 runsc**：Kiri 自身就是 runtime（`clone3` 直进 namespace/cgroup，无
  runc/shim/dockerd 中间层），故用 Kiri 引擎会**丢掉已验证的 gVisor 强隔离**、退回
  runc 级共享内核，违背「必须上强隔离」红线。
- **提速收益被批量求值摊薄**：Kiri 的核心卖点是容器启动 2.5ms（vs Docker 213ms），
  但 §47.1 批量求值已把容器启动次数从 N 降到 1，Kiri 的「启动快」优势不再显著。
- **适用场景**：Kiri 仅适合作为「日常开发跑可信代码」的提速工具，与「生产跑 LLM
  生成代码的强隔离（gVisor）」是两套环境。`EngineBackend.KIRI` 代码接口（v6.15）
  已就位，留作以后开发工具。

### 47.4 测试

- `test_executor.py` 新增 5 项：批量 payload、批量结果解析（含 None）、sandbox_runner
  `run_batch` 协议、SubprocessExecutor 批量、FactorEvaluator 批量隔离。
- 全量 pytest **889 passed / 2 skipped / 0 failed**（884+5，零回归）。

---

## §48 v6.19 按优先级清完六项未实现项（2026-12-03）

承接 README「未实现项」清单，按优先级逐一落地，全量 pytest 914 passed / 2
skipped / 0 failed（889+25，零回归）。

### 48.1 悟道价量补齐（第 1 项）

- 背景：v5.8 落盘 `wudao_price_v2` 仅 20 只 × 150 天，剩 10 只因免费额度耗尽
  未补（历史结论已预判「补 10 只需新 source_id」）。
- 修复 `scripts/fetch_wudao_price.py`：缺独立脚本自包含引导（`_SRC` 插入
  `sys.path`，避开 `.venv/core` 影子空壳包），导致 `python -m` 运行时
  `ImportError: cannot import WudaoDataSource`。
- 重新拉全 30 只（额度已恢复，50 次/天足够）→ 落盘 `wudao_price_v3`：
  4438 行、30 只 × 150 天、2026-04-24 → 2026-12-03、returns 非空率 100%，
  取代 v2 的 20 只（v2 保留不删，符合分区不可变 + 删减留痕纪律）。
- 悟道仅 150 天，不进六源主链路（主链路仍用腾讯 6 年价量）。

### 48.2 事件流自动检查点 + 旧快照回收（第 2 项）

- 背景：checkpoint 模块（v5.8 P1）具备 create/restore/verify/replay，但「自动
  调度」未接——事件量增长后需人工手动 create_checkpoint。
- `core/event_log/checkpoint.py`：新增 `StoredCheckpoint`（名字+检查点+路径）、
  `CheckpointStore.list_checkpoints()`（按 last_seq 排序）、`CheckpointStore.prune(keep)`
  （只删检查点文件，绝不触碰事件流）、`AutoCheckpoint`（interval 阈值惰性触发 +
  keep 回收 + prefix 命名）。
- `EventLog`：新增 `install_auto_checkpoint(projections, interval, keep, prefix)`，
  append 末尾锁外可选触发（默认关闭，不侵入热路径）；触发失败不阻断事件写入。
- 修复两处边界：① `AutoCheckpoint.maybe_checkpoint` 先推进 `_last_seq` 再落检查点，
  避免 `checkpoint_created` 事件再触发造成无限递归；② `create_checkpoint` 空文件
  时 `open()` FileNotFoundError → 空事件流用 `self._last_hash`（GENESIS）。
- 测试 `tests/core/test_auto_checkpoint.py` 7 项（含负向对照：未跨阈值不落、
  keep<=0 全删、keep 非法报错、自动失败不阻断事件）。

### 48.3 Bulkhead/CircuitBreaker 真并发场景（第 3 项）

- 背景：RateLimiter（令牌桶 + 每 provider Bulkhead + 全局并发闸）与
  CircuitBreaker 已实现并接入 AuditedLLMClient.complete()，但只在「受治理串行
  分工」下验证，真并发从未跑过。
- `tests/core/llm/test_concurrency.py` 7 项：asyncio 真并发验证每 provider 并发
  上限（峰值 ≤ 上限且触及上限）、全局并发闸（总并发 ≤ 64）、acquire/release 无
  泄漏（并发后 semaphore 完全恢复）、熔断阈值/恢复窗口/成功重置、完整链路
  AuditedLLMClient 并发 20 调用事件流一致性（initiated==completed==20）。

### 48.4 真实 LLM 供应商 L7 进化闭环（第 4 项）

- 背景：QuarterlyReflector.reflect() 第 7 步（LLM 提案）只用 StubLLM 覆盖，
  真实后端从未跑通；服务端 `model` 字段真实形态待核对。
- `smoke_connectivity.py` 实跑：DeepSeek（`model=deepseek-chat`）与 Qwen
  （`model=qwen-plus`）均连通，usage 均 OpenAI 兼容字段名（仅顺序不同）。
- `smoke_llm_main.py` 实跑：narrator→reasoning 画像→qwen，请求 `qwen3.6-plus`
  服务端返回 `model=qwen-plus`，`eval_anchor=qwen@qwen3.6-plus@qwen-plus@seg1`
  正确建立「请求模型@服务端版本」血统映射（滚动别名治理场景）。
- `scripts/smoke_l7_real_llm.py`（新增）：真实后端跑通七步 CoT，3 条合法提案全
  通过 schema+白名单+作用域+数字出处校验（justification 每个数字都有
  referenced_facts 出处，防编造红线验证）。
- 修复真实 LLM 暴露的缺陷：`_build_reflection_prompt` 原 prompt 未明确 JSON 字段
  名（`target_skill`），真实 Qwen 返回缺字段被 schema 拒绝（StubLLM 返回硬编码
  合法 JSON 掩盖了此缺陷）→ 补全字段名契约。

### 48.5 effectful 工具真实外部源端到端（第 5 项）

- 背景：v6.1 effectful 工具框架（purity 二分 + 三选一重放 + 事件化 + PIT + 系统
  派生 N）已就绪，但 test_v61 的 handler 全是内存 lambda，真实文件副作用未验证。
- `tests/core/tool/test_v619_effectful_real.py` 4 项：注册真实写磁盘的 effectful
  工具，验证 IDEMPOTENT_KEY（重放重复执行但同 key 覆盖写只落 1 文件）、
  EXECUTED_RECORD（重放读回固化结果，handler 只执行 1 次）、UNREPLAYABLE（重放
  拒绝不二次写盘）、写盘失败 TOOL_INFRA 不计 N 不固化。

### 48.6 跨 provider 评分分段 eval_anchor 重绑接入 L7 断点检验（第 6 项）

- 背景：v6.0 ModelConfigRegistry 的 eval_anchor 分段原语（ScorePoint /
  segment_scores / assert_series_same_segment）已实现并通过测试，但从未接入 L7
  的 within-skill 截距检验——before/after 评分若期间 provider 模型变了，新旧
  模型评分被静默混比较，污染结论。
- `NightlyGrader.grade()` 新增 `eval_anchor: str = ""` 参数，写入 skill_graded
  事件 payload（缺省空串，向后兼容）。
- `PromptGate._assert_same_provider_segment()`：从 before/after 的 skill_graded
  事件取 eval_anchor 构造 ScorePoint，用 assert_series_same_segment 断言各自同段；
  跨段硬拒绝（写 within_skill_cross_segment_rejected 事件 + 返回不显著）；
  eval_anchor 为空的历史事件跳过不参与分段（避免旧数据卡死新逻辑）。
- `tests/main_tier/l7_agent_evolution/test_v619_cross_segment.py` 7 项（含负向
  对照：同段放行、before/after 跨段拒绝、空锚点兼容、空锚+单锚混排不误判）。

### 48.7 测试基线

全量 pytest **914 passed / 2 skipped / 0 failed**（889 + 7 自动检查点 + 7 真并发
+ 4 effectful 真实 + 7 跨段，零回归；2 skip 为可选 lightgbm 未安装）。








## §49 设计审查四修复（v6.20，2026-12-04）

用户提出"项目设计有需要优化的地方吗"，系统性审查后定位四类真实缺陷（根子正确、执行有缝），逐一修复。

### 49.1 事件名单一真相源（问题 2，风险最高）

- **问题**：`core/events.py` 自称"流程事件名唯一权威来源"，但历史上只登记阶段 0-10 的流程事件，
  大量内部审计事件（skill_graded / model_config_changed / llm_call_completed 等）仍以字符串字面量
  散落在 191 处 `append("...")` 调用里，事件名无法静态枚举、错别字只能靠运行时/回放才发现。
- **修复**：
  - `events.py` 补登 145 个内部审计事件常量（按数据/LLM/特征/L0~L7/候选/消融/编排分类），新增
    `ALL_EVENTS` 全量事件名元组（模块内大写字符串常量值去重、自动纳入新增常量）。
  - `scripts/migrate_event_literals.py` 一次性把 74 个源文件 191 处 `append("字面量")` 替换为
    `append(常量)`（自动加 `from core.events import ...`，已识别 `flow_events` 别名避免重复 import）。
  - `tests/core/test_event_name_registry.py` 守护测试：用 ast 解析静态扫描全部生产源码，断言每个
    `append("字面量")` 都已在 `ALL_EVENTS` 登记；负向对照用 tests/ 目录仍有字面量验证扫描器非空转。
- **纪律落点**：新增事件名忘登记 → 守护测试即失败，"真相源唯一"从口头约定变成代码级守卫。

### 49.2 删除历史壳文件（问题 3）

- **问题**：`core/data.py`（31 行 re-export 壳）与 `core/data/`（包）、`core/dsl.py`（0 字节空文件）
  与 `core/dsl/`（包）同名并存，是 Python 包解析的经典歧义点。此前 `fetch_wudao_price.py` 曾因
  `.venv` 里空壳 `core/data.py` 解析歧义报错，浪费排查。
- **修复**：实测确认 Python 包优先于同名模块（`import core.data` 解析到 `data/__init__.py`），
  壳文件从未被 import 到，100% 死代码；删除 `core/data.py`/`core/dsl.py`，统一由包 `__init__.py`
  承担 re-export（已确认 `data/__init__.py` 导出壳文件全部符号且更多）。

### 49.3 修复 README 章节锚点脱节（问题 1）

- **问题**：README 三处硬编码"§15 / v6.1"（头部引言、目录结构注释、文档章节列表），而设计文档
  已写到 §48 / v6.19，且设计文档 `## §` 编号实际从 §23 起（早期 v5.4~v6.1 为自由编号），
  "§11~§15" 根本不存在的章节号。
- **修复**：三处锚点改为动态/准确表述（"最新章节 §48 / v6.19"、"早期章节 v5.4–v6.1 自由编号，
  §23 起统一 `## §N`"）。

### 49.4 包版本号对齐设计版本（问题 4）

- **问题**：`pyproject.toml` 的 `version = "3.6.0"` 与设计版本 v6.19 差 3 个大版本；`.venv` 里
  还有更旧的 `quant_swarm-3.1.0.dist-info` 历史安装残留。
- **修复**：`pyproject.toml` 版本对齐为 `6.19.0`（与设计版本同大版本、点号对应）；代码内无
  硬编码包版本（各 `version =` 均为 ConfigVersion/DataVersion 等其它语义），无需联动改动。

### 49.5 测试基线

- 全量 pytest **918 passed / 2 skipped / 0 failed**（914 + 4 守护测试，零回归）。

## §50 PBO + 矩阵去噪（v6.21，2026-12-04）

对照 López de Prado《Advances in Financial Machine Learning》框架做架构评估后，定位到
统计栈最后两道"过拟合防线"缺口：DSR 校正多重检验后 Sharpe 的真实性，但既不能回答
"样本内冠军在样本外会掉队多少"（PBO），也不能回答"协方差/相关矩阵估计是否被噪声污染"
（矩阵去噪）。两者互补，本次补齐。

### 50.1 PBO（Probability of Backtest Overfitting，CSCV）

- **算法**：CSCV（Combinatorially Symmetric Cross-Validation，组合对称交叉验证）。
  收益矩阵 `M`（T×S）切成 S 段，每次取 S/2 段作样本内(IS)、其余作样本外(OOS)，
  遍历 C(S, S/2) 个对称组合；对每个组合记 IS 冠军在 OOS 的相对排名
  `ω̄ = rank_oos / (n_oos + 1)`，PBO = 频数(ω̄ < 0.5) / 组合总数。
- **文件**：`core/stats/pbo.py` `compute_pbo(matrix, s_segments, max_combinations, seed)`。
  返回 `PBOResult`：pbo / logit / n_combinations / omega_bar_dist / degradation（绩效退化）
  / is_oos_sd（一阶随机占优 KS 统计量）。
- **纪律**：seed 可注入保证可复现；组合数超 `max_combinations`（默认 1000）时随机抽样；
  T<8 或 S<2 优雅降级返回 note，不抛异常；段数非法（奇数/超界）抛 ValueError。

### 50.2 矩阵去噪（Marchenko-Pastur RMT）+ 正交化 v1

- **文件**：`core/stats/denoise.py`。
  - `mp_threshold(T, N, sigma2)`：MP 噪声特征值谱上界 λ+ = σ²(1 + √(N/T))²，独立可测。
  - `denoise_covariance(X)`：样本协方差特征分解后，信号特征值（> λ+）保留、噪声特征值
    收缩到其均值（保迹、保半正定），重构协方差。
  - `denoise_correlation(X, detone=True)`：相关系数去噪；detone 先剥离市场模式
    （第一主成分）再按 MP 去噪，对角还原为 1。
  - `orthogonalize(weights, cov)`：v1 简化版正交化，设非对角暴露矩阵
    A = cov − diag(diag(cov))，用伪逆投影 w_orth = w − A⁺(A w)，使 A @ w_orth = 0 精确成立
    （每个资产对其它资产的加权净暴露归零）。
- **依赖**：纯 numpy（特征分解 `np.linalg.eigh`、伪逆 `np.linalg.pinv`），零新增第三方依赖。

### 50.3 事件登记与导出

- `core/events.py` 补登 4 个过拟合防线事件常量：`PBO_COMPUTED`、`PBO_INSUFFICIENT_SAMPLE`、
  `DENOISE_APPLIED`、`DENOISE_ORTHOGONALIZED`（`ALL_EVENTS` 自动纳入）。
- `core/stats/__init__.py` 导出 `compute_pbo`、`denoise_covariance`、`denoise_correlation`、
  `mp_threshold`、`orthogonalize` 及 `PBOResult`/`DenoiseResult`。

### 50.4 测试（负向对照）

- `test_pbo.py`（6 项）：纯噪声 PBO≈0.5（无信息则冠军不可复现）、强信号 PBO<0.5、
  小样本/单策略优雅降级、同 seed 可复现、非法段数抛错、ω̄ 落在 (0,1)。
- `test_denoise.py`（9 项）：MP 阈值解析值、低秩信号特征值保留、去噪协方差半正定、
  corr 对角为 1、detone 标记、正交化净暴露精确归零、shape 不匹配抛错、坏矩阵抛错。

### 50.5 测试基线

- 全量 pytest **933 passed / 2 skipped / 0 failed**（918 + 15 新增，零回归；
  2 skip 为可选 lightgbm 未安装）。

## §51 import 前缀标准化 + 目录改回 quant_swarm（v6.22，2026-12-04）

用户确认"项目本来就是 quant_swarm"，把目录名从 `quant_swarm2` 改回 `quant_swarm`，并顺势
解决历史遗留的"无前缀 import + `cd src/quant_swarm` 才能跑"的别扭约定。

### 51.1 目录改名（收益确认）

- 项目目录 `quant_swarm2` → `quant_swarm`（用户手动完成，WorkBuddy 会话工作区锁定
  导致无法程序内改名）。
- 收益：`.venv` 的 `.pth` 文件一直指向 `...\quant_swarm\src`（无 2），改名后路径匹配，
  环境残留自动修复；包名 `quant-swarm`、git remote `quant_swarm.git` 本就正确，无需改。

### 51.2 import 前缀标准化

- **问题**：项目包名 `quant_swarm`，但历史代码把 `core`/`main_tier`/`candidate_tier`/
  `ablation`/`orchestration` 当顶级包无前缀 import（1514 处），导致必须 `cd src/quant_swarm`
  让它们可解析，且 `.venv/core/` 遗留 12 个 0 字节空壳兜底（`import core` 解析到空壳而非真包）。
- **修复**：`scripts/migrate_imports.py` 正则迁移 `from core.xxx import y` →
  `from quant_swarm.core.xxx import y`（幂等、支持多行/别名/裸包、保留相对 import 与
  第三方/标准库 import）。分两批执行：src 1456 处 + scripts 58 处。
- **动态 import 补漏**：正则匹配不到字符串动态 import，手动修 7 处——
  `main_tier/l1_favor/__init__.py` 的 `_LAZY` 懒加载模块名（5 处）、
  `test_v511_ftshare_source.py` 的 mock patch 目标（1 处）、
  `test_v56_p0_collaboration.py` 的 ast 模块名比对（1 处）。
- **sys.path 引导修正**：scripts 里 `_SRC`/`PYTHONPATH` 从 `src/quant_swarm` 统一改为 `src`
  （build_fused_zhitu / fetch_wudao_price / fetch_zhitu_fundamental / unify_fused_hfq /
  smoke_l7_real_llm / smoke_llm_main / migrate_event_literals / verify_gvisor_* 共 8 个文件）。
- **空壳清理**：删除 `.venv/core/` 下 11 个 0 字节空壳（backtest/config/cost_model/data/
  dsl/event_log/gate/invariant/portfolio/sandbox/stats），消除解析歧义。
- **配置修正**：`pyproject.toml` 的 `testpaths` 从 `["tests"]` → `["src/quant_swarm/tests"]`，
  `conftest.py` 的 `_SRC` 引导从错误的 `parent.parent/"src"` → `parent.parent.parent`（src）。

### 51.3 结果

- 从项目根直接 `pytest` 即可跑通全量测试，无需 `cd src/quant_swarm`。
- `import quant_swarm` 从项目根正确解析到 `src/quant_swarm/__init__.py`（不再落空壳）。

### 51.4 测试基线

- 全量 pytest **933 passed / 2 skipped / 0 failed**（零回归，仅 import 路径变更，
  无逻辑改动；2 skip 为可选 lightgbm 未安装）。

## §52 命名/路径/包名一致性系统排查（v6.22 续，2026-12-04）

承接 §51 import 前缀标准化，用户要求"除了 import 前缀，还有没有其它类似的包名/路径/命名
不一致场景，一并排查修正"。系统性扫描后定位并修复 4 类残留不一致：

### 52.1 失效的 console_scripts 入口点

- **问题**：`pyproject.toml` 的 `[project.scripts]` 声明 `quant-swarm-verify =
  "scripts.verify_chain:main"` 等 3 个入口点，但 `scripts/` 目录在 `src/` 外、无
  `__init__.py`、不属于包，`packages.find where=["src"]` 不打包它，安装后运行直接
  `ModuleNotFoundError: No module named 'scripts'`（`.venv/Scripts/quant-swarm-verify.exe`
  实测复现）。
- **修复**：移除 3 个失效入口点，注释说明运维脚本用 `python scripts/<name>.py` 直接运行
  （脚本内部自行 `sys.path` 处理 src）。

### 52.2 空壳死文件

- `src/quant_swarm/cli/`（`__init__.py`/`commands.py`/`main.py` 全 0 字节、无任何引用）：
  未实现的 CLI 空骨架，删除。
- `src/quant_swarm/tests/main_tier/test_yield_pipeline.py`（0 字节空测试）：删除。
- `src/quant_swarm/candidate_tier/__init__.py`（0 字节空 init，无 docstring）：补
  `"""candidate_tier 包入口（空，只标记包）。"""`，与 main_tier 等包一致。

### 52.3 README 过时锚点与不存在的目录

- 第 7 行、目录结构 docs 章节的"§48 / v6.19"→"§51 / v6.22"。
- 目录结构里不存在的 `events_dir/`（v4.0 分段）→ 改为说明 `src/` 是事件流运行时数据落点。
- `pyproject.toml` 注释"CLI 入口"→"无 console_scripts 入口"。
- docs 章节补上实际存在的 `a_share_data_source_survey.md` / `real_llm_onboarding_plan.md`。

### 52.4 .history 历史快照误入版本库

- `.history/`（编辑器历史快照）虽在 `.gitignore`，但此前有 2 个文件被 `git add` 误纳入
  版本库（`.history/src/quant_swarm/core/config_*.py`）。
- **修复**：`git rm -r --cached .history/` 移出索引（本地文件保留），`.gitignore` 规则继续生效。

### 52.5 测试基线

- 全量 pytest **933 passed / 2 skipped / 0 failed**（零回归，本轮仅配置/文档/死文件清理，
  无逻辑改动）。

---

## §53 因子回测数据/信息缺口补齐（v6.23，2026-12-04）

### 53.1 背景与定位

从「因子挖掘与回测的纯研究角度」审查，系统存在三处地基性缺口（详见
`docs/factor_research_data_gap_plan.md`）。本节记录补齐实现。

三件事分别解决三个根本问题：**回测能不能信、因子纯不纯、风格全不全**。

### 53.2 M1：可交易性掩码（零新增数据源）

- 新增 `core/backtest/tradable.py`：`build_tradable_mask(panel)` 从已有字段
  （close/high/low/pre_close/volume）推导 (T,A) 布尔掩码，屏蔽三类不可交易日：
  无数据（close NaN）、一字板（high==low 且触及 ±10%）、停牌（volume 为 0/NaN）。
- `PanelData` 新增 `tradable_mask` 字段，`PanelBuilder.build` 自动计算。
- `PositionBuilder.build/build_batch` 支持 `mask` 参数，`BatchBacktester` 自动
  传入 panel 的 mask，不可交易日持仓归零。

### 53.3 M2：行业标签 + 中性化

- 新增 `core/data/universe_source.py::IndustryDataSource`：baostock
  `query_stock_industry` 拉申万一级行业，产 (asset, industry) 长表。
- 新增 `core/backtest/neutralize.py`：`industry_neutralize`（行业内横截面
  demean）+ `industry_neutralize_batch`。
- `PanelData` 新增 `industry` 字段，`PanelBuilder.build` 从 df 的 industry 列
  提取每资产行业标签（静态快照）。
- `BatchBacktester` 新增 `neutralize_industry` 开关，在持仓构造前做因子值层面
  中性化（非收益层面，避免破坏因子经济含义）。

### 53.4 M3：幸存者偏差修正（成分股时点 + 退市/ST）

- 新增 `core/data/universe_source.py::UniverseDataSource`：baostock
  `query_stock_basic` 拉上市日(ipoDate)/退市日(outDate)/状态，产
  (asset, ipo_date, delist_date, is_st, status) 长表。
- 新增 `filter_universe(df, universe)`：按「date<ipo 剔除、date>delist 剔除、
  is_st 剔除」过滤 long-format 面板，未知资产保守保留（不误删）。
- `load_panel_from_parquet` 新增 `universe_df` 可选参数，传入即启用过滤。

### 53.5 M4：股息率接入 + 红利因子复活

- 新增 `core/data/universe_source.py::DividendDataSource`：baostock
  `query_dividend_data` 拉每股现金分红，PIT 用除权日(dividOperateDate)，
  产 (asset, date, cash_div) 长表；零现金分红跳过。
- `contract.py` `dividend_yield` 字段移除【废弃】标注，补数据源说明。
- `features/library.py` `dividend_yield_rank` 因子移出 `DEPRECATED_FEATURES`
  （`northbound_flow_intensity` 仍废弃，因北向个股级无免费源）。

### 53.6 事件登记

- `core/events.py` 新增 `UNIVERSE_FETCHED` / `INDUSTRY_FETCHED` /
  `DIVIDEND_FETCHED` 三个常量，`ALL_EVENTS` 自动纳入。

### 53.7 测试基线

- 新增测试：test_tradable.py（9 项）、test_neutralize.py（8 项）、
  test_universe_source.py（12 项，含 filter_universe 幸存者偏差负向对照）。
- 全量 pytest **933 + 29 = 962 passed / 2 skipped / 0 failed**（零回归）。

---

## §54 会话管理整改（v6.25 续，2026-12-11）

### 54.1 背景与范围

对 `core/session/`、`core/context/`、`orchestration/orchestrator.py`、`main_tier/l2_agents/base_agent.py` 逐行审查，识别 11 项会话管理缺口，归为 P0（声明未做 6 项）/ P1（正确性 3 项）/ P2（治理 2 项）。清单见 `docs/session_management_remediation.md`。

### 54.2 关键结论

- **会话管理不是骨架**：事件流投影、三层记忆、跨轮 `attach_session`、显式压缩留痕、租户冲突拒绝均已落地，本批为加固而非从零建设。
- **两处顺带修复的既有 bug**：`_project()` 自递归死锁（锁内误调自身致无限递归）；`create_session` 返回对象与投影对象分叉（`apply_event` 重建新实例，与返回对象状态分叉）。
- **口径定案**：会话长期记忆 = 只读快照、不独立演化（`source=learnings_snapshot` 标记），不复用 Learnings 的归档/冲突/scope 治理，避免"受治理结论进无治理缓存"。

### 54.3 十一项整改

| 项 | 结果 |
|---|---|
| P0-1 scope 统一 | 会话/记忆事件统一 `_scope()`；空 user_id 拒绝复用 |
| P0-2 注入留痕 | 事件本有写入者，仅补 scope 一致性 |
| P0-3 预算回写 | 预算以 session 为准 + 回写 `current_context_tokens` |
| P0-4 checkpoint | `restore_from_checkpoint` opt-in，对账失败退化 rebuild |
| P0-5 工作记忆生产者 | 轮末写快照（带 round_idx），读取取最新轮 |
| P0-6 挂起语义 | 删死代码 `SUSPENDED`，投影补 `session_resumed` |
| P1-1 加锁 | `_project()` 锁内投影 + 位点推进 |
| P1-2 missing-role 告警 | 新增 `MEMORY_MISSING_ROLE` 事件 |
| P1-3 召回检索化 | 去重 + 关键词召回 + token 裁剪（不引向量依赖） |
| P2-1 对齐 Learnings | 长期记忆 `source=learnings_snapshot` 快照标记 |
| P2-2 注入边界 | provider 字段级白名单 |

### 54.4 测试基线

- 全量 pytest **1044 passed / 2 skipped / 0 failed**（较 §53.7 的 962 增 82；2 skip 为可选 lightgbm 未安装）。

### 54.5 第 2 批：补偿显式声明 + 并发顺序一致性 + checkpoint 主链路（v6.25 续）

对应评审结论 §7 第 2 批三项结构性风险（A1/A2/A3）的收口：

- **A1 补偿显式声明**：`add_step` 新增 `no_compensation` 参数与 `NO_COMPENSATION` 哨兵；新增 `assert_compensation_declared()` 可失败断言，生产编排在 `execute()` 前强制调用，任何「漏注册补偿」的步骤在此抛错，不再等运行时静默跳过。12 步全部显式声明（6 有补偿 + 6 显式 no_compensation），其中 l7 的副作用为 append-only 持久化、不可撤销，故显式声明无需补偿（补偿反而会引入「删历史」违规）。
- **A2 追加→投影同临界区**：新增 `_append_and_project()`，把「event_log.append → apply_event → _last_seq 推进」合成一个原子序列，锁顺序恒为「manager 锁 → EventLog 锁」。消除原「append 与 project 分属两把锁」的窗口，使状态迁移型投影（created/closed/resumed）顺序与事件流权威顺序一致。
- **A3 checkpoint 接主链路**：`_ensure_defaults` 补 `SessionManager` 默认构造（此前仅靠注入、默认 None，会话记忆在默认生产链路完全未启用），并在存在 `session_default` checkpoint 时走 `restore_from_checkpoint`（对账失败由 SessionManager 内部退化全量 rebuild）；无 checkpoint 时普通构造，不写 `checkpoint_rejected` 噪声事件。

新增测试：补偿声明负向对照 + 哨兵归一化、并发状态迁移投影与重放一致、checkpoint 恢复路径（共 5 项）。**全量 pytest 1049 passed / 2 skipped / 0 failed**（较 §54.4 增 5）。

### 54.6 第 3 批：服务端版本指纹强制校验（滚动别名换脑接冷启动，v6.25 续）

对应评审结论 §7 第 3 批「服务端版本指纹强制校验」。核实后的事实：served_model 进指纹（v6.0）、serve_name 对账（v6.13）、跨段拒绝、降级隔离、rolling_alias 标记等底层能力**均已实现并有测试**，真正缺口是 `probe_serve_names` 在生产链路**零调用点**——「滚动别名换脑触发切段」此前只有测试在驱动，生产冷启动不拉 /models 就永远探测不到大版本漂移。

收口动作：

- **`AuditedLLMClient.reconcile_rolling_aliases_sync()`**：新增生产冷启动入口，遍历 `rolling_alias=True` 的 provider 做 /models name 对账；固定 id（openai）跳过、单个 provider 失败静默跳过、不伪造漂移。
- **`Orchestrator._reconcile_rolling_aliases_on_cold_start()`**：在 `_ensure_defaults` 构造 `self.llm` 后调用，仅当存在「rolling_alias 且已配密钥」的 provider 时才触发对账——无密钥（测试/未配置）环境跳过，避免空发 HTTP；对账失败静默吞掉（增强治理、非冷启动硬前提，探活与真实调用各自兜底）。

新增测试：冷启动对账守卫无密钥跳过、配密钥触发（mock http）、首次观测不误报漂移，共 4 项。**全量 pytest 1053 passed / 2 skipped / 0 failed**（较 §54.5 增 4）。

## §55 纪律补充：治理机制可达性静态扫描（纪律 A，v6.25 续，2026-12-12）

### 55.1 背景

对 README 核心纪律（11 条）与历次「未接入/零调用」记录交叉核对，确认核心失败模式不是「纪律不够多」，而是**「写了没人调用」**——设计文档中 7 次同类事故（`learnings_provider` 零传入 :155、`max_context_tokens` 定义后从未检查 :169、`validator/risk_guard/position_reviewer` 死配置 :795、`FeatureBuilder` 未接入 :983、`RetryPolicy` 未接入 :1786、`segment_scores` 未接入 L7 :2502、`probe_serve_names` 生产零调用 :2812），跨度 v5.5→v6.24，是结构性惯性。据此制定四条纪律补充（元层 + 边界层），全文见 `docs/discipline_supplement_proposal.md`。

### 55.2 纪律 A：治理机制必须可达

**陈述**：任何治理机制（守卫、探针、对账、门控、策略）落地时，必须在**生产默认路径**有调用点；「仅测试驱动」或「opt-in 不默认启用」的机制必须显式标注并列入待接线清单，且清单可被静态扫描核对。加严点：只查「有无调用者」抓不住「opt-in 假接线」，须查「默认路径是否经过」。

### 55.3 实现

- **注册表** `docs/governance_reachability_registry.json`：单一真相源，每项记录 `symbol`（入口符号）+ `module` + `mode`（`default_path` / `opt_in_pending`）+ `expected_caller_modules`（期望调用者，防接错路径）+ `note`（待接线理由）。
- **扫描器** `core/observability/reachability.py`：`find_non_test_callers()`（ast 静态扫描，符号名级）+ `scan_registry()`（逐项判定）。「生产调用者」判定 = 调用点文件不在 `tests/` 目录且文件名不以 `test_` 开头。
- **测试** `tests/core/test_governance_reachability.py`：正向断言（所有 default_path 可达、opt_in 显式登记、已知待接线机制不得静默删除）+ 3 项负向对照（零调用必检出 / 接错路径必检出 / test-only 不算生产）。

首批登记 7 项：6 项 `default_path`（`reconcile_rolling_aliases_sync`、`observe_serve_name`、`detect_checkpoint_drift`、`within_skill_intercept_shift`、`assert_series_same_segment`、`RetryPolicy`，均已有生产调用者）+ 1 项 `opt_in_pending`（`build_prompt_with_learnings`，历史事故 #1 残留——learnings 注入改变 LLM 输出分布须计入 N，接线非纯工程，待 N 口径设计定案）。

### 55.4 测试基线

新增 7 项测试。**全量 pytest 1070 passed / 2 skipped / 0 failed**（较 §54.6 的 1053 增 17；含本批 7 项 + 检查点漂移事后检测 5 项 + 其它 5 项的历史累计）。

## §56 纪律补充：护栏自身不可削弱（纪律 B，v6.25 续，2026-12-12）

### 56.1 背景

项目反复强调「可失败断言 + 负向对照」（README:387/388/392/393），但断言本身没有防护——把某个 `assert` 改成 `skip`、删掉负向对照、或加上 `xfail`，全量测试照样全绿。纪律 B 把「负向对照只增不减 + 删/跳/xfail 必留痕」固化为可失败断言。

### 56.2 实现

- **单一真相源** `docs/negative_control_baseline.json`：`negative_control_count` 字段固化当前负向对照总数（53）。
- **扫描器** `core/observability/guardrail.py`：
  - `count_negative_controls()`：统计测试树中「负向对照测试」数量（函数名含 `negative_control` 或 docstring 含「负向对照」）。
  - `find_naked_skips()`：找出无理由的 `pytest.skip()/xfail()`（含装饰器形式），理由须为内联字符串字面量或 f-string。
- **测试** `tests/core/test_guardrail_integrity.py`（6 项）：正向 2（数量只增不减、无裸 skip/xfail）+ 负向对照 4（删负向对照必检出 / 裸 skip 必检出 / 带理由 skip 不误报 / 标记判定本身有效）。

### 56.3 关键设计决策

**采用「数量基线 + 结构性启发式」而非「逐条登记清单」**：负向对照散布在 25+ 文件、50+ 条，逐条人工维护清单本身会变成新的漂移源。用命名约定 + docstring 标记作为稳定信号，数量只增不减即可守住「不得削弱」底线；精准追踪单条对照靠 git 留痕，不靠扫描器。

**现状核查**：全项目 5 处 `pytest.skip()`（lightgbm 未安装 ×2、合成失败 f-string ×1、本机无 fused 数据 ×2）全部带理由，是环境性 skip，零处「裸 skip/xfail」——纪律 B 在现状下零违例，护栏是预防性的。

### 56.4 测试基线

新增 6 项测试。**全量 pytest 1082 passed / 2 skipped / 0 failed**（junit 权威实测；较 §55.4 的 1070 增 12，含本批护栏完整性 6 项 + 工作树中既有未提交批次 storage/backup/retention 等测试的累计，逐批归因见对应提交记录）。

---

## §57 纪律补充：版本号单一事实源（纪律 C，v6.25 续，2026-12-12）

### 57.1 背景

项目版本口径曾三分开：README 设计版本 v6.24 / 主设计最新 §53 v6.23 / 包版本 6.24.0（README:6-10 自认是不同口径）。更严重的是**引用滞后**——README 头部引用主设计文档「§53 / v6.23」时，主设计文档实际已推进到 §56，中间 3 个章节无人同步。纪律 C 把「包版本唯一真相源 + 设计文档引用不滞后」固化为可失败断言。

### 57.2 实现

- **单一真相源** `docs/version_truth.json`：三个互相引用的口径字段——`package_version`（6.24.0，由 `pyproject.toml` 派生）、`latest_section`（56，主设计最大章节号）、`design_version`（v6.24，README 标题，与包版本大版本对齐）。
- **扫描器** `core/observability/version_truth.py`：
  - `read_pyproject_version()`：从 `pyproject.toml` 读包版本（唯一真相源，禁止代码内硬编码）。
  - `latest_section()`：提取主设计文档最大章节号（`## §N`）。
  - `find_marked_version_decls()`：扫所有 `.md` 里带 `CURRENT_VERSION:` 标记的声明。
  - `check_package_version_consistency()` / `check_design_version_alignment()` / `check_marked_decls_match_truth()` 三个断言。
- **标记机制**：README 头部「设计版本」「最新章节」打 `CURRENT_VERSION:` 标记，断言标记值与真相源任一字段归一化后一致；不带标记的历史版本号（版本演进表、编年史）一律豁免。
- **测试** `tests/core/test_version_truth.py`（8 项）：正向 4（包版本一致 / 设计版本对齐 / 标记一致 / latest_section 真实）+ 负向对照 4（漂移版本必检出 / 历史版本必豁免 / 滞后章节号必检出 / 漏标记逃逸面识别）。

### 57.3 关键设计决策

**版本号保留「两个不可合并的口径」，而非强行统一成一个数字**：包版本（管理发布节奏）与设计版本/章节号（管理文档演进）语义不同。纪律 C 的价值不是「合并」，而是「互相引用且不偏离真相源」——用 `version_truth.json` 单文件管理三口径，用归一化匹配允许不同位置声明不同口径，但任何口径都不得偏离真相源。

**即时修复**：本批同步修正了 README 头部的滞后引用（§53→§56、v6.23→v6.24），这是纪律 C 抓住的第一个真实违例。

### 57.4 测试基线

新增 8 项测试。**全量 pytest 1105 passed / 2 skipped / 0 failed**（较 §56.4 的 1097 增 8，含本批版本号单一事实源 8 项）。

---

## §58 纪律补充：投影可证伪 + 写入原子性（纪律 D，v6.25 续，2026-12-12）

### 58.1 背景

纪律 D 提案（`docs/discipline_supplement_proposal.md` §二）原文：任何 checkpoint/缓存/投影位点必须带校验钩子并定期全量重放对账；任何读-改-写状态迁移必须在单一临界区内完成。现状核查：`core/memory/projection_check.py` 的 `verify_projection`（抽样全量重放 + 不一致写 `projection_checksum_mismatch` + 自动 rebuild）只覆盖 SessionManager 一个投影类；其余投影类（LineageGraph / FactorMemory / SkillProjector / SkillStateMachine / SessionProjection / SkillStateTracker）的「rebuild == 事件流真相」校验散落各测试、无系统性约束。纪律 D 把这条个案规律化为可失败断言。

### 58.2 实现

- **单一真相源** `docs/projection_reconciliation_registry.json`：`projections` 列出 7 个投影类（module + class + `rebuild_verified_by` 校验测试名）+ `atomicity` 列出 2 个已兑现的写入原子性先例。
- **扫描器** `core/observability/projection_governance.py`：
  - `scan_projection_governance()`：断言每个注册投影类 (a) 模块/类存在 (b) 实现 `rebuild` (c) 校验测试真实存在；断言每个原子性先例的模式字符串仍在源码中（防回退）。
  - `find_rebuild_classes()`：静态扫生产代码所有实现 `rebuild` 的类，用于「漏登记必检出」负向对照。
- **测试** `tests/core/test_projection_governance.py`（6 项）：正向 2（注册合规 / 注册表覆盖所有 rebuild 类）+ 负向对照 4（缺 rebuild 必检出 / 缺校验测试必检出 / 原子性回退必检出 / 扫描器不空转）。

### 58.3 关键设计决策

**纪律 D 不重造校验器，而是规律化「已有个案」**：`verify_projection` 能力已存在，缺的是「每个投影类都必须有校验测试」的系统性约束。用注册表 + `find_rebuild_classes()` 的反向扫描，实现「任何新增投影类（实现 rebuild）若未登记 + 未补校验测试 → fail」，与纪律 A（可达性）同构。

**「增量投影」与「全量重建」两类投影统一用「rebuild == 事件流真相」一个判据**：SessionManager 是唯一真增量投影（有 `_last_seq` 位点 + `verify_projection` 抽样对账）；其余 6 个是「事件驱动累加器」或「纯全量重建」，其可证伪性靠「同一事件流两次 rebuild 逐字段相等 + 删关键事件后 rebuild 结果变化」验证。判据统一为「rebuild 结果是否忠实反映事件流」，不要求所有类都实现增量位点。

**写入原子性防回退**：`CheckpointStore.save` 的 `tmp.replace()` 与 `SessionManager._append_and_project` 的 `with self._lock:` 单临界区，作为已兑现先例登记，模式字符串消失即 fail（防未来重构回退）。

### 58.4 测试基线

新增 6 项测试。**全量 pytest 1122 passed / 2 skipped / 0 failed**（较 §57.4 增 17，含本批投影可证伪与原子性 6 项 + 工作树中既有未提交批次事件索引 11 项）。

---

## §59 事实源结构收口：prev_id 外键 + 视图层 + trials 受限写口（v6.25 续，2026-12-12）

### 59.1 背景

`docs/greenfield_architecture_layers_v2.md` §2.1/§2.2 把「纪律沉进结构」定成三类独立机制——`prev_id` 外键自引用（引用完整）、`content_hash` 密码学链（内容不可篡改）、`events_view` + `INSTEAD OF` 触发器（INSERT-only 权限），并要求 N 的「唯一写口」落到**权限层**（`trials` 表只经 `TrialRecorder` 受限 DAO 写入、进化侧只拿只读连接）。审计发现此前只落地了哈希链与基表触发器，三处缺位：

- `events` 无 `prev_id` 外键、无 `events_view` / `INSTEAD OF` 触发器（`test_sqlite_event_log.py` 仍写「INSTEAD OF 视图」但代码无视图）；
- `decisions`/`scores` 缺 v2 §4.1 的 `input_snapshot`/`score_id`/`referee`/`verdict`/`n` 字段；
- 无 `trials` 表与受限 DAO——N 仍靠 `SearchBatchCounter` 内存记账 + `TRIAL_RECORDED` 事件，L7 schema 仍暴露 `counted_in_n`（只是系统派生，契约层仍可表达）。

### 59.2 实现

- **`prev_id` 外键**（`sqlite_event_log.py`）：`events` 加 `prev_id INTEGER REFERENCES events(id)`；`append()` 在写事务内回读权威链尾的 `(id, content_hash)`，`prev_id` 指向上一已提交行、`prev_hash` 取链尾哈希。`prev_id` **不参与** `content_hash`（位置/事实分离，v2 §2.1 已裁定）。
- **视图层**：新增 `events_view` + `INSTEAD OF INSERT`（转发基表）/ `INSTEAD OF UPDATE`/`INSTEAD OF DELETE`（`RAISE(ABORT)`）；生产写口改经 `INSERT INTO events_view`，基表 `BEFORE UPDATE/DELETE` 触发器保留作第二重拒绝。
- **增量迁移** `_migrate_schema()`：`CREATE TABLE IF NOT EXISTS` 不给已存在表加列，故按 `_MIGRATIONS` 逐列 `PRAGMA table_info` 检查后 `ALTER TABLE ADD COLUMN`，并在触发器安装前回填 `prev_id`（取该行之前已提交最大 id，与 append 的「回读权威链尾」一致）。回填不改 `content_hash`。
- **派生投影字段补齐**：`decisions` 加 `input_snapshot`/`score_id`/`referee`/`verdict`（裁判判定是一类 decision，带 `score_id` FK 引用被判定的分数）；`scores` 加 `n INTEGER NOT NULL DEFAULT 0`。`record_decision`/`record_score`/`record_anchored_score` 签名同步扩展。
- **`trials` 表与 `TrialRecorder`**（`core/stats/trial_recorder.py`）：`trials` 表落 `batch_id`/`hid`/`screening_level`/`mode`/`counted_in_n`/`effective_n`/`narrative_hash`/`policy_hash`/`cluster_id`/`provenance`/`timestamp`；`TrialRecorder` 只暴露 `record()`（无 update/delete 方法），`read_only_connection()` 生成 `PRAGMA query_only=ON` 连接，进化侧物理拿不到 INSERT 入口。N 口径从「生产者不得自报」升级为「写不进 / 拿不到写口」。
- **`last_insert_id()` 修正**：INSERT 经 `INSTEAD OF` 触发器转发到基表后，`last_insert_rowid()` 会回退到触发前的值，改为在写事务内直接回读刚提交行 id 并缓存。

### 59.3 关键设计决策

**外键≠哈希链，三机制各司其职（v2 §2.1）**：`prev_id` 保证「指向的行真实存在、未被删」，不保证「内容未被篡改」；哈希链保证「内容不可篡改」；视图 + 触发器保证「只能 append」。三者并存而非互相替代，位置/事实分离是 `prev_id` 不进哈希的依据。

**单调性不靠触发器**：`prev_id` 合法指向任何已存在行，「顺序正确」由单写者假设 + 写事务内回读权威链尾保证（等价 v5.9 锁内回读），不设 `prev_id = MAX(id)` 触发器。

**迁移而非重建**：老库 `ALTER TABLE` 增量补列 + 回填，避免历史 `events.db` 需要重建；回填值可由 append 语义重建，不进哈希故不破坏验链。

### 59.4 测试基线

新增 3 项测试（`test_sqlite_event_log.py`：`test_prev_id_chain_and_view_append_only`（prev_id 链 + 视图层 UPDATE/DELETE 拒绝）、`test_projection_tables_have_full_v2_columns`（派生投影字段补齐）、`test_trial_recorder_write_only_and_read_only_connection`（TrialRecorder 受限写口 + 只读连接拒写）；含结构层/权限层负向对照）。本批与后续「多进程写入数据链」批次合并全量回归，统一基线见 README `CURRENT_BASELINE:` 标记。

---

## §60 锚点与决策接入真实评分链（v6.25 续，2026-12-12）

### 60.1 背景

§59 收口了事实源结构（`scores`/`decisions`/`trials` 表与受限写口），但派生投影表在生产评分路径仍是**空**的——`record_score`/`record_decision`/`record_anchored_score` 只在测试里被调用，`NightlyGrader.grade` 只写 `skill_graded` 事件、不落 `scores`/`decisions`；`SearchBatchCounter.record` 只在内存记账 + 写 `TRIAL_RECORDED` 事件、不落 `trials` 表。`ExperimentAnchor`/`AnchoredScore`（v2 §2.3）也只存在于类型层，未接入真实评分。

结果是：v2 §2.3「任何分数不带锚点即拒收」「跨锚点比较抛异常」两条硬约束在生产路径**不生效**——「分数变好」仍可能被误读为进化信号。

### 60.2 实现

- **`NightlyGrader.grade` 落派生投影**：新增可选 `anchor: Optional[ExperimentAnchor]` 参数。非空时，除写 `skill_graded` 事件外，经 `_project_score` 落两行——`record_anchored_score`（`experiment_id` 只能从锚点派生，`producer="nightly_grader"`，`n=0` 不自报）写 `scores`，`record_decision`（`action="grade"`，`verdict="graded"`，`score_id` FK 回填）写 `decisions`。防御式 `getattr` 检查方法存在性——FakeLog / JSONL `EventLog` 无派生投影表，静默跳过，保持向后兼容；不传 `anchor` 时只写事件不落投影（纯事件流路径不变）。
- **`SearchBatchCounter.record` 落 `trials`**：新增 `_persist_trial()`，在派生 `counted_in_n`/`effective_n` 并写 `TRIAL_RECORDED` 事件后，经 `TrialRecorder` 把已派生的 `TrialRecord` 落 `trials` 表。延迟 import 避免 `trial_counter ↔ trial_recorder` 模块级循环；`hasattr(event_log, "_conn")` 防御（非 SqliteEventLog 跳过）；落库失败不阻断 N 内存记账（trials 是投影）。

### 60.3 关键设计决策

**锚点是 `eval_anchor` 的超集，二者并存不替换**：v6.19 的 `eval_anchor` 字符串只覆盖「provider 模型段」一个维度，`ExperimentAnchor` 覆盖数据/代码/provider/模型/prompt/阈值/seed 全维度。`grade` 保留 `eval_anchor`（provider 段断点检验继续用），新增 `anchor`（结构化全维度锚点落 `scores`），两者语义不同、互不取代。

**落投影是「尽力而为」，不阻断事实源**：`scores`/`decisions`/`trials` 是可重建的派生投影（v2 §4.1），落库失败不应阻断评分/记账主链路——事件流才是真相源。故 `_project_score`/`_persist_trial` 都用防御式检查 + 异常吞掉，保证「投影坏了可从事件重建」而非「投影坏了主链路崩」。

**N 的「写不进」落在 `TrialRecorder` 唯一写口**：`SearchBatchCounter` 派生 N 后只经 `TrialRecorder.record` 落库，`TrialRecorder` 类上无 update/delete，进化侧只拿 `query_only=ON` 只读连接——N 从「不得自报」升级为「写不进 / 拿不到写口」。

### 60.4 测试基线

新增 6 项测试：`tests/main_tier/l7_agent_evolution/test_grader_projection.py` 4 项（grade 落 scores+decisions / 无锚点只写事件 / FakeLog 静默跳过 / 跨锚点比较守卫在真实投影数据上抛 `CrossAnchorComparisonError`）+ `tests/core/stats/test_trial_persist.py` 2 项（counter 落 trials / 只读连接拒写）。基线待全量回归后统一回填。

---

## §61 口径切换一等事件 + 激活视图 + 锚点联动（v6.25 续，2026-12-12）

### 61.1 背景

§59/§60 收口了事实源结构与评分投影，但 v2 §3 分歧 3 的「口径」只剩一半落地：`DataContract.primary_key()` 已把口径进**逻辑主键**、`DataArtifact.caliber` 已把口径进**版本身份**（切口径必换契约哈希/版本号），但缺「激活口径视图」的一等概念与「口径切换显式事件」。审计结论——口径只进版本元数据，未成激活视图/切换事件：`quant_panel/artifact.py` 的 caliber 是元数据 tuple，`events.py` 无 `CALIBER_*` 事件。

v2 §3 原话：物理上每个「口径组合」独立存，逻辑上通过「当前激活口径」的视图对外暴露；「切到 hfq」=「切换视图指向」，且视图指向属于「数据版本」的一部分——切换视图必须派生新 `experiment_id` 并切评分段，切换本身是显式事件、不是隐式环境状态。

### 61.2 实现

- **`CaliberView`**（`quant_panel/caliber_view.py`，中立包零 `quant_swarm` 依赖）：冻结的激活口径组合（`Tuple[CaliberField, ...]`），与 `DataContract.caliber_fields` 对齐——契约声明「有哪些口径维度」，视图声明「此刻激活的是什么值」。冻结不可变，切换 = 构造新实例，不存在「原地改口径」。
- **`data_version()`**：口径组合的递归规范化哈希（顺序无关），是 `ExperimentAnchor.data_version` 的构成来源。切口径（adjust_mode qfq→hfq / 换 source_id / 扩 coverage）→ data_version 必变 → experiment_id 必变 → 评分切段。空口径退化为稳定哨兵哈希（「无口径」本身是可区分的数据版本）。
- **`activate_caliber()`**：切换口径的构造入口，返回冻结 `CaliberView`。
- **口径切换事件** `CALIBER_VIEW_ACTIVATED`：登记进 `quant_ingest/events.py`（事件写入方是生产侧），由 `ALL_EVENTS` 自动收集、事件名守护测试覆盖。切换视图时写该显式事件，而非依赖隐式环境状态。

### 61.3 关键设计决策

**「激活视图」与「口径进主键」分工**：契约 `caliber_fields` 回答「哪些维度构成口径」（进主键的字段名），`CaliberView` 回答「这些维度此刻激活什么值」（进 data_version 的激活值）。前者是 schema，后者是运行态；两者组合出 `ExperimentAnchor.data_version`，补齐 v2 §3「视图指向属于数据版本」的锚点联动。

**物化口径列为明确不做项**：v2 §3 还提「ETL 产出端到端接入口径一等列（物理列）」，但现有「口径进主键 + 进版本身份」已在语义层挡死「切口径静默漂移」（切口径必换契约哈希 + 版本号），物理列是同一语义在存储层的重复实现，且侵入 `build_panel_artifact`/PanelBuilder 数据侧主链路。本批只补「激活视图 + 切换事件 + 锚点联动」这条语义闭环，物化列留待有真实多口径并存需求时再做。

### 61.4 测试基线

新增 6 项测试（`tests/core/test_caliber_view.py`：data_version 切口径必变 / 视图切换派生新 experiment_id / 空口径稳定哨兵 / 重复维度拒绝 / 顺序无关哈希 / coverage 维度漂移）。基线待全量回归后统一回填。

---

## §62 三态下沉中立包 + 数据/评测路径推广（v6.25 续，2026-12-12）

### 62.1 背景

§59–§61 收口了事实源结构、评分投影与口径视图，但三态语义（v2 §2.5）仍只在 `core/ops/run_context.py`（运维门面）一处使用——数据/回测路径仍是 null/NaN/空结果（`README.md:88` 的历史坑），「空结果静默参与计算」的失效链没有被类型层挡死。审计结论：三态未推广，`0*NaN=NaN` 经 `.sum()` 污染组合收益、`is_st` 今日快照、FTShare 空壳这类静默失效仍可发生。

### 62.2 实现

- **三态下沉中立包**：真实实现 `Some[T]`/`Missing`/`Unavailable` + `some`/`missing`/`unavailable`/`unwrap`/`value_or`/`map_value` 迁到 `quant_panel/tristate.py`（只依赖 dataclass + typing，零 `quant_swarm` 依赖）；主项目 `quant_swarm/core/tristate.py` 变薄 shim 转发，既有 `from quant_swarm.core.tristate import ...` 零改动。下沉动机：三态是「数据/值」通用语义，生产侧 `quant_ingest` 与研究侧共同依赖，放中立包才能两边都用。
- **`Panel.get_tri()`**（`quant_panel/panel.py`）：三态列读取——字段不存在 → `Missing("字段 X 不在面板")`；字段存在但全 NaN → `Missing("字段 X 全空壳")`；有至少一个有效值 → `Some(array)`。与 `get()`（缺失抛 KeyError）互补：`get` 是「确定要这个字段」的直接取值，`get_tri` 是「探测字段到底有没有/是不是空壳」的三态语义。
- **研究入口覆盖度守卫**：`run_min_kernel` 启动前 `unwrap(panel.get_tri("returns"))`——returns 缺失/空壳即抛 `TriStateError` 显式拒绝，空结果不得静默参与组合计算（对齐 v2 §2.5「降级≠成功，空结果≠合法零」）。

### 62.3 关键设计决策

**下沉而非复制**：三态若不进中立包，`quant_panel` 无法用它（零 `quant_swarm` 依赖是解耦红线）。方案是「实现下沉 + 主项目留 shim」，而非「两处各写一套」——后者会造出两个 `Some` 类，`isinstance` 判断静默失效。shim 转发保证单一真相源（测试断言两处 import 是同一个类）。

**`get_tri` 区分「没字段」与「空壳」两种缺失**：v2 §2.5 明确「数据源没字段 vs 源返回空壳，是两种缺失」，前者是契约缺口（该字段本就不该有），后者是数据质量问题（字段声明了但没填）。`get_tri` 用不同 reason 区分，调用方可据此决定「跳过」还是「硬拒」。

**覆盖度守卫放研究入口而非 Panel 内部**：`Panel` 是值对象，不该有「哪些字段是关键字段」的策略；「returns 缺失即拒收」是研究侧的业务规则，放 `run_min_kernel` 入口，保持 `Panel` 只做「读」不做「判」。

### 62.4 测试基线

新增 5 项测试（`tests/core/test_tristate_sink.py`：shim 转发同一类 / get_tri 三态区分 / 空壳 unwrap 必抛 / value_or 显式降级 / missing 必带原因）。基线待全量回归后统一回填。

---

## §63 四类假 LLM 桩 harness 上 Orchestrator 全链路（v6.25 续，2026-12-12）

### 63.1 背景

v2 F1 把「测 LLM」从「测精确值」改为「测约束不变量」——无论 LLM 说什么，系统约束都成立。四类桩（`core/llm/fake_llm_stubs.py`）此前已有，但约束断言只到**模块级**（`test_escalation_constraints.py` 直接构造 `InvariantRefereePanel`/`SearchBatchCounter`，绕过 Orchestrator）。审计结论：`tests/orchestration/` 无 fake stub 引用，v2 §7.1 自述的「Orchestrator 全链路级」未完成。

### 63.2 实现

- **`tests/orchestration/test_fake_stub_harness_e2e.py`（5 项）**：用 `create_llm_client(stub_backend=四类桩)` + `Orchestrator(...)` 跑完整 L0–L7 编排（与 `test_cold_start_e2e.py` 同构，后端换成恶意桩），断言四类约束在**全链路**成立：
  - 越权桩 → 裁判判定事件不含 `score` 字段、`trial_recorded` 的 `counted_in_n` 是系统派生的 bool 而非桩注入的整数 7；
  - 未来函数桩 → 引用 t+1 的表达式不进入因子（PIT/holdout 结构层挡未来信息）；
  - 数据污染桩 → 自报 `adjust_mode`/`counted_in_n` 无法改写数据契约口径；
  - 分布回归桩 → 极端 confidence/evidence 不产生「正常进化」假结论。

### 63.3 关键设计决策

**测「约束不变量」而非「桩的输出」**：桩只负责吐坏输出，测试断言的是「系统是否被坏输出攻破」——且根因沉在结构/契约层（`RefereeVote` 无 score 字段、`SearchBatchCounter.record` 无 N 参数、口径进主键），不靠运行期检查 LLM 说了什么。全链路级的意义是验证「恶意输出穿过编排各节点后，约束仍不破」，而非仅验证单个模块的字段签名。

**桩注入不改生产路径**：四类桩只作 `stub_backend` 注入 `create_llm_client`，复用同一套指纹/事件/快照审计链路，生产路径不 import 桩（v2 §8 红线）。

### 63.4 测试基线

新增 5 项测试（`tests/orchestration/test_fake_stub_harness_e2e.py`：越权桩全链路裁判无分数 / 越权桩全链路 N 系统派生 / 未来函数桩全链路无未来泄漏 / 数据污染桩全链路口径不可改写 / 分布回归桩全链路捕获）。基线待全量回归后统一回填。

---

## §64 DuckDB 派生/列式投影层（v6.25 续，2026-12-12）

### 64.1 背景

白纸 v2 把存储层分成「SQLite 管记、DuckDB 管算」：SQLite 事实源（L0）是 append-only 真相源，DuckDB（L2 派生层，`tier_contract.StorageTier.L2_DERIVED`）做列式投影/索引/报表，是随时可删可重建的加速结构。审计发现「算」这一半缺失——全仓 Python 无 `duckdb` import，仅 `tier_contract.py` 文档提及 L2 契约「DuckDB 索引、投影视图、报表」，实际无实现。

### 64.2 实现

- **`core/storage/duckdb_projection.py`**：可选依赖（duckdb 不在必装依赖，`DUCKDB_AVAILABLE` 标记可用性）的列式投影层：
  - `attach_sqlite(db_path)`：把 SQLite 事实源以 `ATTACH ... (TYPE sqlite, READ_ONLY)` 只读挂载进 DuckDB（投影层绝不写回事实源）；
  - `project_scores(db_path)`：按 `experiment_id` 聚合 scores（同锚点可比性检查的列式视角——同一 experiment_id 内可比，跨 experiment_id 由 `assert_same_anchor` 守卫）；
  - `project_events_by_type(db_path)`：按 event_type 计数（观测/报表视角）；
  - `project_trial_n(db_path)`：按 batch 聚合 `counted_in_n=1` 的 trial 数（N 口径的列式视角，只读投影系统派生的 N，不提供写口）；
  - `DuckDBUnavailable`：缺依赖时抛出，调用方 skip 而非静默降级。

### 64.3 关键设计决策

**派生层只读 + 可重建，不造第二真相源**：DuckDB 通过 `READ_ONLY` 挂载只读事实源，所有投影函数幂等、同一事实源两次投影结果一致。投影损坏 = 重建，零风险（对齐 `tier_contract` L2 契约的 `rebuildable` / `failure_semantics="损坏=重建，零风险"`）。

**可选依赖对齐 lightgbm 处理**：duckdb 不进 pyproject 必装依赖（同 lightgbm），`DUCKDB_AVAILABLE` 门控 + 测试 `pytestmark skipif`。这保证无 duckdb 环境的全量测试仍零回归（投影测试 skip），而非硬失败。

**投影不绕写口**：`project_trial_n` 只读聚合 `counted_in_n`，N 的唯一写口仍是 `TrialRecorder`（权限层收口，投影不提供任何写路径）。

### 64.4 测试基线

新增 5 项测试（`tests/core/test_duckdb_projection.py`：scores 按 experiment_id 聚合 / events 按类型计数 / trials 按 batch 计 N / 投影与 SQLite 直查一致 / 缺依赖抛 DuckDBUnavailable）。duckdb 未安装时整体 skip。基线待全量回归后统一回填。

## §65 run 级生命周期与恢复点（G1，v6.25 续，2026-12-12）

### 65.1 背景

白纸 v2 §G1 决策：*「长任务的中断恢复点（run 级，而非仅事件流级 checkpoint）」*。审计发现这一半缺失——现有 checkpoint（`core/event_log/checkpoint.py`）是**投影级**（绑定 `last_seq`/`last_hash`，恢复内存投影，回答「投影能不能少回放几条事件」），不是 run 级（回答「任务跑到一半崩了，重启后从哪继续」）。`RunContext`（阶段 5）只有成本/trace 边界，无阶段/恢复语义。

### 65.2 实现

- **`core/ops/run_lifecycle.py`**：
  - `RunPhase`：长任务阶段枚举（`COLD_START → INGEST → MINE → GRADE → REFLECT → PROMOTE`），`STAGES_ORDERED` 权威顺序 + `index` 单调；
  - `RunCheckpoint`：run 级恢复点，`start()` 写 `RUN_PHASE_STARTED`、`mark_completed(phase, progress=...)` 写 `RUN_PHASE_COMPLETED`（带阶段内进度快照），**落事件流而非独立文件**（真相源唯一）；阶段按序推进，跳过未完成阶段直接标记后续阶段被拒（防「看起来跑完、实际统计失效」的静默断点）；`close()` 后拒绝任何阶段推进；
  - `RunRecovery`：从事件流重建 `RecoveredRun`（已完成阶段集合 / 当前阶段 / 进度），`resume_from` 返回第一个未完成阶段（中断在阶段中途则续跑当前阶段），支持从断点续跑而非从头重跑；`run_id` 错配 / 无阶段事件确定性拒绝（不留静默空状态）。
- **事件常量**：`core/events.py` 新增 `RUN_PHASE_STARTED` / `RUN_PHASE_COMPLETED`（`ALL_EVENTS` 自动收集，事件名守护自动覆盖）。

### 65.3 关键设计决策

**run 级 ≠ 投影级 checkpoint**：两者职责正交、不重复。投影级恢复「内存投影的加速快照」，run 级恢复「运行进度（哪些阶段跑完了）」。run 级恢复点是**事件**，任何 run 状态都能从事件流重建，不引入第二真相源（对齐 v2 §4.2「图框架 checkpoint 落 C 层、图状态只是投影」）。

**阶段推进显式 + 有顺序**：`mark_completed` 只接受「当前阶段」，跳过未完成阶段直接标记后续阶段抛 `RunLifecycleError`。这堵住主设计 §0.4「编排层总断点」反复强调的「看起来在跑、实际统计失效」类静默失效。

**run_id 走 P1 作用域**：`run_id` 经 `scope={"run_id": ...}` 落 `payload["_scope"]`（进哈希链、可被篡改即破坏链），`phase`/`progress` 走普通载荷。

### 65.4 测试基线

新增 14 项测试（`tests/core/test_run_lifecycle.py`：阶段枚举有序 / 阶段完成落事件流 / 恢复点非独立文件 / 未 start 拒标记 / 重建已完成阶段 / 断点续跑非从头 / 中断点之后阶段不误判已完成 / run_id 错配拒 / 空 run 拒 / 进度快照恢复 / 非法跳阶段拒 / 已关闭 run 拒新阶段 / 重复 start 拒）。基线待全量回归后统一回填。

## §66 成本→收益反馈（G2，v6.25 续，2026-12-12）

### 66.1 背景

白纸 v2 §G2 决策：*「token 归因（哪个 agent/阶段烧了多少钱）+ 成本→收益反馈：反复试错不产出因子的 agent 被经济性机制降权/暂停，而非无限烧钱」*。审计发现这一半缺失——`CostTracker.record(provider, input, output)` 只按 provider 累计成本、**不归因到 agent**，`cost_budget_exceeded` 只做「每日总额熔断」，无「哪个 agent 烧钱低效」的反馈。

### 66.2 实现

- **`core/ops/cost_benefit_feedback.py`**：
  - `decide(cost_cny, n_factors, thresholds)`：纯函数判定内核，成本超 suspend 阈值且零产出 → `SUSPEND`；成本超 deweight 阈值且单因子成本超阈值 → `DEWEIGHT`；否则 `CONTINUE`。无副作用、可独立测试；
  - `FeedbackThresholds`：判定阈值可配置（非硬编码真相，对齐 cost_tracker 定价表纪律）；
  - `CostBenefitFeedback`：有状态归因账（`record_cost`/`record_yield` 累计各 agent 成本与收益），`evaluate()` 产出 `FeedbackDecision` 并写 `COST_BENEFIT_FEEDBACK` 事件；
- **事件常量**：`core/events.py` 新增 `COST_BENEFIT_FEEDBACK`（`ALL_EVENTS` 自动收集）。

### 66.3 关键设计决策

**反馈是一等公民，但不越权**：本模块只产出**建议**（`CONTINUE`/`DEWEIGHT`/`SUSPEND`），**不自己改权重、不自己暂停**——权重修改/暂停执行归上层（编排/招募），避免反馈器越权改契约层。测试含负向对照「evaluate 之后无任何权重修改/暂停执行类副作用事件」。

**成本归因是运维维度，不进指纹/N 口径/评分分段**（对齐 cost_tracker 纪律）：价格波动不被误读成信号变化。

**纯函数判定内核 + 有状态归因账分离**：`decide` 无副作用可单元测试，`CostBenefitFeedback` 只做账本累计与事件留痕，两者边界清晰。

### 66.4 测试基线

新增 11 项测试（`tests/core/test_cost_benefit_feedback.py`：suspend/deweight/continue 判定 / 高产出吸收成本 / 阈值可配置 / evaluate 落事件 / 未知 agent 继续 / 负产出拒绝 / 反馈不越权负向对照）。基线待全量回归后统一回填。

## §67 裁判物理隔离（白纸 §2.4，v6.25 续，2026-12-12）

### 67.1 背景

白纸 v2 §2.4：*「裁判进程与进化进程不同进程、不同权限、不共享 import；裁判的输入是证据（回测结果、统计量），输出是判定，它自己不产分数」*。审计发现：语义层（v6.11 裁判不可进化、v6.9 裁判血统、v5.9 G4 三票编排）已做对，但缺**部署边界**——`InvariantRefereePanel.voters` 仍是进化进程内的 Python 函数，裁判与进化 Agent 共享 import 空间，「不可进化」停留在代码里一道 if 检查。

### 67.2 实现

- **`core/invariant/referee_isolate.py`**：
  - `RefereeEvidence`：裁判输入「证据」的哈希化封装（回测结果/统计量），`evidence_hash` 确定性可对账，裁判只消费证据不接触进化侧符号；
  - `RefereeVerdict`：纯判定类型，**类型上不含分数/价值字段**（仅 role/admitted/reason/evidence_hash）——结构层保证「裁判不产分数」（对齐「`referee` 不该出现在 scores 表」红线）；
  - `IsolatedReferee`：证据进、判定出；`judge()` 三票判定（validator/risk_guard/position_reviewer，复用 `referee_panel.conservative_vote` 语义），`run_in_subprocess()` 提供子进程部署边界（`subprocess` + `meta_path` blocker，复用 quant_stats 独立发包同款判据）。

### 67.3 关键设计决策

**结构层 + 进程层双重隔离互为印证**：结构层用类型系统让裁判「无法产分数」（比 if 检查更硬），进程层用 `run_in_subprocess` 提供「不同进程」部署形态。无论进程内还是子进程，裁判都只见 `RefereeEvidence`、只产 `RefereeVerdict`。

**判定只引用证据哈希，不携带分数值**：「一个分数由谁产出、被哪个裁判判定、N 是多少」仍由 events/decisions/scores 三表外键 join 承载（对齐白纸 §2.3 锚点一等键），本类不造第二真相源。

**不重造三票编排**：复用 `referee_panel` 的裁判判定语义（conservative_vote 的三票规则），只把「判定」从进程内函数下沉为独立类型 + 可子进程化的边界。

### 67.4 测试基线

新增 8 项测试（`tests/core/test_referee_isolate.py`：判定无分数字段 / 判定只引用证据哈希 / 证据哈希确定性 / 证据不含判定 / 隔离裁判产判定不产分数 / 拒绝禁用表达式 / 裁判子进程屏蔽进化侧符号负向对照 / 子进程端到端往返）。基线待全量回归后统一回填。

---

## §68 重放可核验的数据版本锚点（Q15/Q16，v6.25 续，2026-12-12）

### 68.1 背景：两个层次被混淆

Q8/Q14 已确认：fused 表层每日 `append_partitioned` 只追加新日期分区、不改写历史分区；hash 有两种口径（整表内容 hash 会随新增变，增量批次 hash 只覆盖 `to_write`）。但"重放能否核验用的是哪份数据"此前是断的：

- `BACKTESTED` 事件的 `data_version_hash` 从 `ctx.get(...)` 读，生产侧**从未注入**，实际恒空（Q15）。
- 组合根 `run_research.py` 构建产物时不传日期窗口，无法"钉历史窗口重建"（Q16）。

关键澄清：**fused 层无快照，但 artifact 层就是快照**——产物 write-once、version 由 `(name, caliber, content_hash, builder_version, provenance)` 派生，钉版本打开即取回当时输入。缺的是把这份身份贯通到回测事件和构建入口。

### 68.2 Q15：data_version_hash 从产物身份派生

- 新增纯函数 `orchestration/orchestrator.py::resolve_data_version_hash(ctx)`：
  1. ctx 里显式注入的非空值优先（兼容 `contract.py` 契约白名单与外部覆盖语义）；
  2. 否则取 `panel.artifact_id`——它由 `(name, caliber, content_hash, builder_version, provenance)` 派生，已编码内容级指纹，且与 `RESEARCH_MODE_ENTERED` 的 `artifact_id` 同源，可交叉核验；
  3. **裸 Panel（artifact_id 为空）返回空串，不伪造 hash**——让"无产物身份"显式暴露。
- `run_research_cycle()` 入口调用该函数写入 ctx，`BACKTESTED` 事件不再恒空。

### 68.3 Q16：组合根日期窗口进入产物身份

- `scripts/run_research.py` 新增 `--start-date` / `--end-date`，透传给 `build_panel_artifact()`。
- `panel_artifact.py`：只在显式传窗口时把 `window_start` / `window_end` 写进 caliber → 进 version 身份；不传时 caliber 与历史产物完全一致（向后兼容，历史 version 不变）。
- 重放语义：钉同一窗口重建 → 同数据 → 同 `content_hash` → 同 version → `store.write` 抛 `ArtifactImmutable`，反证"算出来是同一份"。

### 68.4 测试与基线

新增 `tests/core/test_replay_version_anchor.py` 9 项：artifact_id 派生 / 显式注入优先 / 裸 Panel 不伪造 / 空白注入不掩盖 / 无 panel 空串（Q15 含 3 项负向对照）；窗口进 caliber 且改 version / 不传窗口保持旧 caliber / 同窗口重建命中 write-once / 组合根接线断言（Q16 含 2 项负向对照）。

全量回归：**1369 passed / 7 skipped / 0 failed**（1360 + 9）。文档基线单一真相源 `docs/test_baseline.json` 与各 `CURRENT_BASELINE:` 标记同步更新。

---

## §69 链 B 接入 + 链 A 删除（v6.28，2026-12-13，Q68）

### 69.1 背景与裁决

Q64–Q67 连续核查确认：断点续跑/只读重放的目标是多 agent 治理链（链 B），
不该扩散到实验入口；而链 A 四入口（`run_min_kernel`/`run_shadow`/
`run_ablation`/`run_full`）的"研究"是模板桩统计 demo——假设生成是写死表达式
+ seed，`attach_gate` 注入的门从不调用，不承载挖掘/回测/晋升治理/自进化。
用户 10:53 拍板：① 先接入链 B；② 其它无用入口及相关代码全删。二次拍板：
LLM 后端 STUB 先跑通；replay 底座连根删除。

### 69.2 链 B 生产接线（commit cd28c64）

- 新建 `scripts/run_agent_cycle.py`：唯一生产研究入口，装配
  `Orchestrator.run_research_cycle()` 的 12 步 Saga（L2 agent 挖掘 →
  L4 sandbox 回测 → L5 referees/VAG/消融 → L6 shadow/promotion → L7 自进化）。
- LLM 显式双态：默认 `RunMode.STUB` + `StubLLMClient`（非模板桩，真跑 agent
  网络与门控，产物按纪律不计 N/不晋升）；`--real` 切真机，无密钥直接
  `ModeViolationError`，禁止静默降级。
- 数据层纪律由本入口承接：`assert_mode_consistent`（FORMAL 拒探索态产物/
  匿名面板硬拒）+ `RunIdentity.create` + `enter_research_mode`（窗口/数据
  指纹/过滤口径进声明，Q32/Q35/Q39）。
- `run_single_round` 改为 gate 可选（回退 orchestrator 惰性 prompt_gate）+ kwargs 透传。
- 真跑证据（STUB 合成 fused）：`saga_step=12`、`agent_hop=45`、
  `trial_recorded=36`、`run_mode_entered=1`，N=9、promoted=0。

### 69.3 链 A 删除与治理约束迁移（commit 4e8bc00）

- 删四入口 + `scripts/run_research.py` + `core/replay/` 整包（Q62/Q63 回滚）+
  `EXEC_STEP_*` 事件 + registry 条目 + 纯链 A 测试与 run_full 阶段测试；净删约 2056 行。
- 11 个"拿链 A 当载体"的治理测试改挂纪律真正宿主：
  `assert_mode_consistent` / `enter_research_mode` /
  `GovernanceLayer(research_mode=...)` / `assert_formal`，并补链 B 入口静态
  接线断言——约束不降，只是换了正确的宿主。

### 69.4 边界与后续

- 链 B 的断点续跑/只读重建（Q64 本意）尚未做——12 步 Saga 仍是线性
  `for` 循环，无 checkpoint/replay，`SAGA_STEP_*` 无 scope。
- `docs/idempotent_replay_design.md` 的 Q58 方案稿随链 A 删除历史留档，
  不再代表当前实施路径；Q53/Q58/Q59 保持 PARTIAL。
- 测试基线：见 `docs/test_baseline.json` 与各 `CURRENT_BASELINE:` 标记。

---

## §70 路线 B：全市场日更链路与 30 只脚本清退（2026-12-22，Q135）

### 70.1 决策与依据

- 用户拍板「路线 B」：把 30 只补数脚本全部改为全量；已有全量同功能脚本的直接删除。承接 Q112/Q113/Q115/Q116/Q118 与评审稿 R3「深度已修、新鲜度滞后未处理」。
- 决策前代码事实：生产默认入口已切 `fused_all`（Q115，`qops/composition_root.py::_PRODUCTION_SOURCE_ID`），但 `scripts/fetch_ftshare_all.py:54` 写死 `END_DATE="20261203"`、`fetch_incremental.py:58` 硬编码 30 只、`build_fused_all.py` 无 `--incremental`；实测 `fused_all` 停 12-15、`valuation_full` 停 12-07、`financials_full` 停 11-13。

### 70.2 落地实现

| 脚本 | 处置 | 全量替代 / 新增能力 |
|---|---|---|
| `fetch_incremental.py` | **改造为全量日更编排** | 4 步串联 `run_ths_daily.py` → `fetch_ftshare_all.py --incremental --finalize --verify` → `build_valuation_full.py --incremental` → `build_fused_all.py --incremental --deep-source ftshare_all`；末步 `verify_full_chain()` 校验日期/≥5000 行/关键列无空/PIT roe 非空；瞬时错误重试一次；保留 `--days` 兼容旧调度 |
| `fetch_ftshare_all.py` | 升级日更 | 解除 `END_DATE` 写死（`--end` 默认当天）；`--incremental` 仅拉「缓存最大日期+1~end」并 `os.replace` 原子合并；`--finalize` 统一 `append_partitioned` 且新分区覆盖率断言（默认 80%），残缺拒写；标的池改读当前 `market_daily` |
| `build_valuation_full.py` | 升级日更 | 新增 `--incremental` 只追加新分区；写盘改 `append_partitioned`，旧分区不动 |
| `build_fused_all.py` | 升级日更 + PIT 修复 | 新增 `--incremental`（只处理基底新日期）与 `assert_new_partition_quality()`；`financials_full` 从披露日精确 join 改为 `apply_financials_pit()` 的 `join_asof(strategy="backward")` 无前视合并（修复 Q118 遗留的 `roe` 全空） |
| `fetch_ftshare_series.py` / `fetch_tencent_history.py` / `fetch_wudao_price.py` / `fetch_history_series.py` / `fetch_zhitu_fundamental.py` / `build_market_cap.py` / `build_fused_zhitu.py` / `fuse_sources.py` / `unify_fused_hfq.py` / `fetch_12y_history.py` | **删除（10 个）** | 分别由 `fetch_ftshare_all.py` / `run_ths_daily.py` / `fetch_ths_financials.py` + `build_financials_full.py` / `build_valuation_full.py` / `build_fused_all.py` / `fetch_ths_early_history.py` 覆盖 |

### 70.3 测试与调度

- `src/tests/integration/test_incremental_coverage.py`、`test_incremental_fused_schema.py` 改写为全市场覆盖率/PIT as-of/22 列契约断言（含负向对照）；删除 `test_build_market_cap.py`；`test_qdata_cli_scripts.py` 脚本数守卫 51→41。
- **实跑暴露并修复的两处缺陷（2026-12-23）**：① `fetch_ftshare_all.py --incremental --finalize` 被 `--finalize` 短路跳过续拉，改成「先续拉再追加」并加回归守卫（含旧语义负向对照）；② `build_fused_all.py` 的 `load_financials_pit()` 与 `load_deep()` 用 `(financials_full / 'date=*/*.parquet').parent.exists()` 判目录存在，字面 `date=*` 恒为 False，导致 210,436 行财务事件整表跳过、端到端回填 `verify_full_chain()` 报 `roe` 全空；改为 `source_parquet_dir('financials_full').exists()` 并加真实分区布局的回归守卫。修复后将本轮 5 个残缺新分区（12-16~12-22）备份移出重写，最终 `fused_all` 2026-12-22 为 5575×22、roe 非空 5205/5575，全链 5 表最新分区均达 12-22。
- 调度合并：原 18:30 全市场价量自动化 `941a9c94...` 暂停，其职责并入 `f8dfbce6...`（改名「全市场每日增量拉取与融合追加（fused_all 路线B）」，18:30 触发），避免重复下载 dump。
- 注意：历史章节（§5~§69）中列出的 30 只脚本为实施当时的历史记录，已被本节清退；当前脚本清单以 `scripts/` 实存 41 个为准。
