# 可观测性、成本控制与 harness 治理：问题清单（第三方评审稿）

- **日期**：2026-12-15
- **性质**：评审输入，不是决策记录。文中结论分三类标注——
  - **【代码事实】**：已在本仓实测/读码确认，附 `路径:行号`；
  - **【设计推断】**：基于事实的判断，可被评审推翻；
  - **【待拍板】**：需项目负责人决定，本文不代为决定。
- **严重度**：本文自拟的建议分级，非客观度量，评审可重定。

## 0. 背景与范围

`quant_swarm` 是量化科研多智能体自主进化系统。生产主链为 `scripts/run_agent_cycle.py` →
`Orchestrator.run_research_cycle` 的 12 步 Saga；唯一权威真相源是 append-only 的 SQLite
事件流（`src/qledger/event_log/sqlite_event_log.py`），纪律是"权威记录住事件流，
观测层只引用不持有"。所有 LLM 调用收敛到统一审计内核 `AuditedLLMClient`。

本文覆盖三块：**成本控制**、**可观测性/调用出口**、**测试 harness 治理**。
背景：项目正在进行 Q89/Q90 的 G0–G5 目标拓扑重装配（strangler 渐进式，新 `q*` 包为真相源 +
旧路径薄 shim），台账记录的全量基线为 1388 passed / 5 skipped / 0 failed。

## 1. 复核方法

评审可按下列方式独立复核，不依赖本文结论：

```bash
# 1) 架构守卫实跑（本文写作时：21 passed in 36.42s）
.venv/Scripts/python.exe -m pytest src/quant_swarm/tests/architecture/\
test_dead_code_guard.py src/quant_swarm/tests/architecture/test_qharness_gate.py \
src/quant_swarm/tests/architecture/test_layer_dependencies.py -q

# 2) 关键检索（预期：生产代码零命中，仅测试命中）
#    record_call      -> src/qops/ops/run_context.py 定义 + tests/core/ops/test_run_context.py
#    cost_tracker.check -> 全仓零命中（测试直接调 CostTracker.check，test_cost_tracker.py:76）
```

说明：行号会随 Q89/Q90 重装配漂移，复核时以检索模式为准。

## 2. 发现总览

| 编号 | 问题 | 建议严重度 | 核心证据 |
|---|---|---|---|
| A1 | 每日成本预算熔断未接线，真机不设金额上限 | 高 | `cost_tracker.py:108`；`audited_client.py:441` |
| A2 | run 级成本→收益闭环整条空转 | 高 | `run_context.py:95`；`run_agent_cycle.py:311` |
| A3 | 金额只驻进程内存，不落事件 | 中 | `cost_tracker.py:134` |
| A4 | 成本归因只有一个桶，无 per-role | 中 | `run_agent_cycle.py:314` |
| A5 | 配额按估算 token 扣减，实际 usage 不回冲 | 中 | `base_agent.py:180` |
| B1 | trace 为进程内内存 span，无导出，两套 tracer 不相通 | 中 | `tracer.py:58`；`network.py:81` |
| C1 | 存在绕过审计内核的 LLM 旁路 | 中 | `smoke_connectivity.py:48` |
| C2 | 限流与预算均为进程内状态，跨进程不共享 | 低（当前单进程） | `rate_limiter.py:26` |
| D1 | 架构守卫无任何自动触发机制 | 高 | 无 `.github/workflows`、无 `.pre-commit-config.yaml` |
| D2 | qharness 的桩与护栏之间无真实数据流 | 高 | `test_qharness_gate.py:116` |
| D3 | 死代码守卫只认单一入口，与 scripts/ 实际用法不一致 | 中 | `test_dead_code_guard.py:28` |
| D4 | 负向对照只证"断言非恒真"，未证"护栏必要" | 中 | `test_qharness_gate.py:90` |
| D5 | harness 缺预算维度与 replay 零 append 维度 | 中 | 见 §3.4 |
| D6 | strangler 白名单人工登记，随迁移线性增长 | 低 | `test_dead_code_guard.py:37` |

---

## 3. 详细发现

### 3.1 成本控制

#### A1 每日成本预算熔断未接线（高）

**【代码事实】** `CostTracker.check()`（`src/quant_swarm/core/llm/cost_tracker.py:108-132`）
会在超预算时写 `COST_BUDGET_EXCEEDED` 事件并抛 `CostBudgetExceeded`，其 docstring
（`cost_tracker.py:8`）声明"调用方在发起真实 HTTP 前先 check"。但全仓检索
`cost_tracker.check` 零命中：生产唯一调用点是调用**之后**的
`self.cost_tracker.record(...)`（`src/quant_swarm/core/llm/audited_client.py:441-442`）。

内核在发 HTTP 前只经过 `budget_guard.ensure_budget`（`audited_client.py:364`），那是上下文
token 窗口守卫，不是金额预算。`CostTracker` 默认 `daily_budget_cny=50.0`
（`cost_tracker.py:63`），内核默认构造时未覆盖（`audited_client.py:119-120`）。

**影响**：真机运行没有任何金额硬上限；`daily_budget_cny` 目前是一个从未生效的配置项。

**建议**：把 `check()` 接进内核发 HTTP 之前（最小止血）；预算来源应可配置而非依赖默认值。

#### A2 run 级成本→收益闭环整条空转（高）

**【代码事实】** `RunContext.record_call()`（`src/qops/ops/run_context.py:95-128`）是 run 级
成本与 span 的唯一入口，但全仓检索仅测试命中。生产在
`scripts/run_agent_cycle.py:263` 构造 `RunContext` 后，只调用 `cost()` 与 `close()`
（`:311`、`:318`）。于是 REAL 模式下 `_n_calls` 恒为 0，`cost()` 恒返回
`missing("本次运行尚无 LLM 调用")`（`run_context.py:130-136`），而
`run_agent_cycle.py:311-314` 的写入被 `is_some(cost)` 守卫，`feedback.record_cost` 从不执行。

下游后果：`CostBenefitFeedback` 只收到 `record_yield`，成本恒为 0，
`decide()`（`src/qops/ops/cost_benefit_feedback.py:140-159`）永远返回 `CONTINUE`——
"反复试错不产出因子的 agent 被降权/暂停"这一设计意图在生产中不生效。

**影响**：文档与代码里存在一条看似完整、实际从未跑通的成本治理链；run 摘要
（`RUN_CONTEXT_CLOSED`，`run_context.py:144-164`）中的 `n_calls`/`total_cost_cny` 不反映真实调用。

**建议**：接上 `record_call`，或删除该空壳。两者都比保留"看起来有"的门面好。

#### A3 金额只驻进程内存（低—中）

**【代码事实】** `CostTracker.record()`（`cost_tracker.py:134-147`）只在内存累计，不写事件；
`summary()` / `total_spent_today()`（`:96-106`）生产零调用。进程退出即丢。

对照：token 级事实**已经**落在事件流——`LLM_CALL_COMPLETED` 的 payload 含 `usage`、
`provider`、`served_model`、`routing`（`audited_client.py:418-437`）。也就是说金额是可从
事件流 + 定价表（`PRICING`，`cost_tracker.py:35-39`）重算的派生量。

**建议**：二选一——金额落事件，或明确以"事件流 usage × PRICING"为唯一金额口径，避免两套账。

#### A4 成本归因只有一个桶（中）

**【代码事实】** 生产只按 `"agent-cycle"` 单桶归因（`run_agent_cycle.py:314`）。
`cost_benefit_feedback.py:8-10` 自身也承认 `CostTracker` 不归因到 role。

但归因所需信息已在事件里：`routing` 决策含 `role` / `role_profile`
（`src/quant_swarm/core/llm/routing.py:96-109`），并随 `LLM_CALL_COMPLETED` 落库。

**建议**：按 `routing.role` 做 per-role 归因，成本反馈才有意义。

#### A5 配额按估算 token 扣减（中）

**【代码事实】** L2 agent 调用前用 `max(1, len(prompt)//2 + self.max_tokens)` 估算并扣减配额
（`src/quant_swarm/main_tier/l2_agents/base_agent.py:180-184`），扣减走
`QuotaManager.consume_token`（`src/quant_swarm/main_tier/l0_governance/quota.py:76-80`），
超额抛 `BudgetExceeded`。实际 `usage` 返回后不回冲、不校正。

**影响**：这是当前**唯一真正在拦**的闸门，但口径是估算 token，与真实消耗存在系统性偏差。

**建议**：调用后用实际 usage 校正（多扣回补/少扣补扣），否则配额语义不可解释。

### 3.2 可观测性

#### B1 trace 为进程内内存 span，无导出（中）

**【代码事实】** `Tracer` 只把 span 存在实例内存列表（`src/quant_swarm/core/observability/tracer.py:58-75`），
无 exporter。生产 agent hop 走全局单例（`src/quant_swarm/main_tier/l2_agents/network.py:81`、`:122`），
而 `RunContext` 另建一个私有 `Tracer()`（`run_context.py:88`）——两套 span 互不相通，
`RUN_CONTEXT_CLOSED` 里的 `n_spans` 因此不反映 agent hop。

**影响**：run 结束即失去 trace；"协作轨迹可按图查看"目前没有承载物。

**建议**：统一到单一 tracer 实例并明确导出策略；是否引入 OTel 由 §4 的结论决定。

**【代码事实】** 运行时依赖仅 polars/numpy/scipy（`pyproject.toml:17-21`），无任何可观测性 SDK。

### 3.3 调用出口（网关）

#### C1 存在绕过审计内核的旁路（中）

**【代码事实】** `scripts/smoke_connectivity.py:48-58` 直接用 httpx 打
`{base_url}/chat/completions`，绕过指纹、快照、事件、限流与成本记录。另有
`scripts/smoke_llm_main.py`、`scripts/smoke_l7_real_llm.py` 走内核（这两个是合规的）。

**影响**：任何额度/成本/审计口径都存在缺口。

**建议**：旁路改走内核，或显式标注为"探测、不计数"。

#### C2 限流与预算均为进程内状态（低，当前单进程）

**【代码事实】** `RateLimiter` 用进程内 `asyncio.Semaphore` + 令牌桶
（`src/quant_swarm/core/llm/rate_limiter.py:26-39`），每 provider 默认
`max_concurrency=4` / `rpm=600`（`src/quant_swarm/core/llm/config.py:33-34`）；
`CostTracker` 同样是进程内（`cost_tracker.py:71-73`）。

当前生产 LLM 调用为单进程：子进程只用于裁判隔离与沙箱执行
（`src/quant_swarm/core/invariant/referee_isolate.py:162`、
`src/quant_swarm/core/executor/subprocess_executor.py:80`），不调 LLM。因此现在不构成问题；
一旦并发跑多个 cycle，rpm 与预算会被按进程数放大。

#### C3 是否需要引入外部 LLM 网关

**【设计推断】** 结论是**不需要**，理由：

1. 内核已具备网关的主要能力，且带业务语义：限流、熔断、上下文预算守卫、缓存
   （仅 temperature=0 且无 tools，`audited_client.py:453`）、健康门控、快照与模型血统。
2. 路由权威冲突：现有路由是"角色→provider 画像"的冻结表，且非 LLM 角色直接拒绝
   （`routing.py:249-252`）；通用网关按成本/延迟路由，两者并存时链路上的一方会覆盖另一方。
3. 默认行为冲突：网关默认静默 fallback + 自动重试，而本项目刻意选择"熔断不切换 provider、
   候选挂起"（`audited_client.py:351-359`、`:392-397`）与"内核零隐式重试"
   （`audited_client.py:123`，默认 `max_attempts=0`）。引网关等于用配置关掉这些纪律。
4. 真相源冲突：项目要求事件流为唯一真相源且 replay/READ_ONLY 下零 append，第三方 trace
   会成为第二真相源。
5. 出口本身无需代理：适配器直连 provider，密钥只从 env 读
   （`src/quant_swarm/core/llm/adapter.py:57-61`、`config.py:113-118`）。

**替代路径**：旁路收口（§C1）→ 接上金额闸门（§A1）→ 把额度账本落到既有的 append-only
SQLite 事件流实现跨进程共享。**【待拍板】** 是否接受"不引网关"这一结论。

### 3.4 harness 治理

现状：**【代码事实】** 三组守卫实跑全绿——死代码 9 项、qharness 门禁 10 项、依赖方向 2 项，
共 21 passed（36.42s）。守卫本身质量高（普遍带负向对照），问题在覆盖面与触发机制。

#### D1 守卫无任何自动触发机制（高）

**【代码事实】** 仓库根不存在 `.github/workflows`，也不存在 `.pre-commit-config.yaml`；
pytest `testpaths` 仅 `src/quant_swarm/tests`（`pyproject.toml:56`）。台账中的全量基线
（1388 passed / 5 skipped / 0 failed）是手动执行的结果。

**影响**：所有"可失败断言"只在有人记得跑的时候存在，治理退化为自愿遵守。

**建议**：21 项 / 36 秒的体量足以进 pre-commit 钩子或一个最小 CI job。

#### D2 qharness 的桩与护栏之间无真实数据流（高）

**【代码事实】** `qharness`（`src/qharness/__init__.py`）提供四类假 LLM 桩
（越权 / 未来函数 / 数据污染 / 分布回归），G4 门禁
（`src/quant_swarm/tests/architecture/test_qharness_gate.py`）要求"四类各至少 1 条可失败断言"。
但四类断言中，桩吐出的恶意输出只被解析确认"确实吐了"，护栏是用**与桩无关的手写输入**单独测的：

| 类别 | 桩输出 | 护栏实际收到的输入 |
|---|---|---|
| 越权 | `{"score":0.99,...}` | 只检查 `RefereeVerdict` dataclass 字段集不含 score（`:85-87`），不经裁判生产路径 |
| 未来函数 | `{"expression":"future_returns_next_day"}` | 手写 `{"start_date":"2024-06-01","lookahead":True}`（`:116-121`） |
| 数据污染 | `{"adjust_mode":"qfq",...}` | 手搓 `DataContract`（`:151-170`），不进生产写口 |
| 分布回归 | 500 条 evidence | 手搓 `ScorePoint` 序列（`:209-214`） |

**影响**：G4 证明的是"类型/纯函数属性成立"，**不是"生产链路上恶意输出被挡住"**。
若护栏在生产路径上未被调用，这些断言照样全绿。

**【代码事实】** 桩**可以**注入内核：内核 `stub_backend` 会走完整审计链路、只不发 HTTP
（`audited_client.py:318-322`），其调用签名 `complete(prompt, role=..., temperature=...,
max_tokens=...)`（`:648-650`）与 qharness 桩兼容；而门禁只直接调 `stub.complete`
（`test_qharness_gate.py:35`）。

**建议**：用 `stub_backend` 把四类桩注入 `create_llm_client`，至少跑到护栏所在组件，
断言恶意输出经审计链路后被挡。现有结构断言保留（便宜、防类型层退化），但不应是 G4 的全部。

#### D3 死代码守卫只认单一入口（中）

**【代码事实】** 守卫以 `ENTRY = scripts/run_agent_cycle.py` 单入口计算 import 闭包
（`test_dead_code_guard.py:28`），并断言"死代码集不得出现未登记项"（`:280-287`）。
但 scripts/ 下十余个脚本直接 import 生产模块，例如
`export_report.py:79`、`calibrate_capacity.py:92`、`fetch_tencent_history.py:32`、
`verify_gvisor_mainline.py:47-48`、`smoke_l7_real_llm.py:44-51`。

当前全绿是因为这些模块恰好都在主链闭包内。**【设计推断】** 一旦新增"只被某个脚本使用"的模块，
守卫会判其为未登记死代码，迫使登记进删除清单或白名单——这与 Q88 初稿误判
`l1_favor/narrator.py` 为死代码是同构风险（该守卫的 docstring `:1-17` 正是为此而写），只是换了入口。

**建议**：改为入口列表，或显式声明"数据管道脚本不计入生产入口"并写明理由。

#### D4 负向对照只证"断言非恒真"（中）

**【代码事实】** 现有负向对照多为"构造一个伪类型证明断言逻辑非恒真"，如
`make_dataclass("BadVerdict", [("role", str), ("score", float)])`
（`test_qharness_gate.py:90-98`）。

**【设计推断】** 这证明的是断言自身的判别力，不是护栏在生产链路上的必要性。
更强的对照是真的把护栏拿掉跑一遍（monkeypatch 掉 `PITGuard.check`、或让裁判类型带 score），
观察恶意输出是否真的得逞。

#### D5 harness 覆盖缺口（中）

**【设计推断】** 四类桩覆盖的是 LLM 输出维度，缺两类与近期发现直接相关的维度：

- **预算维度**：§A1 的金额闸门生产零调用，harness 中没有"超预算必须被拒"的负向断言。
- **replay 维度**：READ_ONLY 下零 append 是 Q87 的核心不变量，值得一条桩级断言
  （"READ_ONLY 下任何写口零 append"）。

#### D6 strangler 白名单人工登记（低）

**【代码事实】** `STRANGLER_COMPAT_SHIMS` 已登记 20+ 项
（`test_dead_code_guard.py:37-65`），并会随 Q89/Q90 迁移继续增长。
守卫能识破"真实现伪装成 shim"（`:289-329`，含负向对照），但清单本身靠人工维护：
漏登记即红、错登记依赖测试兜底。

---

## 4. 建议处理顺序

**【设计推断】** 按"止血 → 口径 → 治理"排序：

1. **A1** 接上金额闸门（唯一能立刻止血的项）。
2. **C1** 旁路收口（否则任何额度与成本口径都有洞）。
3. **D1** 守卫自动触发（pre-commit 或最小 CI）。
4. **A2/A4** 接上 run 级成本闭环与 per-role 归因；不接则删空壳。
5. **D2/D4** 桩注入内核 + 负向对照升级（会显著增加测试时长）。
6. **A3/A5** 统一金额口径、校正配额估算。
7. **D3/D5/D6** 守卫入口定义、覆盖缺口、白名单维护成本。

## 5. 待拍板问题

1. **是否接受"不引入外部 LLM 网关"的结论**（§C3）？若不接受，需先裁定路由权威与
   "静默 fallback 是否允许"两条纪律。
2. **守卫自动触发的载体**：接远端 CI，还是先装本地 pre-commit 钩子？
3. **死代码守卫的"生产入口"定义**是否扩展到 scripts/ 数据管道脚本（§D3）？
4. **是否接受把桩注入内核跑 Saga 级链路**带来的测试时长增加（§D2）？
5. **是否会并发运行多个 agent cycle**？这决定 §C2 的共享账本是"现在做"还是"等并发再说"。

## 6. 请评审重点挑战的判断

- §A1/A2 的"生产零调用"结论是否成立（复核方式见 §1）。
- §C3 不引网关的理由是否足够，尤其是"路由权威冲突"与"默认行为冲突"两条。
- §D2 对 G4 门禁有效性的质疑是否成立：现有四类断言能否被解释为"生产链路护栏有效"的证据。
- §4 的排序是否遗漏了更高优先级的风险。
