# 12 步 Saga 非幂等动作设计稿（Q72 出稿；Q79 骨架、Q80 LLM 读回、Q81 N 计数拦截、Q82 事件唯一索引、Q83 B 类工具接线、Q84 三处 context 恢复入口自动注入、Q85 C 类 FSM·skill·记忆接线已实施；§5 六步全部落地）

> **实施进度（2026-12-13，Q79 + Q80 + Q81 + Q82 + Q83 + Q84 + Q85）**：
> - §5 第 1 步「Effect 记账骨架」**已落地**（Q79）：`core/effect/` 三模块
>   （key / event_meta / state）+ 24 项断言（`test_effect_ledger.py`）。
> - §5 第 2 步「A 类 LLM 读回」**已落地**（Q80）：`core/effect/llm_replay.py`
>   （同源判定纯函数）+ `AuditedLLMClient` 可选 `replay_context` + 10 项断言
>   （`test_llm_effect_replay.py`）。命中读回不重复计费、RESUME 写 EFFECT_REPLAYED、
>   READ_ONLY 零 append、provider 变更换键重做留痕。
> - §5 第 3 步「C 类 N 计数拦截」**已落地**（Q81）：`core/effect/trial_replay.py`
>   （同源判定纯函数）+ `GovernanceLayer` 可选 `replay_context` + 11 项断言
>   （`test_trial_effect_replay.py`）。命中从 TRIAL_RECORDED 事件 payload 读回
>   TrialRecord、不增 N 不重复 append；`_effect` 并入同一次 append（原子性）；
>   READ_ONLY 未命中抛停、跨 run 隔离、mode/impl_fp 进键。
> - §5 第 5 步（D 类部分）「事件 Effect 唯一索引」**已落地**（Q82）：
>   `SqliteEventLog` 加表达式 partial 唯一索引 `idx_events_effect_primary`
>   （只对 `_effect.replayed=0` 的 primary 生效，replay 审计事件复用同键不冲突）
>   + append 事务内预检抛 `DuplicateEffectError` + 8 项专属断言
>   （`test_effect_unique_index.py`）。
> - §5 第 4 步「B 类工具 Effect 接线」**已落地**（Q83）：`core/effect/tool_replay.py`
>   （同源判定纯函数）+ `ToolExecutor` 可选 `replay_context` + 14 项断言
>   （`test_tool_effect_replay.py`）。首跑 `_effect` 原子并入 TOOL_COMPLETED；
>   RESUME 命中复用既有三选一（`_replay()`）并写 EFFECT_REPLAYED；READ_ONLY
>   命中读回固化 output 零 append、未命中抛停。
> - **恢复入口自动注入（Q84）** **已落地**（默认零行为变更）：`core/effect/recovery.py`
>   `ReplayContexts` 一次 fold 出 `ExecutionState`，同一 state/run_id/mode 装配
>   LLM/Trial/Tool 三处 context（杜绝三份真相）；`run_agent_cycle.py` 新增
>   `--replay-mode {off,RESUME,READ_ONLY}` + `--resume-run-id`，非 off 时装配并
>   自动注入（`build_llm` 收 llm_context，`Orchestrator` 收聚合并把 trial/llm
>   context 下传惰性组件）；READ_ONLY 无源 run 显式拒绝。端到端实测：首跑落
>   95 LLM + 36 STATE_WRITE effect，同 run_id 恢复命中 131 项、LLM/trial 事件
>   零重复、llm_call_redo=0。+13 项断言（test_replay_contexts.py 9 +
>   test_replay_entry.py 4）。
> - **§5 第 5 步 C 类 FSM/skill/记忆接线（Q85）** **已落地**（默认零行为变更）：
>   `core/effect/state_replay.py` 通用判定层（StateWriteReplayContext /
>   `begin_state_write` 三分支 / 命中即跳过，C 类无读回值）；三组件各加可选
>   `replay_context`：`FactorLifecycleManager`（FSM_OP，键=fid+to_state，命中保留
>   内存推进、只抑制 FACTOR_STATE_TRANSITION append——本类无 rebuild）、
>   `SkillStore`（SKILL_OP，三态写口）、`SessionManager`（MEMORY_OP，三层记忆）。
>   `ReplayContexts.state_write_context` 与 llm/trial/tool 共享同一 state，
>   `Orchestrator._ensure_defaults` 惰性构造三组件时下传。+23 项断言
>   （test_state_write_replay.py 10 + test_state_write_wiring.py 13）。
>   **e2e 两处纠偏**：① 记忆键不可用 item 内容哈希（统计值变→键变→永不命中，
>   实测 memory_recorded 3→6）；② session_id 不进键（chain-B 恢复每轮新建随机
>   session_id，含它必不命中），改用 run 级稳定身份 (layer, round_idx, role,
>   proposal_id, skill)，per-run 隔离由 run_id scope 保证。最终 e2e：首跑 95
>   LLM + 36 trial + 3 memory effect，同 run_id 恢复命中 134 项、三类事件零新增。
>   全量 **1491 passed / 6 skipped / 0 failed**。
> 六步共同口径：读回/拦截仅在显式注入 `replay_context` 时生效——**默认**
> `run_agent_cycle.py --replay-mode off` 不注入、Saga 12 步本体未改、真跑行为不变；
> 只有显式 `--replay-mode RESUME/READ_ONLY` 才走 Q84 恢复装配。唯一索引是
> **全局 D 类防线**（不依赖 context，所有带 `_effect` 的 primary 事件受约束）。
> **顺序说明**：用户 20:00 直接指定「第 4 步事件唯一索引」，实际索引属 §5 第 5 步
> 的 D 类部分，已于 Q82 实施；随后 20:15 用户「第四步」补齐真正的第 4 步
> （B 类工具 `ToolExecutor` 接线，Q83）。随后 20:45 用户「三处 replay_context
> 也一起接上，恢复自动注入」，落为 Q84（§5 第 1–4 步的 context 由组件层接进
> 真恢复入口）。随后 21:00 用户「接着把 §5 第 5 步的 C 类 FSM 接线做了」，
> 落为 Q85（C 类 FSM/skill/记忆三组件接线）。**§5 六步至此全部实施完毕**。
> 下方正文除 §5 标注外保持评审稿原貌。

> **触发**：用户 2026-12-13 12:00 指出「设计都没有完成，为什么着急先跑，触发点也很明确，llm 调用、工具执行结果、外部系统交互等非幂等的动作」。推翻 Q69/Q71 的「等真机跑出损失再补」——非幂等动作是**设计事实**，链上客观存在就该在设计里处理，与跑不跑无关。
>
> **本稿状态**：设计稿，供评审。**未改任何生产代码**。所有事实均逐行核查 `orchestrator.py:783-1791`，标注行号；推论与设计方案单独标 `[设计]`。
>
> **适用对象**：链 B = `orchestrator.run_research_cycle()` 的 12 步 Saga（`orchestrator.py:450-476` 注册）。链 A 四入口已于 Q68 删除。

---

## 1. 设计公理（沿用既有红线）

1. **真相源唯一**：append-only 事件流是事实源；checkpoint / 投影 / 快照是可丢弃的加速结构（Q70 分层：事件流 SQLite、checkpoint 与 state 投影 `.checkpoints/*.json`、LLM 快照 `.snapshots/*.json` 事件流只记 ref）。
2. **Effect 外提 + 内容寻址键 + 双模式同源**（Q58 白板三原则）：每个不可自动重算的动作 = 一个 Effect，键 = hash(操作类型 + 规范化参数 + 实现版本 + provider 版本)，不按"第几步"判重；只读重建与断点续跑是同一个 fold，唯一区别是"未命中 Effect 时怎么办"。
3. **N 不可倒退**：补偿只迁移状态，绝不冲销 N（`orchestrator.py:425-434` 硬失败守卫）；FDR 分母不可污染。
4. **不改 Saga 线性语义**（Q69）：12 步是有因果依赖的顺序补偿事务，并行化会破坏 FDR 口径与补偿链；设计是在线性链外挂 Effect 记账，不是把链改成 DAG。
5. **无隐式行为**：重放策略必须显式声明，未声明者按最保守处理（沿用 `ToolReplayPolicy.UNREPLAYABLE` 默认）。

---

## 2. 12 步非幂等动作清单（代码事实）

记号：**[P]** 纯计算可重算 / **[E]** 写事件（append-only，可审计） / **[I]** 不可自动重算的副作用（LLM / 工具 / 外部系统 / 计数落库）。

| # | 步骤 | 代码位置 | 动作 | 分类 | 重复执行的真实后果 |
|---|---|---|---|---|---|
| 1 | `l0_freeze_and_invariants` | 783-840 | `gov.start_round`；`commit_grading`（注释称幂等，重复提交会被拒）；`register_initial`（只注册一次）；写 `PARAMS_COMMITTED`/`INVARIANTS_VERIFIED`/`CONFIG_VERSION_REGISTER_FAILED` | E + 幂等守卫 | 重复写事件；底层已有幂等拒绝，靠 `except` 吞掉 |
| 2 | `l1_research_policy` | 843-881 | `ResearchPolicy.compute`、`policy_input_builder.build`、`budget_split.allocate`；写 `BUDGET_ALLOCATED`/`DIRECTION_SELECTED` | P + E | 纯计算可重算；事件重复 |
| 3 | `l1_narrator` | 884-907 | `narrative_intake.collect` 产叙事+commitment；无直接写事件 | P | 若输入相同可重算；产物是 hid/commitment |
| 4 | `l1_proxy_screen` | 943-997 | `proxy_screener.screen`；**`gov.record_trial(PROXY_SCREENED)`**；写 `PROXY_SCREENED` | P + **I(N/落库)** | `trial_counter.py:132` `idx=len(trials)+1`，**无 hid 去重** → 重跑重复计数、重复写 trials 表 |
| 5 | `l2_agent_coding` | 1000-1095 | `MultiAgentNetwork.run` 每 narrative 建 5+ agent（analyst×2/debate×2/codegen，可加 planner）各发 LLM；Learnings/session 注入；**`record_trial(L2_ENCODED)`**；写 `L2_ENCODED`/`CODEGEN_FAILED` | **I(LLM)** + **I(N)** + E | 真机重复计费；`SnapshotStore` 快照在写但 **replay 未读回**；N 重复计数 |
| 6 | `l4_sandbox_and_backtest` | 1098-1142 | `sandbox.check`；`FactorEvaluator(panel, executor=...).evaluate`（executor 可为 Docker/Subprocess 隔离执行）；**`record_trial(BACKTESTED)`**；写 `BACKTESTED` | P/effectful 工具 + **I(N)** | executor 外部执行重复；N 重复计数；`core/tool/contract.py` 的 pure/effectful 三选一 **Saga 主链零调用** |
| 7 | `l5_invariant_referees` | 1189-1211 | `InvariantRefereePanel.evaluate`（裁判不可进化，纯判定）；写 `FACTOR_REFEREE_REJECTED` | P + E | 可重算；需注意裁判结果不可被"进化"（红线） |
| 8 | `l5_vag_gate` | 1214-1255 | `VaGGate.evaluate` + `_collect_pool`（读 FactorMemory 投影）；无直接写事件 | P | 可重算，但依赖投影 state（须与重建 state 一致） |
| 9 | `l5_ablation` | 1327-1391 | `run_ablation`（或注入 `ablation_fn`）；写 `ABLATION_DONE` + `factor_memory.apply_event(ev)` | P + E | 可重算；事件重复会导致 FactorMemory 投影重复应用（需验证幂等） |
| 10 | `l6_shadow` | 1394-1432 | `lifecycle.start_shadow`（FSM 状态迁移）；写 `RETRACTED`/`SHADOW_STARTED` | **I(FSM 外部状态)** + E | 重复 `start_shadow` 可能非法迁移或重复迁移；FSM 状态须同源重建 |
| 11 | `l6_promotion` | 1435-1533 | `skill_store.draft/accept/commit`（经核查**全落事件流**，非外部 DB）；`lifecycle.promote` + 循环检测；`factor_memory.apply_event`、`lineage_graph.apply_event`；写 `PROMOTED`/`SHADOW_ENDED` | **I(FSM)** + E | 重复 promote 触发循环检测熔断（`_guard_transition_cycle`）；skill_store 事件重复 |
| 12 | `l7_evolution_tick` | 1693-1773 | `evolution_tick_fn`；`drift_sentinel.evaluate`；`prompt_gate.finalize_due`；`_l7_learning_write_cycle` → `QuarterlyReflector.reflect` **真调 LLM**（`orchestrator.py:1641-1648`）；三层记忆 `append_session_memory`/`append_working_memory`/`append_long_term_memory` 写入 | **I(LLM)** + **I(外部记忆写)** + E | 真机重复计费；记忆重复追加；Learnings/提案重复 |

### 2.1 非幂等动作归并成四类

- **A 类 · LLM 调用**：步骤 5（L2 多 agent，5+ 请求/narrative）+ 步骤 12（L7 reflector）。现有底座：`AuditedLLMClient` 默认带 `SnapshotStore`（`audited_client.py:97`），req/resp 快照落盘；零隐式重试（`:115`）。**缺口**：链 B 没有读回路径。
- **B 类 · 工具/隔离执行**：步骤 6（`FactorEvaluator` + 可选 Docker/Subprocess executor）。现有底座：`core/tool/contract.py:30-39` 已定义 pure/effectful 与三选一重放语义（默认 `UNREPLAYABLE`），`ToolExecutor._replay()` 已实现。**缺口**：Saga 主链零调用。
- **C 类 · 外部状态写**：步骤 10/11（FSM `start_shadow`/`promote`）、步骤 12（三层记忆写）、步骤 4/5/6 的 `record_trial` 落 SQLite trials 表（`trial_recorder.py:35`）。
- **D 类 · 事件 append**：全部 12 步。append-only 是事实源设计本身，重复写不是"重复副作用"而是"重复事实"——必须靠 Effect 键在**写入前**拦截，不能靠事后删事件（红线）。

---

## 3. 每类 Effect 的幂等键与重放语义 `[设计]`

### 3.1 Effect 键通用构造

```
effect_key = sha256(canonical_json({
    "kind": <LLM | TOOL | STATE_WRITE | EVENT_APPEND>,
    "op": <具体操作，如 "llm.complete" / "lifecycle.promote" / "gov.record_trial">,
    "scope": {"run_id": ..., "round_idx": ..., "hid": ..., "batch_id": ...},
    "params": <规范化入参，排除时间戳/随机种子等噪音>,
    "impl_fp": <实现版本哈希>,
    "provider_fp": <provider + 服务端实际版本；确定性角色留空>,
}))
```

- 键里**不含 step 序号**——同一操作在恢复后仍映射到同一个键（Q58 内容寻址）。
- `scope.run_id` 解决 Q56 的 `SAGA_STEP_*` 无 scope 缺口：恢复/只读都按 run_id 过滤。

### 3.2 A 类 · LLM 调用

| 面 | 设计 |
|---|---|
| 命中条件 | 相同 `effect_key` 且事件流有 `LLM_CALL_COMPLETED(resp_ref)` 且 `SnapshotStore.load(ref)` 成功、`resp_fp` 校验通过 |
| Resume | 直接读回 response，**不重新发请求、不重新计费**；写一条 `EFFECT_REPLAYED(kind=LLM)` 标记本步命中 |
| Read-only | 同样读回，但**不写任何事件**（零副作用）；若未命中则停止并标记"未发生"，绝不发请求 |
| 未命中窗口（请求已发、响应未落盘就崩） | **重做**（Q61 拍板，Q75 再次确认为「唯一解」）；接受重复计费，写 `LLM_CALL_REDO` 显式留痕，禁止静默 fallback。不引入 pending 预占事件（那会把窗口变成第三个状态，无收益） |
| 键的 provider 维度 | `provider_fp` 必须进键——换 provider 或服务端版本 = 不同 Effect，不复用旧响应（provider 纪律） |
| 落点 | 响应正文 `.snapshots/*.json`（沿用 `SnapshotStore`）；事件流只记 `resp_ref` + `resp_fp` |

### 3.3 B 类 · 工具/隔离执行

| 面 | 设计 |
|---|---|
| 命中条件 | `ToolExecutor._replay()` 的三选一：`pure` 重算；`idempotent_key` 查 `executed_record` 读回；`executed_record` 命中读回；`unreplayable` 拒绝 |
| 接线 | 在 `_l4_sandbox_and_backtest:1117` 调 `_compute_metrics` 前，把 `expr + panel.contract_hash + data_version_hash` 作为 `ToolFingerprint`，走 `ToolExecutor.call(..., replay=恢复模式)`；**不新造语义**，复用 `core/tool/executor.py` 已有实现 |
| 默认 | 未声明 replay policy 的工具按 `UNREPLAYABLE` 保守拒绝（现有默认已是如此） |
| 落点 | 工具调用与结果落事件流（现有 `TOOL_CALL_COMPLETED`）；重放命中写 `EFFECT_REPLAYED(kind=TOOL)` |

### 3.4 C 类 · 外部状态写（N 计数 / FSM / 记忆）

这是**最危险的一类**——`record_trial` 无 hid 去重（`trial_counter.py:132`），重跑直接污染 FDR 分母。

| 子类 | 幂等键 | Resume 命中 | Read-only 命中 | 落点 |
|---|---|---|---|---|
| `gov.record_trial` | `(batch_id, hid, screening_level, narrative_hash, policy_hash)` | 读回原 `TrialRecord`，**不再 insert trials 表、不增加 N** | 读回并展示，不写 | 原 `TRIAL_RECORDED` 事件 + `trials` 表；Effect 索引用 `effect_key→event_ref` |
| `lifecycle.start_shadow/promote` | `(fid, 目标状态)` `[实施修正 Q85]` | 跳过状态迁移写口（抑制 FACTOR_STATE_TRANSITION append，保留内存推进——本类无 rebuild） | 展示迁移，未命中抛停零 append | 事件流 `FACTOR_STATE_TRANSITION`（`factor_lifecycle.py`，实码无 `LIFECYCLE_*`） |
| `skill_store.draft/accept/commit` | `(fid, 目标状态)` `[实施修正 Q85]` | 已有事件存在则跳过 append（状态机自身幂等，内存推进无害） | 展示状态，未命中抛停零 append | 事件流 `SKILL_DRAFT/ACCEPTED/COMMITTED`（`skill_store.py`，全落事件） |
| 三层记忆 `append_*` | `(layer, round_idx, role, proposal_id, skill)` `[实施修正 Q85]` | 读回命中不重复 append | 展示，未命中抛停零 append | `MEMORY_RECORDED`（`SessionManager`，非已弃用 `SharedMemory`） |
| `commit_grading`/`register_initial` | `(config_kind, content_hash)` | 底层已幂等（注释确认），靠 Effect 键提前拦截重复调用 | 展示 | 事件流 |

`[实施修正 Q85]` 三处键按实码纠偏（详见 §5 第 5 步 Q85 段）：设计稿早期写
`LIFECYCLE_*` / `SharedMemory` / 记忆键含 `session_id` 均与实码不符——FSM 真实事件
是 `FACTOR_STATE_TRANSITION`，记忆走 `SessionManager`，且 chain-B 恢复每轮新建
随机 session_id，含它必不命中；round_idx 在 item 内、非方法参数，故走稳定身份
(layer, round_idx, role, proposal_id, skill)，per-run 隔离由 run_id scope 保证。

`[设计]` 关键取舍：**不给 `TrialCounter` 加 hid 去重**——那会改变 N 的统计语义（同 hid 不同阶段是有意义的多次试验）。幂等放在 Effect 记账层：重放时压根不调 `record_trial`，而不是让 `record_trial` 自己判断"这个 hid 见过"。

### 3.5 D 类 · 事件 append

| 面 | 设计 |
|---|---|
| 原则 | 事件流是事实源，不删不改；**在写入前用 Effect 键拦截重复**，而不是事后去重 |
| 机制 | 每个 `event_log.append` 携带 `scope={"run_id":..., "effect_key":...}`；`SqliteEventLog` 对 `(effect_key)` 建唯一索引，重复 append 抛 `DuplicateEffectError`（显式失败，不静默丢） |
| 补偿事件 | 补偿仍是追加事件，带 `compensated_by` 指向原 Effect；不冲销 N（Q69/红线） |
| 与现有代码差异 | 现有 `SAGA_STEP_*` 只带 step/batch/round，无 run_id scope；本设计统一补 run_id + effect_key |

`[实施修正 Q82]` 上表"scope 携带 effect_key"是评审稿措辞；实际落地按第 1 步已定口径——
`effect_key` 走 payload 保留键 `_effect`（`Event.SCOPE_FIELDS` 不接受 effect_key，且顶层
字段脱离哈希链），`run_id` 走 `_scope`。唯一索引因此是**表达式 partial 索引**（见 §5 第 5 步），
而非对独立列建索引。原则（写入前拦截、Q77 硬失败）不变。

`[设计]` 兼容口径（Q74 用户拍板）：本项目是 **greenfield 白板**，不存在需要兼容的生产历史库（仓内只有 `.jsonl` 样例与测试事件库）。**直接对 effect_key 建唯一索引**，不写 migration、不做"新库启用/老库忽略"双轨；§6 原兼容顾虑作废。新增字段与索引属一次到位的 schema 定义，不是对存量数据的行为变更。

---

## 4. 双模式同源：恢复与只读重建共用一次 fold `[设计]`

```
replay(run_id, mode):
    state = ExecutionState.from_events(event_log, run_id)   # 投影：effects[key]→{fp,event_ref} / cursor / progress
    for step in SAGA_STEPS:                                  # 保持线性顺序
        effects = extract_effects(step, state.inputs)        # 纯函数，列出本步要做的 Effect
        for eff in effects:
            hit = state.effects.get(eff.key)
            if hit and verify_fp(hit, eff):
                yield replayed(eff, hit)                     # 两种模式都读回
            elif mode == RESUME:
                result = execute(eff)                        # 真正发 LLM/跑工具/写状态
                append_event(eff.key, result)                # 落事件（含 resp_ref / tool_result / state_ref）
            elif mode == READ_ONLY:
                yield not_executed(eff)                      # 停止 + 标记，零副作用
        advance_cursor(step)
    return state
```

- **只读重建**：`event_log` 句柄类型层拒绝 `append`（沿用 Q61 `ReadOnlyEventLog` Protocol 思路）；没有 checkpoint 时全量 fold，有 checkpoint 时 `verify_checkpoint` + `replay_from` 加速。
- **断点续跑**：从 `state.cursor` 指向的步骤继续；已完成的 Effect 命中读回，未命中的执行。`RunCheckpoint.resume()` 的 `RUN_PHASE_RESUMED` 语义平移到 step 级。
- **state 落地**：`ExecutionState` 作为投影塞进 `Checkpoint.projections`，落 `.checkpoints/{name}.json`（Q70 分层），不新建 state 表。

---

## 5. 落地顺序建议 `[设计]`

1. **先补 Effect 记账骨架** —— ✅ **已实施（Q79）**。落点修正（相对原稿）：`run_id` 沿用现有 `_scope` 保留键；`effect_key`/`kind`/`op`/`fp`/`result_ref`/`replayed` 走新增 payload 保留键 `_effect`（Event 顶层字段脱离哈希链，不能用）。交付：`core/effect/key.py`（内容寻址键）、`event_meta.py`（元数据承载）、`state.py`（`ExecutionState.from_events` 只读投影 + `DuplicateEffectError` 硬失败 + 补偿栈 fold），24 项测试含负向对照。**未接任何 Saga 步骤，零行为变更**；唯一索引与 append 层拦截留待接线批次。
2. **接 A 类 LLM** —— ✅ **已实施（Q80，默认零行为变更）**。**落点修正**（相对原稿）：L2 五 agent 的 LLM 调用全部汇聚到 `AuditedLLMClient.complete()`（编排层看不到单次调用），且该方法已落 `LLM_CALL_COMPLETED(resp_ref/fingerprint/request_fingerprint)`——读回底座已存在，故判定放在**客户端层**（一次覆盖 L2 五 agent + L7 reflector + L1 narrator），而非逐 agent 接线。交付：`core/effect/llm_replay.py`（`compute_llm_effect_key` / `resolve_llm_replay` 同源判定纯函数）、`AuditedLLMClient` 可选 `replay_context`（默认 None 零行为变更）、10 项断言含负向对照。**fp 口径修正**：`_effect.fp` 用**请求指纹** `fp.combined_hash`（调用前可算，resume 能重算命中），而非原稿的响应指纹 resp_fp（响应后才知道，无法在发请求前 `lookup`）；响应指纹由 `SnapshotStore` 文件名前缀（fp_eff）+ append-only 唯一路径保证。命中条件不变（键 + fp 一致 + 快照可加载 + 结构校验）。生产入口未注入 context，故链 B 真跑行为不变；唯一索引仍待接线批次。
3. **接 C 类 N 计数** —— ✅ **已实施（Q81，默认零行为变更）**。**落点修正**（相对原稿"三处"）：实际 `record_trial` 有四处调用（orchestrator 步骤 4/5/6 + narrator），全部经 `GovernanceLayer.record_trial` 门面且不使用返回值，故拦截统一放门面层，逐处不改。交付：`core/effect/trial_replay.py`（`compute_trial_effect_key`/`resolve_trial_replay` 同源判定）、`GovernanceLayer` 可选 `replay_context`、`SearchBatchCounter.record(effect_meta, effect_scope)` 可选透传、11 项断言含负向对照。**原子性口径**：`_effect` 元数据并入 `TRIAL_RECORDED` 那**同一次 append**（拆成"先记账后补 Effect 事件"会留崩溃窗口导致恢复重记污染 FDR）；命中直接从该事件 payload 剔除 `_effect`/`_scope` 保留键重建 TrialRecord，不引入快照/第二真相源。**N 语义不变**：不给 TrialCounter 加 hid 去重，同 hid 不同 screening_level 仍是不同 Effect（可分别记账），counted_hids 去重逻辑原样保留；mode/impl_fp 进键（exploratory 与 production 不互命中）。生产入口未注入 context，链 B 真跑行为不变；唯一索引仍待接线批次。
4. **接 B 类工具** —— ✅ **已实施（Q83）**，但**落点相对原稿重大修正**：
   - **原稿**：`_l4` 接 `ToolExecutor._replay()`（复用现有三选一）。
   - **代码事实**：核查发现 Saga 主链**并不调用** `ToolExecutor`——L4
     `_l4_sandbox_and_backtest` 用 `sandbox.executor`（FactorEvaluator）做因子
     求值，唯一 `ToolExecutor.execute()` 调用点在已弃用的 `runtime_engine.py:146`
     （构造即发 DeprecationWarning、标注"不接入主链路"）。原稿"`_l4:1117` 接线"
     基于错误假设，若照做等于给一条死链接线。
   - **实际落点**：组件层接线，`ToolExecutor.__init__` 加可选 `replay_context`
     （默认 None = 零行为变更），`core/effect/tool_replay.py` 同源判定；与
     LLM/N 步一致，待将来恢复入口真正注入 context 时生效。三选一语义本体
     （`_replay()` 四分支）完整复用，未重造。
   - **双模式**：RESUME 未命中 `_execute_fresh` + `_effect` 原子并入
     TOOL_COMPLETED、命中委托 `_replay()` + 写 EFFECT_REPLAYED；READ_ONLY
     命中读回固化 output 零 append（不调 `_replay()`，避免它写审计事件）、
     未命中抛 `ToolReplayStop`。键含 ToolFingerprint 的 impl/依赖/数据快照。
   - 交付：`core/effect/tool_replay.py` + `executor.py` 可选 context +
     `test_tool_effect_replay.py` 14 项，含负向对照。
5. **接 C 类 FSM/记忆 + D 类事件唯一索引** —— **D 类 ✅ 已实施（Q82）；C 类 ✅ 已实施（Q85）**。
   - **D 类事件唯一索引（Q82）落点修正**（相对 §3.5 原稿）：effect_key **不进 `scope`**（`Event.SCOPE_FIELDS` 只认 session/user/tenant/run_id，且顶层字段脱离哈希链），沿用第 1 步已定的 payload 保留键 `_effect`。索引用 SQLite **表达式 partial 唯一索引** `idx_events_effect_primary`：`ON events(json_extract(payload,'$._effect.effect_key')) WHERE json_extract(payload,'$._effect.replayed')=0`——只索引 primary、replay 审计事件（复用同键）不进索引，否则命中读回会被自己的 EFFECT_REPLAYED 阻断。`effect_key` 内容寻址已含 run_id（Q56），单列唯一即 per-run 隔离。append 事务内预检抛 `DuplicateEffectError`（Q77 硬失败、延迟 import 避循环），DB 索引兜底并发/直写（转译同异常）。交付：`sqlite_event_log.py` schema + append 预检、`test_effect_unique_index.py` 8 项 + 骨架 fold 兜底测试改造（append 拦截后 fold 测试改用直接构造 Event），共 +9 项含负向对照。
   - **C 类 FSM/skill/记忆（Q85 已做，详见 §5 第 7 步）**：`lifecycle.*`、`skill_store.*`、三层记忆 `append_*` 三组件写口的可选 replay_context 拦截全部接线，默认零行为变更。
6. **恢复入口自动注入（Q84，默认零行为变更）**：**已落地**。此前第 1–4 步的三处
   `replay_context` 只停在组件层，链 B 生产入口每次 `RunIdentity.create()` 新建
   run_id、从不注入，故从未真正恢复过。本步补齐"聚合 + 入口"两环：
   - **聚合**：`core/effect/recovery.py` 的 `ReplayContexts.from_event_log()` 一次
     fold 出 `ExecutionState`，三个 property（llm/trial/tool）共享同一 state /
     run_id / mode，杜绝三处各自 fold 造成的同源退化。
   - **入口**：`run_agent_cycle.py` 新增 `--replay-mode {off,RESUME,READ_ONLY}`
     （默认 off = 零行为变更）与 `--resume-run-id`（复用原 run_id，不新建身份）。
     非 off 时自动装配并注入：`build_llm` 收 `llm_context`（覆盖 L2 五 agent + L7
     reflector），`Orchestrator(replay_contexts=...)` 在 `_ensure_defaults` 把
     trial context 下传惰性 GovernanceLayer、llm context 下传惰性 LLM；Tool context
     随聚合对象挂在 Orchestrator 上（主链不构造 ToolExecutor，沿用 Q83 落点修正）。
     READ_ONLY 无 `--resume-run-id` 显式拒绝（无源 run 不静默新建）。
   - **recording 闭环**：注入后首跑的 LLM/trial 事件即带 `_effect`（唯一索引已就位），
     下次同 run_id 恢复才能命中——这是"恢复自动注入"成立的前提。e2e 实测首跑
     95 LLM + 36 STATE_WRITE，恢复命中 131 项、`llm_call_completed` 与
     `trial_recorded` 零新增、`llm_call_redo=0`、research_mode 声明幂等不重复。
   - **口径提醒**：恢复命中路径下 `gov.get_trial_n()` 返回 0（N 从内存 counter
     读、读回路径不重复记账）——幂等设计的预期结果，不是 N 丢失；FDR 分母以
     事件流 `TRIAL_RECORDED` 为准。
   - 交付：`core/effect/recovery.py`、`orchestrator.py` 可选 `replay_contexts`、
     `run_agent_cycle.py` 两 CLI 参数 + 装配、`test_replay_contexts.py` 9 项 +
     `test_replay_entry.py` 4 项，含负向对照。全量 1468 passed / 6 skipped。
7. **C 类 FSM/skill/记忆 Effect 接线（Q85，默认零行为变更）**：**已落地**。补齐 §5 第 5 步的 C 类剩余部分——§3.4 表的三处外部状态写。
   - **判定层**：`core/effect/state_replay.py` 的 `StateWriteReplayContext` +
     `compute_state_write_effect_key`（kind=STATE_WRITE，op 区分 FSM/skill/memory，
     只取稳定身份入键，reason/观测值/时间戳剔除）+ `resolve_state_write_replay`
     （**命中即跳过**——C 类无读回值供下游，不同于 LLM/trial/tool）+ `begin_state_write`
     三分支（execute/replay/skip；READ_ONLY 未命中抛停零 append）。
   - **三组件接线**（各加可选 `replay_context=None`）：`FactorLifecycleManager`（FSM_OP，
     键=fid+to_state；**无 rebuild，命中保留内存推进、只抑制 FACTOR_STATE_TRANSITION
     append**）、`SkillStore`（SKILL_OP，draft/accept/commit/reject；状态机自身幂等）、
     `SessionManager`（MEMORY_OP，三层记忆；键=layer+round_idx+role+proposal_id+skill）。
     `ReplayContexts.state_write_context` 与 llm/trial/tool 共享同一 state，
     `Orchestrator._ensure_defaults` 惰性构造三组件时下传。
   - **e2e 两处纠偏（先明确代码事实再修正设计稿早期假设）**：① 记忆键不可用整个
     item 内容哈希——L7 item 含 n_promoted/n_coded 统计值，恢复读回不记账时值变→
     键变→永不命中（实测 memory_recorded 3→6 重复 append）；② session_id 不进键——
     chain-B 恢复每轮经 orchestrator L0 新建随机 session_id（sess_840ec…→sess_48cc…），
     含它必不命中；设计稿 §3.4 的 (session_id, round_idx, role) 假设 session_id 稳定
     与实码不符。改用 run 级稳定身份，per-run 隔离由 run_id scope 保证。
   - **e2e 实测**：首跑 95 LLM + 36 trial + 3 memory effect，同 run_id 恢复命中 134 项、
     三类事件零新增、llm_call_redo=0。交付：`state_replay.py` + 三组件接线 +
     `recovery.py` 新 property + Orchestrator 下传 + `test_state_write_replay.py` 10 项 +
     `test_state_write_wiring.py` 13 项。全量 **1491 passed / 6 skipped / 0 failed**。
   - **不在范围**：`FACTOR_WEIGHT_UPDATED`（纯降权、数量不定、无稳定身份，强行加键会撞
     唯一索引）、`commit_grading`/`register_initial`（底层已幂等）、编排层 SHADOW_STARTED/
     PROMOTED 等非组件 Effect 事件（沿用 Q84 已知限制）。

每一步配可失败断言 + 负向对照，全量 pytest 零回归后再进下一步。

---

## 6. 未决问题（评审状态，2026-12-13 12:12 更新）

1. **`effect_key` 唯一索引的历史库兼容** —— `CONCLUDED`（Q74）：用户「我们白板开始，哪来的兼容？」——greenfield 无存量生产库，不做 migration、不做双轨，直接建唯一索引。见 §3.5 兼容口径。
2. **A 类"请求已发响应未落盘"窗口** —— `CONCLUDED`（Q75）：用户「可以接受，这是唯一解」——确认重做 + 重复计费 + `LLM_CALL_REDO` 留痕；不引入 pending 预占态。见 §3.2。
3. **`ablation_fn`/`evolution_tick_fn` 等注入函数是否一律 `UNREPLAYABLE`** —— `CONCLUDED`（Q76，用户 12:37「四个问题按照你的默认选项」→ 采纳设计建议：**一律 `UNREPLAYABLE`**）。
   - **代码事实**：这些是 `run(**kwargs)` 经 `EXTERNAL_CONTEXT_KEYS` 白名单（`contract.py:26-34`）注入的阶段替换缝，作用是**让调用方在不改 Saga 编排的前提下替换某一步的实现**：
     - `ablation_fn`（`orchestrator.py:1332`）：替换 L5 消融稳健性检验；对每个 admitted 调 `fn(item)`，返回对象取 `to_dict()`；异常降级为 `skipped=True/robust=True` 不阻断。不注入则走内置 `run_ablation`。
     - `evolution_tick_fn`（`:1694`）：替换 L7 自进化 tick 钩子；调 `fn(ctx)`，结果存 `ctx["l7_tick"]`；异常写 `L7_EVOLUTION_TICK_FAILED` 不阻断。
     - 同类还有 `network_factory`（`:1011` 替换多 agent 网络构造）、`l7_write_cycle_fn`（`:1591` 替换 L7 grade→reflect→apply 写周期）、`nightly_grader`/`quarterly_reflector`/`prompt_gate`/`drift_sentinel`/`learnings_provider`/`research_policy`/`degradation_policy`/`gate` 等。
   - **重放风险**：函数体是外部 Python 对象，**不在事件流里、不可从事件重建**；重放时它们究竟是纯计算、读外部状态还是写外部状态，编排层无从判定。按「无隐式行为」红线，未声明者默认 `UNREPLAYABLE`。
   - **决议**：**一律 `UNREPLAYABLE`**（Q76 采纳设计建议）——恢复/只读遇注入函数即停，不重放裸 Python 函数体。理由：注入缝在测试/实验用途居多，且裸函数无 `impl_hash` / 三选一语义、不可从事件流重建；生产链若需可重放，应改用已登记的 ToolContract 而非裸函数。
4. **D 类 `DuplicateEffectError` 是否硬失败** —— `CONCLUDED`（Q77，用户 12:37「按照你的默认选项」→ 采纳设计建议：**硬失败**）。
   - **触发条件**（按 §3.5 设计）：`SqliteEventLog` 对 `effect_key` 建唯一索引后，同一 `(run_id, effect_key)` 第二次 `append` 即触发。具体场景：① 恢复时 Effect 命中判断失效（投影丢失/键构造漂移）导致重复执行同一 Effect；② 两个进程并发跑同一 run_id 同一 Effect；③ 键构造函数 bug 把两个不同操作映射到同一键；④ 补偿事件误复用原 Effect 键（补偿应带 `compensated_by` 用新键）。
   - **不会触发**：不同 run_id 的相同操作（scope 含 run_id）、未带 `effect_key` 的普通事件、`ToolReplayPolicy.UNREPLAYABLE` 拒绝路径（在写入前就停）。
   - **决议**：**硬失败**（Q77 采纳设计建议）——抛 `DuplicateEffectError`，不记软拒事件。理由：唯一索引是最后防线，软拒会把重复事实静默吞掉、违反「显式失败不静默丢」；生产中断由恢复机制兜底。

---

## 7. 与其他文档的关系

- 本稿是 **Q72 的设计产出**，取代 `docs/idempotent_replay_design.md` 中"等真机跑出损失再接"的时机论述（该文档 Q61 部分作为历史实施留档保留）。
- Q69/Q70 的代码事实仍有效：链 B 当前零 checkpoint/state；分层为 SQLite 事件流 + `.checkpoints/` JSON + `.snapshots/` 文件。
- Q58 白板三原则是本稿的方法论来源；Q61 的统一 fold 模型是本稿双模式同源的蓝本。
