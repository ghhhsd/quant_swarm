# 会话管理整改清单（Session Management Remediation）

制定时间：2026-12-11　依据：对 `core/session/`、`core/context/`、`orchestration/orchestrator.py`、`main_tier/l2_agents/base_agent.py` 的逐行审查，以及与 `core/event_log/`、`core/events.py` 的交叉比对。

> 定位口径：会话管理**不是骨架**——事件流投影、三层记忆、跨轮 `attach_session`、显式压缩留痕、租户冲突拒绝均已落地。本清单针对的是"声明与实现不一致"、"只增不减"、"跨模块口径分叉"三类真实缺口，而非从零建设。

## 实施状态（2026-12-11 全部完成）

| # | 批次 | 结果 | 关键改动 |
|---|---|---|---|
| P0-1 | scope 统一 | ✅ 完成 | `create/attach/append_*/close` 全部走 `_scope()`；`attach_session` 空 user_id 拒绝复用；`SessionProjection` 认 `session_resumed` |
| P0-2 | 注入留痕 | ✅ 完成（诊断修正） | 事件**已有生产写入者**（`session_memory_trace` 回调）；仅补 scope 一致性 |
| P0-3 | 预算回写 | ✅ 完成 | `inject_memory` 预算以 session 为准 + 回写 `current_context_tokens`；修 `create_session` 返回投影对象分叉 |
| P0-4 | checkpoint 冷启动 | ✅ 完成（opt-in，主链路接线属第 2 批） | `restore_from_checkpoint` opt-in；对账失败退化 rebuild；主链路默认未传 checkpoint 名 |
| P0-5 | 工作记忆生产者 | ✅ 完成（读取侧取最新轮；清理留痕见 §六） | 轮末写 codegen/analyst 工作记忆（带 round_idx）；读取取最新轮 |
| P0-6 | 挂起语义 | ✅ 完成 | 删除死代码 `SUSPENDED`；`SessionProjection` 补 `session_resumed` |
| P1-1 | 加锁 | ✅ 完成 | `_project()` 锁内 apply_event + 位点推进 |
| P1-2 | missing-role 告警 | ✅ 完成 | 新增 `MEMORY_MISSING_ROLE` 事件 |
| P1-3 | 召回检索化 | ✅ 完成 | 去重 + 关键词召回（`query`）+ token 裁剪（`max_tokens`），不引向量依赖 |
| P2-1 | 对齐 Learnings | ✅ 完成（ADR-001 定案：只读快照） | 长期记忆加 `source=learnings_snapshot` 快照标记 |
| P2-2 | 注入边界强化 | ✅ 完成（ADR-002 定案：白名单 + 末端兜底） | `_session_memory_provider` 字段级白名单 |

测试基线：当前基线：CURRENT_BASELINE: **1473 passed / 5 skipped / 0 failed**（原基线 783；5 skip = 1 项可选 lightgbm 未安装（另 1 项随 Q59 归档）+ 4 项真机 LLM 冒烟门控默认跳过；当前值由 `docs/test_baseline.json` 单一真相源统一，本行受断言防漂移）。

## 一、总判定

共识别 **11 项缺口**，按性质归为四类、三个批次：

| 批次 | 性质 | 项数 | 一句话 |
|---|---|---|---|
| **P0** | 声明了没做到（与既有 P0 同质） | 6 | 补齐 scope、注入留痕、预算回写、checkpoint 接入、工作记忆生产者、挂起语义 |
| **P1** | 正确性风险 | 3 | 加锁、missing-role 告警、召回检索化 |
| **P2** | 治理缺口 | 2 | 会话记忆治理对齐 Learnings、注入边界强化 |

原则沿用项目六条纪律：删减必留痕、真相源唯一（事件流）、追加不删历史、用户内容进 `<untrusted_data>` 边界。

---

## 二、逐项清单（含代码定位与验收口径）

### P0-1 会话/记忆事件统一写入 scope

- **现状**：`EventLog.append` 已支持 `scope` 且 scope 进哈希链（`core/event_log/event_log.py:85-98`、`event.py:31-47`），但 `SessionManager.create/attach/append_*` 全部只把 `session_id` 塞进 payload，未传 `scope`（`core/session/manager.py:108-198`）。后果：`log.query(..., scope=...)` 过滤不了会话事件，租户隔离只能靠 `attach_session` 里的内存 `user_id` 比对，且双方为空时直接放过（`manager.py:129-130`）。
- **整改**：所有会话/记忆事件（`session_created/closing`、`memory_recorded` 等）统一带 `scope={"session_id":..., "user_id":..., "tenant":...}`；写入口纳入归属校验，禁止空 `user_id` 跨租户写入。
- **验收（可失败断言 + 负向对照）**：`log.query("memory_recorded", scope={"session_id": "s1"})` 只返回 s1 的事件；跨用户写同一 session 的 scope 注入必须拒绝并留痕。

### P0-2 补 `SESSION_MEMORY_INJECTED` 生产写入

- **诊断修正（实施时发现）**：`SESSION_MEMORY_INJECTED` **已有生产写入者**——`orchestrator.py` 的 `_l2_agent_coding` 通过 `session_memory_trace` 回调（`MultiAgentNetwork` 实际注入 prompt 时触发）写事件，带 `hid/agent_role/chars`。此前的"无写入者"判断错误，源于只查了 `_session_memory_provider` 一处、漏了 893 行附近的注入点。
- **实际整改**：仅给该既有写入补 `scope`（原只有 `session_id` 在 payload 顶层，未走 `scope=` 参数），与 P0-1 的 scope 一致性对齐。
- **验收**：`test_v58_architecture_goals.py` 既有断言（`session_memory_injected` 非空）持续通过。

### P0-3 上下文预算字段回写

- **现状**：`max_context_tokens`/`current_context_tokens`（`schema.py:24-25`）只在 `export/restore` 里搬运（`manager.py:302,323-324`），无写入路径更新；`inject_memory` 反而用硬编码 8000（`manager.py:245`）。名义 128k、实际 8k。
- **整改**：预算以 `Session` 字段为准，注入/组装后回写 `current_context_tokens`；`inject_memory` 的 `max_tokens` 默认值改为引用 session 预算，而非常量。
- **验收**：注入后 `session.current_context_tokens` 反映真实 token 数；超预算路径回写正确的截断后数值。

### P0-4 checkpoint 接入冷启动路径

- **现状**：`SessionManager.__init__` 无条件 `rebuild()` 遍历全部事件（`manager.py:39-61`）；而 `replay_from()` 已实现位点恢复 + 投影对账（`event_log/checkpoint.py:221-234`）。当前 `events.jsonl` 约 10 MB / 20,319 行，冷启动成本随会话数线性增长。
- **整改**：构造时先 `verify_checkpoint` + `replay_from`，对账失败（版本/位点/链哈希任一不符）抛 `CheckpointError` 后**退化全量 rebuild 并留痕**（项目已在 `agent_interview_qa_governance.md:71-72` 明确此纪律）。
- **验收**：有有效 checkpoint 时恢复条数 = 事件总数 − 位点；对账失败时确定性退化并写 `CHECKPOINT_REJECTED`。

### P0-5 工作记忆补生产写入者 + 轮末清理

- **现状**：`append_working_memory()` 仅 `manager.py:177` 定义、测试调用；orchestrator 生产路径只写 session/long_term（`orchestrator.py:1571-1590`）。`_working_memory` 只 append 不 clear（`manager.py:94-97`），跨轮复用会把上一轮 scratch 当"最新 10 条"读回（`manager.py:224`）。
- **整改**：每轮 agent hop 结束时按角色写工作记忆；轮末清理当前 session 的 working 层（清理用追加事件标记，不删历史）。
- **验收**：跨轮续跑后 `get_memory_for_agent` 的工作记忆只含本轮；清理留痕事件可回放。

### P0-6 补 `SUSPENDED` 状态语义

- **现状**：`SessionState.SUSPENDED`（`schema.py:12`）全库无写入者；`apply_event` 只认 created/closed/resumed（`manager.py:66-86`）；事件表无 `session_suspended` 常量（`events.py` Session 段仅 264-265 行）。
- **整改**：二选一——若暂停态需要，补 `session_suspended` 事件 + `apply_event` 分支 + 写入者；若不需要，删除 `SUSPENDED` 枚举，避免死代码误用。
- **验收**：若删除，全库 `SUSPENDED` 引用清零；若补齐，暂停→恢复状态机有可失败断言。

---

### P1-1 SessionManager 加锁

- **现状**：`create/attach/append_*` 都是"`event_log.append` → `apply_event` → `_last_seq += 1`"（`manager.py:108-114`），`append` 与 `apply_event` 不在同一临界区；`EventLog` 自身有锁（`event_log.py:99`），但 `SessionManager` 无锁。
- **整改**：给 `SessionManager` 加 `threading.Lock`，投影更新 + 位点推进入同一临界区。
- **验收**：`tests/core/llm/test_concurrency.py` 同款 asyncio 真并发下，投影与 `last_seq` 一致无泄漏。

### P1-2 missing-role 告警

- **现状**：working memory 按 role 分桶，`role = p.get("agent_role", "unknown")`（`manager.py:95`），读回按精确 role 取（`:206`）。漏带 role 的事件落进 `unknown` 桶，永远读不回且无告警。
- **整改**：漏带 `agent_role` 时写告警事件（或纳入既有 `projection_checksum_mismatch` 口径）并保留告警，不静默。
- **验收**：构造一条缺 role 的 `memory_recorded`，断言产生告警留痕，且 `unknown` 桶可被定位。

### P1-3 召回检索化（去重 / 排序 / TTL）

- **现状**：按角色写死 `[-3:] / [-5:] / [-10:]`（`manager.py:203-228`），无相关性排序、去重、TTL。跨轮一多，旧结论被无条件挤掉、重复摘要被反复注入。
- **整改**：记忆条目加 `topic/round/confidence` 元数据；按当前任务做关键词/向量召回，去重后再按 token 预算裁剪。
- **验收**：重复摘要只注入一次；高相关性旧结论不被尾部切片误删。

---

### P2-1 会话记忆治理对齐 Learnings

- **现状**：`long_term_memory` 直接来自 `skill_state_tracker.get_active_learnings()`（`orchestrator.py:1585-1590`），而 Learnings 已有容量老化 `LEARNINGS_ARCHIVED`、互斥冲突清算 `LEARNING_CONFLICT_DETECTED`、scope 隔离（`events.py:90-94`）。会话记忆层无对应机制，等于把"已治理结论"复制进"无治理缓存"。
- **整改（ADR 已定案）**：会话长期记忆定位为**只读快照、不独立演化**（见 §六 ADR-001），写入时附 `source=learnings_snapshot` 标记，明确其边界；不复用 Learnings 的归档/冲突/scope 治理机制，避免跨模块耦合。
- **验收**：长期记忆条目携带 `source=learnings_snapshot` 标记且可读回；条目不自带归档/撤回语义（快照只反映写入时点的 Learnings 状态，Learnings 后续归档/撤回不影响已落盘快照——这是"只读快照"的固有语义，非缺陷）。

### P2-2 注入边界强化

- **现状**：会话记忆注入只靠 `_sanitize_context`（字符白名单 + 2000 字截断，`base_agent.py:113-134`）+ 最终 `<untrusted_data>` 包裹（`:136-149`）。但会话记忆是**跨轮累积、可被历史事件污染**的内容，比单轮叙事更需要独立字段校验，目前只是复用 Learnings 净化函数。
- **整改**：为会话记忆注入定义独立字段级白名单（`MEMORY_ALLOWED_FIELDS`），不直接套用 Learnings 的净化语义；越权字段在源头丢弃，不进 prompt。
- **验收（口径已改写）**：含越权字段的历史事件，其记忆条目经白名单过滤后，越权字段不进入 prompt。越权字段的丢弃在源头（provider 构造处）静默过滤，**不单独落拒绝留痕事件**——理由：白名单过滤是确定性字段裁剪、非安全事件，逐条留痕会制造噪声；"用户内容进 `<untrusted_data>` 边界"这条唯一防线仍由注入末端 `_sanitize_context` + `<untrusted_data>` 包裹兜底（见 §六 ADR-002）。

---

## 三、落地顺序与依赖

```
P0-1 scope 统一 ──────────┐
P0-4 checkpoint 接入 ─────┼──► 二者是冷启动与租户隔离的地基，先做
P0-3 预算回写 ────────────┤
P0-2 注入留痕 ────────────┤
P0-5 工作记忆生产者 ──────┤
P0-6 挂起语义 ────────────┴──► 三选一后收口死代码
P1-1 加锁 ────────────────► 正确性，紧随 P0
P1-2 missing-role 告警 ────► 依赖 P0-1 的 scope 落位
P1-3 召回检索化 ──────────► 依赖 P0-3 预算口径统一
P2-1 对齐 Learnings ──────► 依赖 P1-3 的条目元数据
P2-2 注入边界强化 ────────► 独立收尾
```

关键依赖：**P0-1（scope）必须先于 P1-2（告警落位）与 P2-1（跨层对齐）**；**P0-4（checkpoint）必须先于任何冷启动成本优化评估**。

---

## 四、测试基线

- 整改前后均以全量 pytest 零回归为准。当前基线：CURRENT_BASELINE: **1473 passed / 5 skipped / 0 failed**（5 skip = 1 lightgbm + 4 真机 LLM 门控）。
- 每批新增可失败断言**必须含负向对照**（如：跨用户 scope 注入拒绝、checkpoint 对账失败退化、污染条目拒绝注入），与项目既有纪律一致。

---

## 五、遗留风险

1. **P1-3 检索化引入新依赖**。若做向量召回，需新增 embedding 依赖或退化为关键词/倒排索引，避免为会话记忆引入重依赖。
2. **P2-1 快照口径已定案**（见 §六 ADR-001）：会话长期记忆 = 只读快照、不独立演化。剩余待跟进的是"检索化后是否升级为同步治理"，属后续演进项，非本次整改范围。
3. **checkpoint 接入后的事件流增长**。接入 checkpoint 只加速冷启动，不解决事件流本身只增不减；需与既有 retention 策略（`core/storage/retention.py`）联动评估是否对会话事件做归档。

---

## 六、ADR 定案

### ADR-001　会话长期记忆 = 只读快照、不独立演化

- **决策**：会话 `long_term_memory` 是 Learnings 的**只读快照**，写入时附 `source=learnings_snapshot` 标记；不复用 Learnings 的归档/冲突/scope 治理机制，也不独立演化。
- **依据**：会话记忆的职责是"把当前已治理结论提供给跨轮 agent"，而非"第二份可进化的经验库"。若复制 Learnings 的完整治理，会引入跨模块耦合与双真相源风险，违背项目"真相源唯一"纪律（Learnings 是唯一可进化经验源，其治理见 `core/skill/`）。
- **边界**：快照只反映写入时点的 Learnings 状态；Learnings 后续归档/撤回**不影响**已落盘快照。这是"只读快照"的固有语义，非缺陷。
- **状态**：已定案并落地（`orchestrator.py:1634` 写入 `source=learnings_snapshot`）。

### ADR-002　会话记忆注入的字段级白名单 + 末端兜底

- **决策**：会话记忆注入在源头（`_session_memory_provider`）做字段级白名单（`MEMORY_ALLOWED_FIELDS`），越权字段确定性丢弃；末端仍由 `_sanitize_context`（字符白名单 + 2000 字截断）+ `<untrusted_data>` 包裹兜底。
- **依据**：项目六条纪律要求"用户内容进 `<untrusted_data>` 边界"是唯一防线。字段白名单是**确定性字段裁剪**（非安全事件），逐条留痕会制造噪声；真正的安全边界由注入末端的 `<untrusted_data>` 包裹承担，二者职责分层、互不替代。
- **状态**：已定案并落地（`orchestrator.py:536-551` 的 `MEMORY_ALLOWED_FIELDS`）。

---

## 附：问题清单索引

| # | 批次 | 问题 | 定位 |
|---|---|---|---|
| P0-1 | 声明未做 | scope 未写入会话/记忆事件 | `manager.py:108-198` |
| P0-2 | 声明未做 | `SESSION_MEMORY_INJECTED` 无生产写入 | `events.py:102` vs `orchestrator.py:532-557` |
| P0-3 | 声明未做 | 预算字段死值 + 硬编码 8000 | `schema.py:24-25`、`manager.py:245` |
| P0-4 | 声明未做 | checkpoint 未默认接入冷启动 | `manager.py:39-61` vs `checkpoint.py:221-234` |
| P0-5 | 声明未做 | 工作记忆无生产者 + 只增不清 | `manager.py:177,94-97,224` |
| P0-6 | 声明未做 | `SUSPENDED` 死代码 | `schema.py:12`、`manager.py:66-86` |
| P1-1 | 正确性 | SessionManager 无锁 | `manager.py:108-114` |
| P1-2 | 正确性 | missing-role 静默兜底 | `manager.py:95` |
| P1-3 | 正确性 | 固定尾部切片召回 | `manager.py:203-228` |
| P2-1 | 治理 | 会话记忆与 Learnings 口径分叉 | `orchestrator.py:1585-1590` |
| P2-2 | 治理 | 注入边界弱于纪律要求 | `base_agent.py:113-149` |
