# 行级幂等恢复 + 只读重建 方案（Q61 统一模型，批次 1+2 已实施）

> 状态：**Q61 简化模型取代 Q58 绕写法**。用户 2026-12-13 09:29 指出「既然事实源已有全量数据，checkpoint 加速只读重建 + 按 state 续跑本应同源」，09:36 拍板四参数：effect 级 / 独立 ExecutionState 投影 / LLM 未落盘窗口重做 / 先做 run_min_kernel。
> 批次 1（run_min_kernel 最小闭环）**已实施**，见 §7；批次 2（AutoCheckpoint 自动接线 + 只读重建加速）**已实施**，见 §7.6。
> 下表 Q58 的 ExecutionJournal-with-manual-call 方案保留为历史论证，实施以 §7 的统一模型为准。

---

## 7. Q61 统一模型（本批实施）

### 7.1 核心洞察：一个事实源，一个 state，两个出口

用户 Q61 指出：append-only 事件流是唯一事实源，已含全流程全量数据（严格说是**事件流 + SnapshotStore** 两个 append-only 存储——LLM 正文旁挂，事件流只留 ref）。因此：

- **只读重建** = 从事件流 fold 出 state，纯读、零副作用；
- **断点续跑** = 从同一个 state 的游标继续，未命中 effect 时执行+落事件。

两者不是两个功能，是**同一个 fold + 同一批事件**的两个出口，唯一区别是"未命中时怎么办"（Q59 白板原则）。checkpoint 只是加速这个 fold 的可丢弃结构——`checkpoint.py` v5.8 P1 早已实现整套（Checkpoint/verify/replay_from/AutoCheckpoint），只是**生产链路从未接线**。

### 7.2 三个组件（新增 `core/replay/`）

| 组件 | 职责 | 复用底座 |
|---|---|---|
| `ExecutionState` | 从事件流 fold 出的投影：identity / effects(step_key→{output_fp,result}) / cursor / progress；实现 Projection 三方法 | 直接塞进现有 `Checkpoint.projections`，复用 verify + replay_from |
| `ExecutionJournal` | effect 级执行：命中读回（verify output_fp）+ 落 `EXEC_STEP_REPLAYED`；未命中执行+落 `EXEC_STEP_STARTED`/`EXEC_STEP_SNAPSHOT` | `step_key` 内容寻址（入口+步名+输入），非位置寻址 |
| `JournalRebuilder` | 只读重建视图：类型层拒绝带 append 的句柄；产出 context/decisions/tool_results/cursor | 结构性零副作用，不靠调用方自觉 |

三个新事件登记进 `events.py`：`EXEC_STEP_STARTED` / `EXEC_STEP_SNAPSHOT` / `EXEC_STEP_REPLAYED`，全部带 `scope={"run_id":...}`（顺带修掉 Q56 的 Saga 无 scope 同类缺口）。

### 7.3 粒度判定（用户拍板 effect 级）

粒度由"什么不可重算"决定，不是越细越好。`run_min_kernel` 的代码事实：**没有 LLM 调用**，假设生成是固定 seed 的 `random.Random`，其余是 numpy 纯计算——唯一不可重复的副作用是**写事件**。所以：

- 纯计算照常可重算（用户定义：纯函数前后重算无差别）；
- effect 级落在"内核运行"这一段：命中快照读回摘要、不重跑内核；
- 摘要 JSON 可序列化（numpy 数组不进 journal），读回时用 `_ReplayedKernelResult` 重建下游接口。

### 7.4 未做了什么（明确边界，避免夸大）

- `checkpoint` 的自动触发已在批次 2 接进主链路（见 §7.6）；批次 1 时仅证明可进 checkpoint 并对账。
- `run_full` 已透传 journal 到 MINE 阶段（批次 2）；`run_shadow`/`run_ablation`/`run_single_round` 仍未接 journal（用户拍板"先做最小闭环"）。
- LLM 未落盘窗口按用户裁决"重做"——本入口无 LLM，该语义在理论层定义，实际验证等接入有 LLM 的入口。
- `gov`/`gate` 在读回路径为 `None`（不重跑 governance）；旧路径与首次执行路径保持真实对象，零回归。

### 7.5 可失败断言（批次 1：17 项，全绿）

首调执行落快照 / 命中读回不重做 action / 内容寻址键不碰撞 / 跨 run 隔离 / 篡改 output_fp 拒绝 / 不可序列化拒绝 / Projection export-restore / 版本不符拒绝 / fold 游标进度 / checkpoint 加速+漂移拒绝 / 只读零副作用 / 只读句柄负向对照 / 上下文还原 / 真实内核首次落快照 / 真实内核续跑不重跑 / 数据变更键变重算 / 投影治理注册。

### 7.6 批次 2：AutoCheckpoint 自动接线 + 只读重建加速（Q63，已实施）

**接线决策（关键）**：不走 `event_log.install_auto_checkpoint()`。后者把投影交给 `append()` 内部触发 `maybe_checkpoint()`，而 `ExecutionJournal.call()` 是先 append SNAPSHOT、**后**更新内存 state——检查点会在位点含该 SNAPSHOT 时捕获一个"缺这条 effect"的投影，恢复后该 effect 永久丢失。改为由 journal 自己持有 `AutoCheckpoint`，在 `call()` **末尾（state 已 fold 到最新）**显式触发。测试 `test_auto_checkpoint_captures_triggering_effect` 直接钉死这个顺序。

- `ExecutionJournal(auto_checkpoint_interval=...)` / `attach(..., auto_checkpoint_interval=...)`：装配后跨阈值自动落检查点并回收旧快照；失败按"可丢弃加速结构"纪律不阻断 effect 写入。
- `JournalRebuilder(..., checkpoint_store=...)`：只读地从**最新匹配 run_id** 的检查点做 `verify_checkpoint` + `replay_from` 增量重建；对账失败 / run 不匹配 / 检查点损坏一律退化全量 fold。**不**调用会 append `CHECKPOINT_RESTORED`/`CHECKPOINT_REJECTED` 的 `restore_checkpoint()`——零副作用是结构性保证。位点前的幂等声明单独 fold 补齐 identity。
- 生产接线：组合根 `run_research.py` 用 `ExecutionJournal.attach(...)` 装配（`--auto-checkpoint-interval` 可调，默认 100_000），`run_full` 透传 journal 到 MINE 阶段的 `run_min_kernel`；不传 journal 时完全保持旧行为。
- 实测（合成 full run，interval=4）：自动落 1 个检查点；只读重建命中、回放 163 条 vs 全量 172 条；结果与全量 fold **完全相等**；事件流条数不变、哈希链 OK。

**可失败断言（批次 2：9 项，全绿）**：跨阈值自动落 / 触发点 effect 不漏（关键顺序守卫）/ keep 回收 / 检查点失败不阻断写入 / 加速结果==全量真相且回放更少 / 只读路径零 append / 对账失败退化全量 / 跨 run 不借检查点 / 加速路径 identity 完整 / run_full 透传 journal。

---

## 0. 用户定义（逐字落地，不自行扩张）

- **只读重建（Read-only / Dry-run）**：纯粹为了「看」当时发生了什么。根据留下的事件和版本信息，还原上下文、决策链和工具调用结果。**绝对不触发任何外部副作用**，用于事故取证和合规审计。
- **断点续跑（Resume from Checkpoint）**：不是从头重放，而是加载最后一个成功的状态快照，跳过已完成的步骤，从崩溃的那一步继续。要求**严格的幂等性保护**。
- 用户补充（关键）：粒度不是「某一层」，而是**行级**——「执行到 LLM 给出 response，恢复到拿出 response 继续下一步；执行到纯函数结束，恢复到函数执行前后都没关系，因为结果一致」。

---

## 1. 代码事实（先明确实现，再谈方案）

### 1.1 五个入口现状

| 入口 | 内部步骤 | 事件留痕 | 副作用点 | 现有恢复 |
|---|---|---|---|---|
| `run_min_kernel` | 守卫→ensure_mask→GovernanceLayer.start_round→VaGGate→MinimalKernel.run | `RESEARCH_MODE_ENTERED`、trial/vag/kernel 审计事件 | 写事件、N 记账 | 无 |
| `run_shadow` | 内部再调 `run_min_kernel`→C1.5/C3+/C5.5/C6 四门→shadow 落盘 | `NOVELTY_*`/`CROWDING_*`/`ECONOMIC_*`/`SHADOW_STARTED/ENDED` | 阈值 commit、shadow 写盘、写事件 | 无 |
| `run_ablation` | 内部再调 `run_min_kernel`→budget/state 注册→AblationOrchestrator.run | `EFFICACY_BUDGET_DECLARED`/`LAYER_*`/`FALSIFIABLE_BASELINE_BUILT`/`CROSS_CUTTING_REPORT` | 写事件、阈值/状态迁移 | 无 |
| `run_full` | MINE→GRADE→PROMOTE（各调上面三个） | `RUN_PHASE_STARTED/COMPLETED/RESUMED` + 阶段 progress 摘要（Q55） | 同上 | **阶段级** `RunCheckpoint/RunRecovery` |
| `run_single_round` | `orchestrator.run` 的 12 步 Saga + L7 finalize | `SAGA_STEP_*` 三态 + 各层审计事件 | 写事件、N 计数、LLM 调用、阈值 commit | 无（Saga 线性全量跑） |

### 1.2 可复用的幂等底座（已存在，不是新建）

1. **`ToolExecutor._replay()`**（`core/tool/executor.py:97-155`）：pure 重算；effectful 三选一（idempotent_key 重放 / executed_record 从 `TOOL_COMPLETED` 读回 / unreplayable 显式拒绝）；`_find_executed_record()` 从事件流按 fingerprint 读回固化结果。这正是用户要的行级语义，但**只覆盖注册工具**，五个入口的计算步骤没走它。
2. **LLM response 固化**：`AuditedLLMClient` 把 response 写 `SnapshotStore.put_response()`，事件 `LLM_CALL_COMPLETED` 带 `resp_ref` + `fingerprint`（`audited_client.py:304-314,550-565`）；`SnapshotStore.load(ref)` 可零副作用读回（`snapshot_store.py:44-47`）。
3. **阶段恢复点**：`RunCheckpoint/RunRecovery`（`run_lifecycle.py`）已在 `run_full` 落地，支持阶段跳过 + progress 只读重建（Q55）。
4. **投影重放**：`checkpoint.replay_from()`（`checkpoint.py:221-234`）从 checkpoint 位点增量重放投影状态。
5. **Saga 三态事件**：`SAGA_STEP_STARTED/COMPLETED/SKIPPED/FAILED`（`orchestrator.py:150-182`），但**不带 scope、不读回、无跳过分支**。

### 1.3 决定性约束

- 五个入口的「决策链 + 工具调用结果」**没有统一结构化快照**：kernel 的 `MINIMAL_KERNEL_ROUND`、shadow 的 `SHADOW_ENDED`、ablation 的 `CROSS_CUTTING_REPORT` 各不相同，且不含完整上下文。
- 只有阶段级 progress 摘要（Q55）是结构化结果摘要，但只覆盖 `run_full` 三阶段。
- 要满足用户定义，**必须新增一层统一的执行日志抽象**，把已有底座串起来——这是本方案的核心。

---

## 2. 核心设计：`ExecutionJournal`（执行日志，单一抽象）

### 2.1 定位

一个**只依赖事件流 + SnapshotStore**的幂等执行包装器。所有入口的 effectful 操作都经由它；它回答一个问题：**「这个带唯一键的操作，之前成功过吗？成功过就直接把结果还给我，别再做一遍。」**

不新建第二真相源：事件流是事实源，journal 只是读写入口。

### 2.2 数据模型（新事件，登记进 `events.py`）

```
EXEC_STEP_STARTED   {journal_id, step_key, step_name, input_fp, scope:{run_id}}
EXEC_STEP_SNAPSHOT  {journal_id, step_key, step_name, input_fp, output_fp,
                     result:<JSON 可序列化结果 或 快照 ref>, replay_kind,
                     scope:{run_id}}
```

- `step_key = sha256(entry_name + canonical_json(scalar_inputs) + impl_version)`：稳定幂等键。纯函数结果也带键（重算后核对 output_fp）。
- `result` 两种形态：小结果内联 JSON；大结果（Panel / LLMResponse / dataclass）写 `SnapshotStore`，事件挂 `result_ref` + `output_fp`。
- `replay_kind` ∈ {`fresh`, `pure_recomputed`, `result_readback`, `rejected_unreplayable`}。
- 全部事件**带 `scope={"run_id": ...}`**——修掉 Q56 的 Saga 无 scope 缺口。

### 2.3 执行协议（行级幂等，用户举例逐条覆盖）

```
journal.call(entry, *, inputs, pure: bool, action) -> result:
    key = step_key(entry, inputs)
    hit = find last EXEC_STEP_SNAPSHOT where step_key==key (scope=run_id)
    if hit:
        append EXEC_STEP_STARTED(replay_kind=from_cache)
        result = readback(hit.result)   # 内联或 SnapshotStore.load
        verify output_fp 一致；不一致 → 抛（不静默接受脏结果）
        return result                    # ← LLM 场景：直接从这里拿 response 继续下一步
    # 未命中
    append EXEC_STEP_STARTED(fresh)
    result = action()                    # 真正执行
    snapshot = serialize(result)         # 不可序列化 → SnapshotStore + ref
    append EXEC_STEP_SNAPSHOT(result=snapshot, output_fp)
    return result
```

三个崩溃窗口的处理：

| 崩溃点 | 恢复行为 |
|---|---|
| action() 执行中崩（LLM 已发请求但未落快照） | 无 SNAPSHOT hit → **重做** action。纯函数安全；LLM 重复调用由 provider 指纹/预算事件留痕（同一次 run 内可观测），这是唯一无法避免重做的窗口，明确记录 |
| action() 返回后、SNAPSHOT 落盘前崩 | 无 hit → 重做（同上） |
| SNAPSHOT 落盘后崩 | 有 hit → **读回结果**继续，action 不再执行 ← 用户要求的「LLM 给出 response 后恢复」 |
| 纯函数任意点崩 | 无 hit → 重算；有 hit → 读回；结果一致，两种都正确 ← 用户要求的「纯函数前后都行」 |

### 2.4 只读重建视图（零副作用）

```
JournalRebuilder.rebuild(event_log, snapshot_store, run_id) -> RebuildReport:
    - 只读查询 event_log.query(scope={"run_id": run_id}) + SnapshotStore.load
    - 绝不 append、绝不调用 action、绝不触发 LLM/工具
    - 产出：
        context:  RESEARCH_MODE_ENTERED 的 window/fingerprint/filter + RunIdentity
        decisions: EXEC_STEP_SNAPSHOT 序列（每步 step_name/input_fp/output_fp/replay_kind）
        tool_results: 内联 result 或 load(result_ref)
        lineage: 关联的 TRIAL_RECORDED / VAG_DECISION / SAGA_STEP_* / RUN_PHASE_COMPLETED
```

这就是用户定义的「根据事件和版本信息还原上下文、决策链和工具调用结果」，且不触发任何副作用。

---

## 3. 五个入口如何接入

### 3.1 统一做法

每个入口把自己的**关键 effectful 节点**包成 `journal.call(...)`，键用 `(入口名, 节点名, 输入标量)`。节点划分：

| 入口 | journal 化节点 |
|---|---|
| `run_min_kernel` | `gate_start` / `kernel_run` / `portfolio_build` |
| `run_shadow` | `min_kernel`（复用上）/ `novelty_calibrate` / `crowding` / `economic` / `slow_loop` / `shadow_emit` |
| `run_ablation` | `min_kernel` / `budget_declare` / `state_register` / `ablation_run` |
| `run_full` | 保留 `RunCheckpoint` 三阶段调度；每阶段内部调用上述 journal 化入口；阶段 progress 摘要升级为包含 journal_id |
| `run_single_round` | 12 个 SagaStep 的 action 包成 journal.call，步名即 step name；补 `scope={"run_id"}` |

### 3.2 与现有机制的关系（不推翻，只串联）

- `RunCheckpoint`（阶段级）保留：`run_full` 的 MINE/GRADE/PROMOTE 跳过仍由它管。
- `ToolExecutor._replay`（工具级）保留：journal 遇到注册工具调用直接委托给它，避免两套幂等逻辑。
- LLM 快照保留：journal 的 result_ref 复用 `LLM_CALL_COMPLETED.resp_ref`，不另存一份。
- `SagaExecutor.execute` 增加可选 `journal` 参数：传入则每步经 journal.call，并给 `SAGA_STEP_*` 补 scope；不传保持旧行为（向后兼容）。

### 3.3 幂等严格性护栏（用户强调「严格的幂等性保护」）

1. **幂等键必须含 impl_version**：实现变更 → 键变 → 不复用旧结果（对齐 provider 纪律「版本进指纹」）。
2. **output_fp 校验**：读回结果必须哈希匹配，否则拒绝（不静默用脏结果）。
3. **不可重放显式拒绝**：标记为 effectful-unreplayable 的节点（如无幂等键的外部写），恢复时遇 hit 读回、无 hit 拒绝重做，抛 `UnreplayableError` 留痕。
4. **一次 run 一个 journal_id**：跨 run 不复用结果（防止不同窗口/过滤口径串线，对齐 Q39）。
5. **只读重建硬隔离**：`JournalRebuilder` 只接只读 event_log 句柄（接口层不给 append 方法），从类型上杜绝副作用。

---

## 4. 可失败断言清单（实施时逐条写红→绿）

1. LLM 快照落盘后崩溃 → 恢复只发生 1 次 action，第二次直接读回同一 response，无重复 `LLM_CALL_INITIATED`。
2. 纯函数崩溃 → 恢复重算，output_fp 与首次一致。
3. 篡改 SNAPSHOT 的 output_fp → 恢复抛错，不静默接受。
4. `unreplayable` 节点无快照 → 恢复抛 `UnreplayableError` + 留痕事件。
5. impl_version 变化 → 旧快照不命中，重新执行。
6. 跨 run_id → 快照不命中（隔离）。
7. 五个入口各自：跑一半注入崩溃 → 同 run_id 恢复能从断点继续，已完成节点不重做。
8. 只读重建：构建含副作用的 run → rebuild 只读，**事件流条数不变、SnapshotStore 文件数不变**；返回值含完整 decisions/tool_results。
9. `run_single_round` 的 12 步：崩在第 k 步 → 恢复跳过前 k-1 步，SAGA_STEP_* 带 scope 可查。
10. 负向对照：只读重建传入可写 event_log → 类型/接口层拒绝。

---

## 5. 实施批次（拍板后按此顺序）

- **批次 1**：`events.py` 登记两个新事件 + `ExecutionJournal` + `JournalRebuilder` 内核 + 批次 4 断言 1-6（单元级，不碰入口）。
- **批次 2**：接入 `run_min_kernel` / `run_shadow` / `run_ablation` + 断言 7（三入口）+ 只读重建断言 8。
- **批次 3**：接入 `run_full`（与 RunCheckpoint 串联）+ `run_single_round`（Saga journal 化 + scope）+ 断言 9。
- **批次 4**：全量 pytest 零回归 + 基线回填 + README/设计文档/台账同步 + commit。

---

## 6. 待用户拍板的边界

1. **LLM 已发请求未落快照就崩**的窗口：方案选择「重做 action」（会产生第二次 LLM 调用计费）。若要求绝对不重复调用，需在请求发出前先写 pending 事件 + 预占结果槽，恢复时对 pending 节点拒绝自动重做、转人工——更严格但会有卡死风险。请选。
2. **是否接受新增两个事件 + 一个 journal 抽象**：这是行为变更（改哈希链 payload 结构），按 Q49 教训不擅自动。
3. **`run_single_round` 的 12 步 Saga 加 scope**：会改 `SAGA_STEP_*` 事件 payload，影响事件名守护测试与历史库兼容性（旧库无 scope，重建时按「无 scope 视为不可隔离」处理）。请确认。
