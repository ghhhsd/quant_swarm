# 行级幂等恢复 + 只读重建 方案稿（待拍板）

> 状态：**方案稿，未实施**。用户 2026-12-13 08:51 给出定义并要求「先给方案」。
> 覆盖入口：`run_full` / `run_ablation` / `run_min_kernel` / `run_shadow` / `run_single_round`。
> 目标：任意代码点崩溃可**幂等恢复**；任意时刻可**零副作用只读重建**当时发生了什么。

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
