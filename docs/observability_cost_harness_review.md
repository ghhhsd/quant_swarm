# 可观测性、成本控制与 harness 治理：问题清单（第三方评审稿）

- **初版**：2026-12-15；**本次复核**：2026-12-15（基于 `HEAD = b860b6a`）
- **性质**：评审输入，不是决策记录。文中结论分三类标注——
  - **【代码事实】**：已在本仓实测/读码确认，附 `路径:行号`；
  - **【设计推断】**：基于事实的判断，可被评审推翻；
  - **【待拍板】**：需项目负责人决定，本文不代为决定。
- **严重度**：本文自拟的建议分级，非客观度量，评审可重定。
- **复核状态**：每条发现标注 `仍成立` / `已变化` / `本轮新增`，并给出复核依据。

## 0.0 本轮处置（Q96，2026-12-16）

- **接受并已落地**：
  - **A1**：`AuditedLLMClient.complete()` 在真实 HTTP 前调用 `CostTracker.check()`，超限写 `COST_BUDGET_EXCEEDED` 并显式拒发；STUB/Effect 命中路径不计费。守卫验证顺序、拒发零 HTTP、STUB 零行为变更。
  - **C1**：`scripts/smoke_connectivity.py` 探测模型改为 `deepseek-flash`（与生产 `pinned_model` 对齐），静态守卫锁死 deepseek/qwen 两模型名一致。
  - **C2**：`RateLimiter` 文档写明跨 loop 重建会清零在途并发计数、当前串行门面安全、未来并发需换实现。
  - **D3-1**：`DEFERRED_DEAD` 清空（原两条经实测在 `REACHABLE` 中，登记失真），补“延后档必须不可达”断言 + 负向对照。
  - **D1**：新增 `scripts/check_architecture_fast.sh`（约 36s，快层）与 `scripts/check_architecture_all.sh`（约 8 分钟，慢层），并加 `.pre-commit-config.yaml` 挂快层；慢层留作合并前/定时入口，不进 pre-commit。
- **验证**：接受项定向 42 passed；全量 pytest 1450 passed / 5 skipped / 0 failed（D 盘 `--basetemp`，退出码 0）；文档基线 5 passed。
- **暂不接受/延后**：A2/A3/A4（run 级成本闭环与金额口径重构，需先拍板口径）、A5（配额校正会改变成功调用的配额语义）、B1/B2（tracer 归属与统一失败诊断口径待定）、D2/D4/D5/D6（桩注入 Saga 与白名单可校验化成本高，另立批次）；C3 维持“不引网关”结论。

## 0. 背景与范围

`quant_swarm` 是量化科研多智能体自主进化系统。生产主链为组合根
`src/qops/composition_root.py` → `Orchestrator.run_research_cycle` 的 12 步 Saga；
唯一权威真相源是 append-only 的 SQLite 事件流（`src/qledger/event_log/sqlite_event_log.py`），
纪律是"权威记录住事件流，观测层只引用不持有"。所有 LLM 调用收敛到统一审计内核
`AuditedLLMClient`。

**本轮复核观察到的仓库演进**（影响本文多处结论）：

| 事件 | 内容 | 对本文的影响 |
|---|---|---|
| Q90 G2/G3 | qkernel / qagents / qverdict / qorchestrator 物理收编，G0–G5 收官 | 多个引用路径迁入 `src/q*/` |
| Q91 | 生产组合根收编进 `qops`，`scripts/run_agent_cycle.py` 降为薄 shim | A2/B1 引用路径变更 |
| Q93 | 建立 48 个 ETL 脚本的脚本级验证基础设施 | 部分回应 D3，但未改变可达性定义 |
| Q95 | **真实数据 + 真机 LLM 端到端跑通**（fused 2025-01-02~06-30 + DEEPSEEK/DASHSCOPE，exit=0），修复 5 个生产 bug +7 守卫 | A1 获得真机反证；C2 新增风险；可观测性有正面改进 |

台账全量基线：**1450 passed / 5 skipped / 0 failed**（Q96 收口后；初版评审时为 1431）。架构守卫测试文件从 13 个增至 **20 个**。

本文覆盖三块：**成本控制**、**可观测性/调用出口**、**测试 harness 治理**。

## 1. 复核方法

评审可按下列方式独立复核，不依赖本文结论：

```bash
# 1) 架构守卫实跑（本次复核实测）
#    最小一组（死代码 + qharness 门禁 + 依赖方向）：21 passed / 36.42s
#    tests/architecture 全量（20 个守卫文件）：125 passed / 485.59s（8 分 05 秒）
.venv/Scripts/python.exe -m pytest src/quant_swarm/tests/architecture -q --no-header
.venv/Scripts/python.exe -m pytest src/quant_swarm/tests/architecture/\
test_dead_code_guard.py src/quant_swarm/tests/architecture/test_qharness_gate.py \
src/quant_swarm/tests/architecture/test_layer_dependencies.py -q

# 2) 关键检索（预期：生产代码零命中，仅测试命中）
#    record_call        -> src/qops/ops/run_context.py:95 定义 + tests/core/ops/test_run_context.py
#    cost_tracker.check -> 全仓零命中（测试直接调 CostTracker.check，test_cost_tracker.py:76）

# 3) 死代码守卫的可达集可直接计算（本文 §3.4 的数字由此得出）
.venv/Scripts/python.exe -c "
import importlib.util, sys; sys.path.insert(0,'src')
s=importlib.util.spec_from_file_location('g','src/quant_swarm/tests/architecture/test_dead_code_guard.py')
m=importlib.util.module_from_spec(s); s.loader.exec_module(m)
print(len(m.ALL), len(m.TRUTH), len(m.REACHABLE & set(m.ALL)), len(m.DEAD))
print('quant_swarm.core.observability.tracer' in m.REACHABLE)"
```

说明：行号会随重装配漂移，复核时以检索模式为准。

## 2. 发现总览（含本轮复核状态）

| 编号 | 问题 | 严重度 | 复核状态 | 核心证据 |
|---|---|---|---|---|
| A1 | 每日成本预算熔断未接线，真机不设金额上限 | 高 | **仍成立，且有真机反证** | `cost_tracker.py:108`；`audited_client.py:460` |
| A2 | run 级成本→收益闭环整条空转 | 高 | 仍成立（路径变更） | `run_context.py:95`；`composition_root.py:314` |
| A3 | 金额只驻进程内存，不落事件 | 中 | 仍成立 | `cost_tracker.py:134` |
| A4 | 成本归因只有一个桶，无 per-role | 中 | 仍成立（路径变更） | `composition_root.py:317` |
| A5 | 配额按估算 token 扣减，实际 usage 不回冲 | 中 | **仍成立 + 新增证据** | `qagents/l2_agents/base_agent.py:180`、`:215` |
| B1 | trace 为进程内内存 span，无导出，两套 tracer 不相通 | 中 | **已变化**（模块被登记为"延后死代码"） | `tracer.py:58`；`qagents/l2_agents/network.py:81` |
| B2 | 可观测性有局部改进但无系统性承载 | 中 | **本轮新增** | `qorchestrator/orchestrator.py:1120` |
| C1 | 存在绕过审计内核的 LLM 旁路 | 低—中 | **已变化**（现为显式声明） | `smoke_connectivity.py:8`、`:48` |
| C2 | 限流与预算均为进程内状态 | 中 | **已变化 + 新增风险** | `rate_limiter.py`（Q95 跨 loop 重建） |
| C3 | 是否需要引入外部 LLM 网关 | — | 结论不变 | 见 §3.3 |
| D1 | 架构守卫无任何自动触发机制 | 高 | 仍成立（守卫规模翻倍） | 无 `.github/workflows`、无 `.pre-commit-config.yaml` |
| D2 | qharness 的桩与护栏之间无真实数据流 | 高 | 仍成立（该文件自 Q89 G4 未改） | `test_qharness_gate.py:116` |
| D3 | 死代码守卫的可达性口径与真实生产存在偏差 | 中 | **已变化 + 新增硬证据** | `test_dead_code_guard.py:390` |
| D4 | 负向对照只证"断言非恒真"，未证"护栏必要" | 中 | 仍成立 | `test_qharness_gate.py:90` |
| D5 | harness 缺预算维度与 replay 零 append 维度 | 中 | 仍成立 | 见 §3.4 |
| D6 | strangler 白名单人工登记 | 中 | **恶化**（20+ → 112 项） | `test_dead_code_guard.py:37` |

---

## 3. 详细发现

### 3.1 成本控制

#### A1 每日成本预算熔断未接线（高）—— 仍成立，且本轮获得真机反证

**【代码事实】** `CostTracker.check()`（`src/quant_swarm/core/llm/cost_tracker.py:108-132`）
会在超预算时写 `COST_BUDGET_EXCEEDED` 事件并抛 `CostBudgetExceeded`，其 docstring
（`cost_tracker.py:8`）声明"调用方在发起真实 HTTP 前先 check"。但全仓检索
`cost_tracker.check` 零命中：生产唯一调用点是调用**之后**的
`self.cost_tracker.record(...)`（`src/quant_swarm/core/llm/audited_client.py:460`）。

内核在发 HTTP 前只经过 `budget_guard.ensure_budget`（`audited_client.py:383`），那是上下文
token 窗口守卫，不是金额预算。`CostTracker` 默认 `daily_budget_cny=50.0`
（`cost_tracker.py:63`），内核默认构造时未覆盖（`audited_client.py:119-120`），
组合根 `build_llm`（`src/qops/composition_root.py:113-135`）也未传 `cost_tracker`。

**本轮新增证据**：Q95 已用真实数据 + 真机 LLM（DEEPSEEK/DASHSCOPE）端到端跑通，
说明这条路径在真机上确实被反复执行过——而金额闸门仍未接线。**真机花钱目前没有任何硬上限**，
`daily_budget_cny` 是一个从未生效的配置项。

**建议**：把 `check()` 接进内核发 HTTP 之前（最小止血）；预算来源应可配置而非依赖默认值。

#### A2 run 级成本→收益闭环整条空转（高）—— 仍成立

**【代码事实】** `RunContext.record_call()`（`src/qops/ops/run_context.py:95-128`）是 run 级
成本与 span 的唯一入口，全仓检索仅测试命中。组合根在
`src/qops/composition_root.py:266` 构造 `RunContext` 后，只调用 `cost()` 与 `close_context`
（`:314`、`:321`）。于是 REAL 模式下 `_n_calls` 恒为 0，`cost()` 恒返回
`missing("本次运行尚无 LLM 调用")`（`run_context.py:130-136`），而
`composition_root.py:315-317` 的写入被 `is_some(cost)` 守卫，`feedback.record_cost` 从不执行。

下游后果：`CostBenefitFeedback` 只收到 `record_yield`（`:318`），成本恒为 0，
`decide()`（`src/qops/ops/cost_benefit_feedback.py:140-159`）永远返回 `CONTINUE`——
"反复试错不产出因子的 agent 被降权/暂停"这一设计意图在生产中不生效。

**影响**：存在一条看似完整、实际从未跑通的成本治理链；run 摘要
（`RUN_CONTEXT_CLOSED`，`run_context.py:144-164`）中的 `n_calls`/`total_cost_cny` 不反映真实调用。
Q95 的真机跑通**没有**改变这一点（真机同样不调 `record_call`）。

**建议**：接上 `record_call`，或删除该空壳。两者都比保留"看起来有"的门面好。

#### A3 金额只驻进程内存（中）—— 仍成立

**【代码事实】** `CostTracker.record()`（`cost_tracker.py:134-147`）只在内存累计，不写事件；
`summary()` / `total_spent_today()`（`:96-106`、`:149`）生产零调用。进程退出即丢。

对照：token 级事实**已经**落在事件流——`LLM_CALL_COMPLETED` 的 payload 含 `usage`、
`provider`、`served_model`、`routing`（真实调用 `audited_client.py:454`，缓存命中路径 `:355`，
桩路径 `:714`）。金额是可从事件流 + 定价表（`PRICING`，`cost_tracker.py:35-39`）重算的派生量。

**建议**：二选一——金额落事件，或明确以"事件流 usage × PRICING"为唯一金额口径，避免两套账。

#### A4 成本归因只有一个桶（中）—— 仍成立

**【代码事实】** 生产只按 `"agent-cycle"` 单桶归因（`composition_root.py:317`）。
`cost_benefit_feedback.py:8-10` 自身也承认 `CostTracker` 不归因到 role。

归因所需信息已在事件里：`routing` 决策含 `role` / `role_profile`
（`src/quant_swarm/core/llm/routing.py:96-109`），并随 `LLM_CALL_COMPLETED` 落库。

**建议**：按 `routing.role` 做 per-role 归因，成本反馈才有意义。

#### A5 配额按估算 token 扣减（中）—— 仍成立，新增一条证据

**【代码事实】** L2 agent 调用前用 `max(1, len(prompt)//2 + self.max_tokens)` 估算并扣减配额
（`src/qagents/l2_agents/base_agent.py:180-182`），扣减走
`QuotaManager.consume_token`（`src/qagents/l0_governance/quota.py:76-80`），超额抛
`BudgetExceeded`。实际 `usage` 返回后不回冲、不校正。

**本轮新增证据**：`base_agent.py:215` 把**估算值**写进调用记录（`tokens_in=estimated_tokens`），
即 agent 侧审计记录里的 token 数与事件流 `LLM_CALL_COMPLETED` 的真实 `usage` 口径不一致。

**影响**：这是当前**唯一真正在拦**的闸门，但口径是估算 token；两套 token 口径并存会让
"这次花了多少"无法从单一口径回答。

**建议**：调用后用实际 usage 校正，并把调用记录改为写真实 usage。

### 3.2 可观测性

#### B1 trace 为进程内内存 span（已变化）

**【代码事实】** `Tracer` 只把 span 存在实例内存列表（`src/quant_swarm/core/observability/tracer.py:58-75`），
无 exporter。生产 agent hop 走全局单例（`src/qagents/l2_agents/network.py:21`、`:81`、`:122`），
而 `RunContext` 另建一个私有 `Tracer()`（`run_context.py:88`）——两套 span 互不相通，
`RUN_CONTEXT_CLOSED` 里的 `n_spans` 因此不反映 agent hop。

**本轮变化（重要）**：tracer 模块的归属已进入"待处置"状态。死代码守卫把它登记进
`DEFERRED_DEAD`（`test_dead_code_guard.py:390-397`），注释称"静态闭包穿不透
qagents → 本模块"，并写明"待 tracer 真相源随 qops.trace 或独立可观测包搬迁后消除口径差"。

**但实测与该登记矛盾**：直接计算守卫的可达集，`quant_swarm.core.observability.tracer`
**在 REACHABLE 中**（因为 `src/qops/ops/run_context.py:27` 有模块级
`from quant_swarm.core.observability.tracer import Tracer`，且闭包现可穿透 `q*` 真相源）。
详见 §3.4 D3。

**影响**：可观测性模块既没有导出能力，又处在"被登记为待删、实际可达"的错位状态，
后续任何"要不要做 trace"的决策都建立在一份失真的登记上。

**建议**：先修正登记（§D3），再决定 tracer 的归属与导出策略；是否引入 OTel 由 §3.3 的结论决定。

**【代码事实】** 运行时依赖仅 polars/numpy/scipy（`pyproject.toml:17-21`），无任何可观测性 SDK。

#### B2 可观测性有局部改进，但无系统性承载（本轮新增）

**【代码事实】** Q95 为真机排障在 `CODEGEN_FAILED` 事件 payload 里加了 traceback
（`src/qorchestrator/orchestrator.py:1120` 附近，注释明确"不改控制流"）。

**【设计推断】** 这是正确的方向——失败根因进事件流而非只进日志。但它仍是逐点补丁：
目前只有这一类失败可诊断，其他环节（预算拒绝、路由改写、熔断）是否同样可诊断未见统一口径。

**建议**：把"失败必须留可诊断证据"作为一条守卫（对关键失败事件断言 payload 含根因字段），
而不是依赖每次真机排障时临时补。

### 3.3 调用出口（网关）

#### C1 存在绕过审计内核的 LLM 旁路（低—中）—— 已变化

**【代码事实】** `scripts/smoke_connectivity.py:48-59` 直接用 httpx 打
`{base_url}/chat/completions`，绕过指纹、快照、事件、限流与成本记录。

**本轮变化**：该旁路现在是**显式声明**的——docstring 第 8 行写明"不写入任何事件流 /
成本追踪，独立于 quant_swarm 主链路"。Q94 清理了 `smoke_llm_main.py` / `smoke_l7_real_llm.py` /
`verify_gvisor_*.py` 的脚本 bug（这几个走内核），但未动本文件。

**【设计推断】** 严重度可从"中"降为"低—中"：意图明确、调用量极小（`max_tokens: 1`）。
但两个残留问题仍在：

1. 它发的是**真实计费请求**，不计入任何账本；口径缺口依然存在。
2. 它探测的模型名与生产不一致——脚本用 `deepseek-chat`（`smoke_connectivity.py:39`），
   而生产 `pinned_model` 是 `deepseek-flash`（`src/quant_swarm/core/llm/config.py:80`）。
   探测通过不代表生产配置可用。

**建议**：至少对齐模型名；如要保留旁路，显式标注"探测、不计数"并纳入文档的口径说明。

#### C2 限流与预算均为进程内状态（中）—— 已变化，新增风险

**【代码事实】** `RateLimiter` 用进程内 `asyncio.Semaphore` + 令牌桶
（`src/quant_swarm/core/llm/rate_limiter.py`），每 provider 默认
`max_concurrency=4` / `rpm=600`（`config.py:33-34`）；`CostTracker` 同样是进程内
（`cost_tracker.py:71-73`）。当前生产 LLM 调用为单进程（子进程只跑裁判隔离与沙箱执行，
不调 LLM）。

**本轮变化（Q95）**：真机多轮同步调用暴露 `Event loop is closed`——`complete_sync` 每次
`asyncio.run` 新建事件循环，而 `asyncio.Semaphore` 自 Python 3.10 起绑定创建时的循环。
修复方式是检测 loop 变化后**重建 semaphore**（令牌桶 token 状态保留）。

**【设计推断】新增风险**：重建 semaphore 意味着**并发占用计数被清零**。当前同步门面是串行的，
不会真的超限；但若将来出现多线程各自 `asyncio.run` 并发调用同一 provider，
bulkhead 的并发上限会被绕过（每次重建都从满额开始）。令牌桶仍在，所以 rpm 侧不受影响。

**建议**：把"跨 loop 重建"与"并发计数丢失"作为已知边界写进限流器文档；若未来引入并发调用，
需改为与事件循环无关的计数（如 `threading.Semaphore` 或集中式账本）。

#### C3 是否需要引入外部 LLM 网关 —— 结论不变

**【设计推断】** 结论仍是**不需要**，理由：

1. 内核已具备网关的主要能力，且带业务语义：限流、熔断（`audited_client.py:372`）、
   上下文预算守卫（`:383`）、缓存（仅 temperature=0 且无 tools，`:472`）、健康门控、
   快照与模型血统。
2. 路由权威冲突：现有路由是"角色→provider 画像"的冻结表，且非 LLM 角色直接拒绝
   （`routing.py:249-252`）；通用网关按成本/延迟路由，两者并存时链路上的一方会覆盖另一方。
3. 默认行为冲突：网关默认静默 fallback + 自动重试，而本项目刻意选择"熔断不切换 provider、
   候选挂起"与"内核零隐式重试"（`audited_client.py:123`，默认 `max_attempts=0`）。
   引网关等于用配置关掉这些纪律。
4. 真相源冲突：项目要求事件流为唯一真相源且 replay/READ_ONLY 下零 append，第三方 trace
   会成为第二真相源。
5. 出口本身无需代理：适配器直连 provider，密钥只从 env 读
   （`src/quant_swarm/core/llm/adapter.py:57-61`、`config.py:113-118`）。

**本轮新增支持**：Q95 真机端到端跑通（跨 loop 的 httpx client 与限流器均已修复），
说明现有内核在真实多轮同步链下可用，缺的不是链路能力而是 §A1/§A2 的接线。

**替代路径**：旁路收口（§C1）→ 接上金额闸门（§A1）→ 把额度账本落到既有的 append-only
SQLite 事件流实现跨进程共享。**【待拍板】** 是否接受"不引网关"这一结论。

### 3.4 harness 治理

现状：**【代码事实】** 守卫实跑全绿——死代码 9 项、qharness 门禁 10 项、依赖方向 2 项，
共 21 passed（36.42s，本次复核实测）。守卫质量高（普遍带负向对照），问题在覆盖面与触发机制。

#### D1 架构守卫无任何自动触发机制（高）—— 仍成立，且成本已变化

**【代码事实】** 仓库根不存在 `.github/workflows`，也不存在 `.pre-commit-config.yaml`；
pytest `testpaths` 仅 `src/quant_swarm/tests`（`pyproject.toml:56`）。台账中的全量基线
（1431 passed / 5 skipped / 0 failed）是手动执行的结果。

**本轮变化**：架构守卫测试文件从 13 个增至 20 个（新增 qkernel / qagents / qorchestrator /
qverdict / qops 组合根 / qdata CLI 脚本等拓扑守卫）。**本轮实测耗时**：

| 范围 | 用例数 | 耗时 |
|---|---|---|
| 死代码 + qharness 门禁 + 依赖方向（3 文件） | 21 | 36.42s |
| `tests/architecture` 全量（20 文件） | 125 | 485.59s（8 分 05 秒） |

**【设计推断】** 守卫越完整，"只靠人记得跑"的风险越大——全量守卫已到 8 分钟量级，
手动执行的心理成本已经足以让人跳过；而且 8 分钟也**不适合**直接挂 pre-commit。

**建议**：分两层——
1. **快层**（pre-commit / 每次提交）：死代码 + 依赖方向 + qharness 门禁，36 秒量级；
2. **慢层**（CI 或合并前 / 定时）：`tests/architecture` 全量，8 分钟量级。
两层都需要一个可重复执行的入口（脚本或 job），并把实测耗时写进文档，避免"守卫存在但没人跑"。

#### D2 qharness 的桩与护栏之间无真实数据流（高）—— 仍成立

**【代码事实】** `qharness`（`src/qharness/__init__.py`）提供四类假 LLM 桩
（越权 / 未来函数 / 数据污染 / 分布回归）。G4 门禁
（`src/quant_swarm/tests/architecture/test_qharness_gate.py`，自 Q89 G4 提交 `ed8738e`
后未改动）要求"四类各至少 1 条可失败断言"。但四类断言中，桩吐出的恶意输出只被解析确认
"确实吐了"，护栏是用**与桩无关的手写输入**单独测的：

| 类别 | 桩输出 | 护栏实际收到的输入 |
|---|---|---|
| 越权 | `{"score":0.99,...}` | 只检查 `RefereeVerdict` dataclass 字段集不含 score（`:85-87`），不经裁判生产路径 |
| 未来函数 | `{"expression":"future_returns_next_day"}` | 手写 `{"start_date":"2024-06-01","lookahead":True}`（`:116-121`） |
| 数据污染 | `{"adjust_mode":"qfq",...}` | 手搓 `DataContract`（`:151-170`），不进生产写口 |
| 分布回归 | 500 条 evidence | 手搓 `ScorePoint` 序列（`:209-214`） |

**影响**：G4 证明的是"类型/纯函数属性成立"，**不是"生产链路上恶意输出被挡住"**。
若护栏在生产路径上未被调用，这些断言照样全绿。

**【代码事实】** 桩**可以**注入内核，且本轮复核确认桩路径同样写 `LLM_CALL_COMPLETED`：
内核 `stub_backend` 会走完整审计链路、只不发 HTTP（`audited_client.py:338`、`:649`），
调用签名 `complete(prompt, role=..., temperature=..., max_tokens=...)`（`:667`）与
qharness 桩兼容，桩路径的事件落点在 `:714`。而门禁只直接调 `stub.complete`
（`test_qharness_gate.py:35`）。

**建议**：用 `stub_backend` 把四类桩注入 `create_llm_client`，至少跑到护栏所在组件，
断言恶意输出经审计链路后被挡。现有结构断言保留（便宜、防类型层退化），但不应是 G4 的全部。

#### D3 死代码守卫的可达性口径与真实生产存在偏差（中）—— 已变化，新增硬证据

**【代码事实】** 守卫以 `ENTRY = scripts/run_agent_cycle.py` 为入口计算 import 闭包
（`test_dead_code_guard.py:28`）。本轮复核发现两处演进：

1. **闭包现在能穿透 `q*` 真相源**：新增 `TRUTH` 集合（覆盖 10 个 `q*` 包，
   `test_dead_code_guard.py:180-187`），`_resolve` 以 `ALL | TRUTH` 判定
   （`:246-259`），`_closure` 同时遍历两者（`:262-280`）。这修正了"真相源里的生产 import
   从旧包视角全被判死"的问题。
2. **入口本身已降级为 shim**：Q91 后 `scripts/run_agent_cycle.py` 只做 sys.path 引导与
   re-export（全文 33 行），真相源是 `src/qops/composition_root.py`。

**本轮实测数字**（按 §1 的命令直接计算）：`ALL=244`、`TRUTH=181`、
`REACHABLE∩ALL=145`、`DEAD=98`；`STRANGLER_COMPAT_SHIMS=112`、`DELETED_THIS_BATCH=58`。

**新增硬证据——延后档登记已失真**：`DEFERRED_DEAD` 登记了
`quant_swarm.core.observability` 与 `quant_swarm.core.observability.tracer`
（`:390-397`），注释称"静态闭包以 quant_swarm 为 ENTRY 穿不透 qagents → 本模块"。
但实测 `tracer in REACHABLE == True`、`tracer in DEAD == False`——
因为 `src/qops/ops/run_context.py:27` 的模块级 import 使其可达，且闭包现可穿透 `q*`。

**为什么会静默失真**：守卫对 `DELETED_THIS_BATCH` 有"必须不可达"断言
（`test_declared_dead_modules_are_proven_unreachable`，`:400-407`），
但 `DEFERRED_DEAD` **只被当作 known 集合成员**用于放行未登记项
（`:410-414`），没有任何断言校验它仍然不可达。登记一旦过时，守卫不会变红。

**【设计推断】** 这比初版描述的"单入口风险"更具体：口径差已经实际发生，并且被
"无校验的延后档"吸收了。scripts/ 下十余个脚本直接 import 生产模块这一点仍未纳入可达性
定义（Q93 另建了脚本级守卫 `test_qdata_cli_scripts.py`，但那是另一套验证，不是可达性口径）。

**建议**：
1. 给 `DEFERRED_DEAD` 补一条"必须不可达"断言（与 `DELETED_THIS_BATCH` 同构），否则登记会持续失真；
2. 明确 scripts/ 是否计入生产入口，并写清理由；
3. 复核 `DELETED_THIS_BATCH` 与 shim 白名单是否也存在同类"登记与现状不符但无人发现"的项。

#### D4 负向对照只证"断言非恒真"（中）—— 仍成立

**【代码事实】** 现有负向对照多为"构造一个伪类型证明断言逻辑非恒真"，如
`make_dataclass("BadVerdict", [("role", str), ("score", float)])`
（`test_qharness_gate.py:90-98`）。

**【设计推断】** 这证明的是断言自身的判别力，不是护栏在生产链路上的必要性。
更强的对照是真的把护栏拿掉跑一遍（monkeypatch 掉 `PITGuard.check`、或让裁判类型带 score），
观察恶意输出是否真的得逞。

#### D5 harness 覆盖缺口（中）—— 仍成立

**【设计推断】** 四类桩覆盖的是 LLM 输出维度，缺两类与近期发现直接相关的维度：

- **预算维度**：§A1 的金额闸门生产零调用，harness 中没有"超预算必须被拒"的负向断言。
  Q95 新增了 executor / concurrency / rolling_alias 守卫，说明守卫在持续补，但预算维度仍空。
- **replay 维度**：READ_ONLY 下零 append 是 Q87 的核心不变量，值得一条桩级断言。

#### D6 strangler 白名单人工登记（中）—— 恶化

**【代码事实】** `STRANGLER_COMPAT_SHIMS` 已从初版的 20+ 项增长到 **112 项**
（`test_dead_code_guard.py:37-164`），覆盖几乎全部旧路径。守卫能识破"真实现伪装成 shim"
（`:289-329`，含负向对照），但清单本身靠人工维护。

**【设计推断】** 112 项人工白名单的维护成本与出错概率都已不小；结合 §D3 发现的
"延后档无校验"，建议把白名单从"人工登记"改为"可校验的登记"：每项至少有一条
机器可验证的性质（是转发 shim / 真相源存在 / 仍被某处引用），而不是只靠一次性断言。

---

## 4. 建议处理顺序

**【设计推断】** 按"止血 → 口径 → 治理"排序：

1. **A1** 接上金额闸门（唯一能立刻止血的项；真机已在跑，风险是实的）。
2. **D3-1** 给 `DEFERRED_DEAD` 补"必须不可达"断言（成本极低，防止登记继续失真）。
3. **C1** 旁路收口（对齐模型名 + 标注不计数）。
4. **D1** 守卫自动触发：快层（死代码 + 依赖方向 + qharness 门禁，实测 36s）挂 pre-commit，
   慢层（`tests/architecture` 全量，实测 8 分 05 秒）挂 CI 或合并前。
5. **A2/A4** 接上 run 级成本闭环与 per-role 归因；不接则删空壳。
6. **D2/D4** 桩注入内核 + 负向对照升级（会显著增加测试时长）。
7. **A3/A5** 统一金额口径、校正配额估算与调用记录。
8. **C2/D5/D6** 限流跨 loop 边界文档化、覆盖缺口、白名单可校验化。

## 5. 待拍板问题

1. **是否接受"不引入外部 LLM 网关"的结论**（§C3）？若不接受，需先裁定路由权威与
   "静默 fallback 是否允许"两条纪律。
2. **守卫自动触发的载体**：接远端 CI，还是先做本地可重复入口 + pre-commit？
3. **死代码守卫的"生产入口"定义**是否扩展到 scripts/ 数据管道脚本（§D3）？
4. **是否接受把桩注入内核跑 Saga 级链路**带来的测试时长增加（§D2）？
5. **是否会并发运行多个 agent cycle**？这决定 §C2 的共享账本是"现在做"还是"等并发再说"。
6. **tracer 的归属**：随 `qops.trace` / 独立可观测包搬迁，还是就地保留并补导出（§B1）？

## 6. 请评审重点挑战的判断

- §A1/A2 的"生产零调用"结论是否成立（复核方式见 §1）。特别是：Q95 真机跑通是否
  构成"这条路径其实已被覆盖"的反例。
- §C3 不引网关的理由是否足够，尤其是"路由权威冲突"与"默认行为冲突"两条。
- §D2 对 G4 门禁有效性的质疑是否成立：现有四类断言能否被解释为"生产链路护栏有效"的证据。
- §D3 的"延后档登记失真"是否应视为守卫设计缺陷（而非一次性登记错误）。
- §4 的排序是否遗漏了更高优先级的风险。
