# Agent 岗位面试模拟问答（治理型多智能体版）

> 使用说明：本文件对应你准备的四段项目介绍。每节先给「你讲什么」，再给「面试官会怎么追」，最后给「代码证据」。  
> 所有事实均来自本仓库真实代码，已逐条核对文件与行号，被追问时可直接翻。  
> **重要**：第 1.1 题是你介绍稿里唯一需要校正口径的地方，务必先看。

---

## 0. 开场：30 秒版与 90 秒版

### 30 秒版（自我介绍时用）

> 我做的是一个 A 股量化科研的多 Agent 自主进化系统。核心不是"让 LLM 挖因子"，而是**把 Agent 当成一个会失败、会漂移、会越权的分布式系统来治理**：事件溯源做唯一事实源、Saga 补偿保证长链路一致、冻结路由表禁止静默 fallback、参数级 PIT 守卫防未来函数、裁判角色在代码层被永久排除在可进化集合外。判据很朴素——**Agent 产出的任何结论，我必须能回答"它凭什么"和"它有没有作弊"**。

### 90 秒版（项目深挖环节用）

> 系统分三层治理：
>
> **第一层是协作层**。编排是一条显式阶段流水线（`run_research_cycle` 里 `saga.add_step` 逐个注册），不是让 LLM 自由决定下一步。所有状态变更只写事件流，演化树、因子记忆、技能库全部是事件的投影视图——这意味着任何一轮研究都能完整重放审计。
>
> **第二层是 LLM 调用层**。角色到 provider 是一张**冻结路由表**，带哈希、进重放、不允许运行时按成本临场调度；熔断、限流、预算、缓存都在这一层；每个 LLM 输出过防御性解析 + 本地 schema 校验，不信任模型自己说"我返回了合法 JSON"。
>
> **第三层是反作弊层**，也是最难的部分。Agent 天然倾向于"挖出看起来很显著的因子"，所以我做了三件事：PIT 守卫在**参数级**拦未来数据；统计上用 Newey-West 处理自相关、用批次内 BH-FDR 控制多重检验；裁判角色（validator / risk_guard / position_reviewer）在 `role_taxonomy` 里归类为 `INVARIANT_REFEREE`，**永久排除在可演化集合外**，而且它们根本不配 provider——判分标准不容二主。

---

## 1. 模块一：受治理的多智能体协作架构

### Q1.1 ⚠️「你说 11 个阶段，具体是哪 11 个？」

**这是你介绍稿里唯一的数字风险点，必须先校正。**

代码里 `run_research_cycle` 实际注册了 **12 个 SagaStep**。你介绍稿写 11，是因为 `l5_invariant_referees`（裁判三票）是 v5.9 G4 后续插入的子状态，此前确实是 11 节点（代码注释里还留着"11 节点无一注册"的历史痕迹）。

**推荐应答（把校正变成加分）：**

> 严格说现在是 **12 个 Saga 阶段**，我讲"11 阶段"是指业务主链路，后来在 L5 前面插了一个裁判子状态。  
> 按顺序是：  
> `l0_freeze_and_invariants` → `l1_research_policy` → `l1_narrator` → `l1_proxy_screen` → `l2_agent_coding` → `l4_sandbox_and_backtest` → **`l5_invariant_referees`（裁判三票）** → `l5_vag_gate` → `l5_ablation` → `l6_shadow` → `l6_promotion` → `l7_evolution_tick`。  
> 分七层：L0 冻结与不变量、L1 叙事与因子入口、L2 编码、L4 沙箱回测、L5 三道统计门、L6 影子与晋升、L7 进化。  
> 中间跳过的 L3 是精英池辅助函数，不在主链上——**刻意不入链，因为它没有独立的状态产出**。

**如果面试官追问「为什么裁判要单独插一个阶段，不放在统计门里？」**

> 因为职责不同。统计门（`l5_vag_gate`）判的是"这个因子统计上够不够格"，裁判判的是"这个因子**有没有作弊**"——比如表达式里藏了 `__import__`、`eval(`、`open(`、`subprocess`，或者参数带了 holdout 标记。  
> 而且裁判必须是**串行短路**：一票拒绝就停，但被短路的票仍然写一条 `executed=False` 的事件，理由记"短路未执行"。这样既省算力，又保留"另外两票本会怎样"的信息边界——**不伪造它们的实际判定**。

**代码证据**

- `src/quant_swarm/orchestration/orchestrator.py:366-385`（12 个 `saga.add_step`）
- `src/quant_swarm/core/invariant/referee_panel.py:1-25`（`REFEREE_ORDER` 与串行短路语义）
- `src/quant_swarm/core/events.py:115`（"未执行的票也留痕，不伪造判定"）

---

### Q1.2「为什么用事件溯源？我直接用数据库存最终状态不行吗？」

**应答：**

> 因为我的核心诉求是**可重放审计**，不是存状态。  
> 量化研究最容易出的事故是"三个月后有人问这个因子当初凭什么入库"，如果只存最终状态，这个问题永远答不了——中间被拒绝过几次、裁判哪一票拦的、当时用的哪版阈值，全丢了。
>
> 事件溯源给的是 append-only 事件流 + 哈希链（`prev_hash` 指向前一条的 `content_hash`），所以：
>
> 1. **能验证没被篡改**——`ChainVerifier` 逐条校验前序哈希，断链就抛错；
> 2. **能重放**——`FactorMemory` / `SessionManager` / `SkillStateTracker` 全部从事件流 `rebuild()`，投影是纯函数推导出来的，不是另一份真相；
> 3. **能回答"当时到底送了什么给 LLM"**——上下文组装时任何内容删减都写 `context_compacted` 事件，带压缩前后 hash。

**追问：「事件量大了重放会不会很慢？」**

> 会，所以我做了检查点（`event_log/checkpoint.py`）。但**检查点的定位极其克制**：它只是"可丢弃的加速结构"，绝不当真相源。  
> 恢复时先对账三件事——版本、位点 `last_seq`、链尾哈希 `last_hash`，**任一不符就确定性拒绝并留痕**，然后退化成全量 rebuild，而不是带着可能错误的状态继续跑。  
> 我在文档里写的原话是"任何检查点损坏都退化为全量 rebuild，而不是带着错误状态继续运行"。这是我刻意选的：**性能可以退，正确性不能退**。

**代码证据**

- `src/quant_swarm/core/event_log/event.py:22-32`（`prev_hash` / `content_hash` 哈希链）
- `src/quant_swarm/core/event_log/chain_verifier.py:33-37`（哈希不匹配抛错）
- `src/quant_swarm/core/event_log/checkpoint.py:1-16`（对账 + 退化 rebuild 的设计纪律）
- `src/quant_swarm/core/context/assembler.py:1-12`（删减必写 `context_compacted`）

---

### Q1.3「演化树、记忆、技能库都是投影——那投影和事件不一致怎么发现？」

**应答：**

> 三道防线。  
> 第一，**投影不许自己写状态**，只能 `apply_event`。所以理论上不会不一致，只会"没跟上"。  
> 第二，检查点带**投影校验和**（`projection_checksums`），恢复时逐投影比对，不一致抛 `PROJECTION_CHECKSUM_MISMATCH`。  
> 第三，也是最关键的——**投影从来不是判决依据**。所有仲裁以事件流为准，trace 只引用事件、不复算结论。这条我写进了代码注释："权威记录是事件流；trace 只引用事件"。

**代码证据**

- `src/quant_swarm/core/event_log/checkpoint.py:222-230`（投影校验和对账）
- `src/quant_swarm/core/events.py:72`（`PROJECTION_CHECKSUM_MISMATCH`）
- `src/quant_swarm/core/invariant/referee_panel.py:12-13`（"权威记录是事件流；trace 只引用事件"）

---

### Q1.4「Saga 补偿怎么做？失败了怎么回滚？」

**这题答对能立刻拉开差距，因为大多数人会说错。**

**应答：**

> 先说一个容易被问倒的点：**事件溯源里没有真正的"回滚"**。历史不能删，只能追加。  
> 所以我的补偿语义&#x662F;**"追加一条补偿事件，把副作用标记为失效"**，原事件全部保留。这是 append-only 的必然要求——如果真去删事件，哈希链就断了，审计也就没了。
>
> 具体：
>
> - 每个关键步骤注册补偿 callable，失败时按逆序执行；
> - 补偿时清掉本轮临时投影（`coded` / `backtested` / `shadowed` / `promoted`），避免脏状态泄漏到下一轮；
> - 降级策略默认 `HALT_BATCH`（严格），另一个选项是 `SKIP_AND_MARK`。

**追问（很可能会问）：「补偿会不会把统计口径搞乱？比如把试验次数 N 也回滚了？」**

> 这个坑我专门堵了。**补偿绝不允许冲销 N**。  
> 因为 N 是 FDR 的分母——如果补偿能把 N 减回去，那 Agent 只要"失败一次就补偿"，就能反复重试直到显著，多重检验校正形同虚设。  
> 所以补偿后我比对补偿前后的 N，一旦发现 N 变小就立刻写 `SAGA_COMPENSATION_N_VIOLATION` 并**抛 RuntimeError**，报错文案是"补偿冲销了 N，FDR 分母不可倒退"。这是硬失败，不是告警。

**这题的价值**：它证明你想过"治理机制本身会不会被滥用"，而不只是实现了机制。

**代码证据**

- `src/quant_swarm/orchestration/orchestrator.py:322-365`（`_compensate`、N 不可倒退守卫）
- `src/quant_swarm/orchestration/orchestrator.py:36-40`（`DegradationPolicy`）
- `src/quant_swarm/core/stats/trial_counter.py`（N 的权威计数）

---

### Q1.5「多 Agent 协作，怎么防止它们互相带偏、集体幻觉？」

**应答：**

> 我从**结构上**防，不靠 prompt 里写"请保持独立"。
>
> 1. **角色四分法**（`role_taxonomy.py`）。判据是我写在模块头的一句：**"如果一个 Agent 的行为能被一份 if-else 完整描述，它就不该是 Agent。"** 所以角色被硬分成四类：`LLM_AGENT`（开放式生成）、`DETERMINISTIC`（规则可判，**禁止用 LLM**）、`INVARIANT_REFEREE`（裁判）、`DEPRECATED`（骨架）。
> 2. **辩论正反方强制异构 provider**。`debate_bull` 走 reasoning 画像，`debate_bear` 走 diverse 画像——**这是唯一"为了收益而主动切 provider"的正当理由（去相关）**，但异构度有上限并进表哈希，防止"多接几家显得专业"。
> 3. **裁判不参与辩论**。裁判是确定性代码，不是第三个 LLM。

**追问：「那语义层面的矛盾谁来发现？纯靠确定性代码抓不住语义作弊吧？」**

> 这个问题很好，我确实踩过坑，而且改了架构。  
> 我原来把 LLM 校验器（`semantic_probe`）归在裁判类里，后来发现**这是错的**——让一个 LLM 去裁决另一个 LLM，本质是"选手兼裁判"，还引入了不可重算的随机性。  
> 所以我把它**降级重定位**了：`semantic_probe` 从 `INVARIANT_REFEREE` 改为 `LLM_AGENT`，定位&#x662F;**"提怀疑的选手，不是裁决的裁判"**。它提的疑点进事件流，由确定性裁判和统计门去判。代码注释里写的是"与 `INVARIANT_REFEREE` 里的 validator 彻底解耦"。  
> **这个改动是我这个项目里最能说明"我在做治理而不是堆功能"的例子。**

**代码证据**

- `src/quant_swarm/core/role_taxonomy.py:1-18`（四分法与判据）
- `src/quant_swarm/core/role_taxonomy.py:37-42`（`semantic_probe` 重定位注释）
- `src/quant_swarm/core/llm/routing.py:36-46`（`ROLE_PROFILE`，debate_bear 异构）
- `src/quant_swarm/tests/main_tier/test_semantic_probe_reposition.py`（有专门回归测试）

---

### Q1.6「为什么不让 LLM 当裁判？现在模型很强了。」

**应答：**

> 三个理由，按重要性排：
>
> 1. **判分标准不容二主**。裁判的标准必须唯一、可枚举、可复算。LLM 即使 99% 一致，那 1% 也会让历史评分不可比——而我需要跨期比较因子质量。
> 2. **不可重算**。同一个输入两次调用可能给不同判决，那"重放审计"就变成"重放抽查"。
> 3. **代码里直接封死**：给裁判角色配 provider 会被**直接拒绝**。`routing.py` 的注释原话是"裁判 / 确定性 / 骨架角色没有 provider 概念，任何试图给它们配 provider 的调用直接拒绝——判分标准不容二主，可枚举判据本就不该走 LLM"。

**代码证据**

- `src/quant_swarm/core/llm/routing.py:1-15`（设计纪律 1、4）
- `src/quant_swarm/core/llm/routing.py:242`（裁判角色配 provider 直接抛错）

---

## 2. 模块二：LLM 调用层工程化

### Q2.1「"冻结路由表"是什么意思？为什么不按成本动态调度？」

**应答：**

> 冻结的意思是：**部署期确定，运行时不改**。角色到 provider 的映射是一张静态表，表本身有哈希（`routing_table_hash`），任务快照会记录"这一跳由谁判的"，重放时逐位一致。
>
> 为什么不动态调度？因为我要的是**跨期可比**。如果今天成本高就把 narrator 切到便宜模型，那这一轮的评分和上一轮不是同一个"脑子"打出来的，历史序列直接作废。  
> 我的原话是："跨期评分序列必须在同一 provider+版本上才可比。"
>
> 但也留了口子：v6.12 支持"画像 = provider + model"二元定制，可以经 `.env` 为每个画像分别定义 provider 和 model。**关键是两者都进 `routing_table_hash`，任一变化即切新评分段**——变了不可怕，变了不留痕才可怕。

**追问：「未知角色怎么办？」**

> 按 reasoning 画像处理，**保守，不静默降级到便宜档**。宁可多花钱，不可让评分标准偷偷降级。

**代码证据**

- `src/quant_swarm/core/llm/routing.py:1-15`（4 条设计纪律）
- `src/quant_swarm/core/llm/routing.py:15-20`（v6.12 二元定制进哈希）

---

### Q2.2「禁止静默 fallback——那 provider 挂了怎么办？总不能直接失败吧？」

**这题是压力题，考的是你分不分得清"降级"和"静默降级"。**

**应答：**

> 要区分两件事：**降级可以有，静默降级不行**。
>
> 挂了之后按层处理：
>
> 1. **重试**：只重试 429 / 5xx / 超时 / 连接错误。**4xx 永不重试**——参数错、鉴权错，重试一万次也是错，只会把配额烧在必然失败的请求上。
> 2. **熔断**：连续 5 次失败、60 秒窗口，进入 open 直接短路，不继续打。
> 3. **舱壁**：每个角色一个 `Bulkhead`（默认并发 4），防止一个角色的慢请求拖死全局。
> 4. **最终降级**：走 `DegradationPolicy`，默认 `HALT_BATCH` 整批停。
>
> 关键在于**每一步都留痕**。真正被禁止的是"悄悄换了个 provider 但事件流里看不出来"。代码里有断言：实际使用的 provider 必须等于路由表指定的 provider，否则抛错，报错文案直接写"禁止静默 fallback / 临场调度"。

**这题的杀伤力**：大多数候选人会说"我做了 fallback 保证可用性"，你能说出"我禁止了 fallback，因为可用性不能以牺牲可审计性为代价"，层次立刻不同。

**代码证据**

- `src/quant_swarm/core/llm/retry_policy.py`（4xx 不重试）
- `src/quant_swarm/core/llm/circuit_breaker.py`
- `src/quant_swarm/orchestration/orchestrator.py:155-200`（`CircuitBreaker` 5 次/60s、`Bulkhead` 4）
- `src/quant_swarm/core/llm/routing.py:277`（provider 不一致抛错）

---

### Q2.3「防御性解析——具体容错什么？不容错什么？」

**这题有个很精彩的答案，因为它反直觉。**

**应答：**

> 我只容错**两类**：尾随逗号、Markdown 代码块包裹（` ```json `）。
>
> **我刻意不容错单引号、不容错未转义换行、不容错字段名大小写**。理由：尾逗号和 Markdown 包裹是"模型表达习惯问题"，语义没歧义，容错它是工程务实；但单引号、未转义换行是"模型没理解 JSON 语法"，这时候**该让它重写，而不是替它猜**。
>
> 如果解析器什么都容错，那它就变成了一个宽松的猜测器——**你永远不知道入库的那条数据，是模型真答对了，还是被解析器猜对的**。对一个要审计的系统，这是致命的。

**追问：「schema 校验用谁的？OpenAI 的 structured output 不是能保证吗？」**

> 用**本地 jsonschema**，不信任厂商的 schema 强制。原因：厂商保证的是"返回符合我给的 schema"，但**我给的 schema 是不是我想要的那个**，厂商管不了。而且一旦换 provider，两家的严格程度不一样，我就有了两套口径。本地校验是唯一的权威。

**代码证据**

- `src/quant_swarm/core/llm/defensive_parser.py`
- `src/quant_swarm/core/llm/audited_client.py`

---

## 3. 模块三：Agent 输出的可信与可审计治理

### Q3.1「Agent 会不会偷偷查到未来数据？这是量化最容易犯的错。」

**这题是你项目最硬的部分，要讲出"参数级"这个细节。**

**应答：**

> 会，而且这是 LLM Agent 做量化最危险的地方——因为 Agent 会"合理地"去查一个它觉得有用的接口，而那个接口恰好返回了未来数据。
>
> 我的防护是**参数级**的，不是接口级白名单。`PITGuard` 拦三类：
>
> 1. **日期越界**：参数里的日期超过当前 `as_of` 直接拒；
> 2. **holdout 泄漏**：参数键含 `holdout` / `oos_final` 直接拒；
> 3. **显式前视标志**：参数带 `lookahead` 之类的标志直接拒。
>
> 为什么必须参数级？因为白名单挡不住"合法接口 + 非法参数"。同一个行情接口，传 `end_date=2020-01-01` 是合规的，传 `end_date=2030-01-01` 就是作弊。**只做接口白名单等于没做**。

**追问：「上下文里如果混进了 post_hoc 结论怎么办？」**

> 物理隔离，不是打标记。含 post_hoc 结论的块在 decision 模式下**被整体剔除**，不是"打个标记让 LLM 自己忽略"。  
> 我的原话："LLM 在生成阶段就不该看到它。"——你不能指望模型看见未来数据还主动不用，那是把治理责任推给被治理者。

**代码证据**

- `src/quant_swarm/core/tool/pit_guard.py`（`DATE_KEYS` / `HOLDOUT_KEYS` / `FUTURE_FLAGS`）
- `src/quant_swarm/core/context/assembler.py:13-16`（post_hoc 物理隔离）

---


### Q3.2「Newey-West 和 BH-FDR 分别解决什么？为什么要两个？」

**这题能筛掉大部分人，因为多数人只知道"要做多重检验校正"。**

**应答：**

> 它们解决的是**两个不同方向的伪显著**，不能互相替代。
>
> **BH-FDR 管的是"试太多次"**。Agent 一个批次里生成 50 个因子，随便一个 p<0.05 的概率是很高的。所以要在**批次内**做 FDR 校正，控制的是"这批里我认下来的东西里，假阳性的期望比例"。  
> 注意是**批次内，不是全局**——这是刻意的：全局 FDR 会把历史所有试验都算进分母，越做越保守直到什么都不通；批次内才对应"这一轮研究"这个真实的决策单元。
>
> **Newey-West 管的是"时间序列自相关"**。日频收益不是独立同分布，残差有自相关，普通 t 检验会**低估标准误、高估 t 值**。所以用 HAC 标准误修正。我用它做**层增益**的检验，不是因子 Sharpe 的检验。
>
> 为什么层增益不用 DSR？因为 DSR 校正的是"因子 Sharpe 的多重检验"，不是"层增益"。**层增益是成本后差值的时间序列，该用 Newey-West 而不是 DSR**——这两个东西校正面都不一样，套错就是假严谨。

**追问：「还有别的校正吗？」**

> 有，`core/stats/` 下是一整套：`deflated_sharpe`（DSR，因子 Sharpe 的多重检验）、`pbo`（回测过拟合概率）、`post_hoc`、`trial_counter`（N 的权威计数）、`denoise`。  
> 关键是**每个校正都对应一个明确的失效模式**，不是"多套几个指标显得严谨"。

**代码证据**

- `src/quant_swarm/core/stats/bh_fdr.py:1-16`（批次内 FDR 的设计说明）
- `src/quant_swarm/core/stats/newey_west.py:1-12`（为什么不用 DSR、为什么不用普通 t 检验）
- `src/quant_swarm/core/stats/`（deflated_sharpe / pbo / trial_counter / post_hoc）

---

### Q3.3「'裁判不可进化'——代码上怎么保证？不会只是写了个注释吧？」

**这是最容易被质疑"你是不是只写了文档"的地方，要直接给代码。**

**应答：**

> 不是注释，是白名单对立。
>
> `role_taxonomy.py` 是角色真相源，里面有 `EVOLVABLE_ROLES` 和 `INVARIANT_ROLES` 两个集合，**互斥**。`validator` / `risk_guard` / `position_reviewer` 归 `INVARIANT_REFEREE`，永远不进 `EVOLVABLE_ROLES`。  
> 进化侧也独立设了闸：`quarterly_reflector.py` 里有 `EVOLVABLE_SKILLS` 白名单，改目标不在白名单里直接拒。  
> 还有回归测试断言这个不相交性——`assert INVARIANT_SKILLS.isdisjoint(EVOLVABLE_SKILLS)`，以及 `assert referee not in EVOLVABLE_ROLES`。**这条不变量是被测试钉住的，不是靠自觉。**

**追问（这题很关键）：「那裁判标准就永远不能改？业务变了怎么办？」**

> 这个问题我想过，而且专门写了模块来处理——`core/judge_lineage.py`。  
> 我的判断是：**"不可进化"不等于"永远不变"**。真正要治理的不是"不能改"，而是"改了必须有迹可循"。  
> 所以裁判阈值变化时要：留痕、切段（历史评分按新段分开）、审批（必须有 adr_ref）。观测到阈值哈希变化但没带审批号，就写告警事件。  
> 一句话：**可变，但必须由人显式改、且可追溯；不能由系统自己学出来。**

**代码证据**

- `src/quant_swarm/core/role_taxonomy.py:84-114`（`EVOLVABLE_ROLES` / `INVARIANT_ROLES`）
- `src/quant_swarm/main_tier/l7_agent_evolution/quarterly_reflector.py:22,157`（`EVOLVABLE_SKILLS` 白名单拒写）
- `src/quant_swarm/tests/main_tier/l7_agent_evolution/test_quarterly_reflector.py:10`（不相交断言）
- `src/quant_swarm/core/judge_lineage.py:1-10`（"不可进化 ≠ 永远不变"）

---

### Q3.4「Agent 不得修改契约层——靠什么守？Agent 可以写文件啊。」

**应答：**

> 靠运行时的写守卫，不靠权限想象。
>
> `core/skill/contract_guard.py` 里定义了冻结文件名集合 `{SKILL.md, spec.yaml, golden_cases.yaml}`，并按 basename 匹配——**不依赖具体目录**，换个路径也堵得住。  
> 规则是：非契约文件直接放行；契约文件只有 `actor == "human_adr"` 且 `adr_ref` 非空才放行；其余**一律写 `contract_write_rejected` 事件并抛 `ContractWriteRejected`**。
>
> 关键细节：**拒绝本身也是留痕的**。这不是"静默失败"，是"你越权了，我记下来了"。否则 Agent 反复试探边界，你根本不知道它在试探。

**追问：「为什么不直接用 chmod 把文件设成只读？」**

> 我考虑过，但在模块注释里明确否了：跨平台不稳（Windows 语义不同），而且只读挡不住"先改权限再写"。**应用层守卫 + 审计事件比 OS 权限更适合这里**——我要的不只是"写不进去"，还要"知道谁试过"。

**代码证据**

- `src/quant_swarm/core/skill/contract_guard.py:1-12`（设计纪律，含为何不用 chmod）
- `src/quant_swarm/core/skill/contract_guard.py:23-27`（`CONTRACT_FILENAMES` / `HUMAN_ADR_ACTOR`）
- `src/quant_swarm/core/skill/contract_guard.py:55-78`（放行/拒绝/留痕逻辑）

---

### Q3.5「'删减必留痕'是什么意思？」

**应答：**

> 指**上下文压缩必须可还原**。  
> Agent 的上下文会超长，必然要裁。但裁掉什么，直接决定了模型的判断依据。如果裁完没记录，事后就无法回答"它当时看到的是哪部分"。
>
> 所以 `ContextAssembler` 的纪律是：**绝不静默截断**，任何删减都写 `context_compacted` 事件，带**压缩前后的 hash**，可以从事件流重算"当时到底送了什么"。  
> 两个配套约束：
>
> 1. **System Prompt 和契约层不可裁**——标 `immutable=True`，裁剪器只碰可变块；
> 2. **token 计数要诚实**——tiktoken 可用就用 `cl100k_base`，否则退化到 4 字符/token 并标 `estimated=True`，**不假装精确**。

**代码证据**

- `src/quant_swarm/core/context/assembler.py:1-20`（5 条设计纪律）
- `src/quant_swarm/core/context/assembler.py:22`（`SYSTEM_PROMPT_IMMUTABLE`）

---

## 4. 交叉压力题（面试官最爱问的收口题）

### Q4.1「这套东西是不是过度设计？一个量化研究项目需要 Saga 和事件溯源吗？」

**应答（要敢于承认边界，但守住判断）：**

> 分两面说。
>
> **不过度的部分**：事件溯源和裁判不可进化，是这个场景的刚需。量化研究的产物是"一个统计结论"，而统计结论最容易被自欺。如果我不能回答"这个因子当初凭什么入库""它有没有偷看未来"，那我做出来的东西是不可信的——**不是工程上不可信，是科学上不可信**。
>
> **可能过度的部分**：我承认有些机制在当前样本规模下收益有限。比如 30 只股票的池子里，`Bulkhead` 和熔断的价值其实不高——并发根本到不了 4。这些是为"将来扩池"留的，现在更多是在建正确的地基。
>
> 我的判断标准是：**凡是影响"结论可信度"的，再重也要做；凡是只影响"跑得快不快"的，能省就省。**

### Q4.2「如果只能保留三个机制，你留哪三个？」

**应答：**

> 1. **事件溯源 + 哈希链**——没有它，其他所有治理都不可审计，等于没有；
> 2. **参数级 PIT 守卫**——这是唯一直接防"结论根本性错误"的机制，作弊因子会污染整条研究链；
> 3. **裁判不可进化 + 契约写守卫**——保证"评分标准不被被评分者改写"。
>
> 这三个的共同点是：**它们防的都是"结论错了但你不知道"**，而不是"系统挂了"。系统挂了我会知道，结论错了可能三年后才发现。

### Q4.3「这个项目里最难的技术判断是什么？」

**应答（讲 semantic_probe 那个改动，这个故事最有说服力）：**

> 是把 LLM 校验器从"裁判"降级为"选手"。
>
> 我最初的设计很自然：既然确定性代码抓不住语义作弊，那就加一层 LLM 审核，放在裁判位置。看起来是增强。  
> 后来我意识到这犯了原则性错误——**让 LLM 裁决 LLM，是把不可复算引入到判决环节**。裁判的全部价值在于"同一输入必然同一输出"，而 LLM 给不了这个保证。加这一层不是增强治理，是**在治理链上开了个随机孔**。
>
> 所以我把它重定位成 `semantic_probe`：归类改为 `LLM_AGENT`，职责从"裁决"改成"提怀疑"。它提的疑点进事件流，由确定性裁判和统计门去判。  
> 这个改动没有增加任何功能，反而"削弱"了系统——但**治理系统里，减少一个不可靠的裁判比增加十个检查项更有价值**。

### Q4.4「重做一遍会改什么？」

**应答（要具体，显得真的复盘过）：**

> 两件事。
>
> 1. **契约层应该更早引入**。现在是 `contract.py` 里用 `EXTERNAL_CONTEXT_KEYS` 白名单 + 类型校验，补的是"阶段间用弱类型 dict 传值、拼错键名运行时静默 KeyError"的债。这个债如果一开始就用强类型契约，根本不会产生。
> 2. **补偿注册应该和步骤注册绑在一起**。现在的写法是先 `add_step`，补偿是可选的第三参数，导致早期有"11 节点无一注册补偿"的情况——机制在、但没接上，失败时补偿循环空转。**接口设计上应该让"不注册补偿"变得不可能，而不是靠人记得。**



---

## 5. 陷阱题速查（一句话版本）

| 陷阱问法                       | 错误回答           | 你的回答                                            |
| -------------------------- | -------------- | ----------------------------------------------- |
| 「Saga 失败怎么回滚？」             | "回滚到之前状态"      | **事件溯源没有回滚，只有追加补偿事件标记副作用失效**                    |
| 「provider 挂了有 fallback 吗？」 | "有，自动切换保证可用"   | **禁止静默 fallback；重试/熔断/降级都留痕**                   |
| 「JSON 解析失败怎么办？」            | "尽量容错，各种格式都试"  | **只容错尾逗号和 Markdown，其他该让模型重写**                   |
| 「裁判用 GPT-4 更准吧？」           | "是的，LLM 判断更全面" | **判分标准不容二主，裁判必须是确定性代码，且不配 provider**            |
| 「裁判标准要更新怎么办？」              | "那就让它进化"       | **可变但必须人显式改 + 留痕 + 切段 + 审批（judge_lineage）**     |
| 「多套几个统计指标更稳吧？」             | "是的，都加上"       | **每个校正对应一个明确失效模式，套错就是假严谨（层增益用 NW 不用 DSR）**      |
| 「Agent 自己改 prompt 迭代不是更快？」 | "是的，让它自进化"     | **契约层只有 human_adr 能写，自动机制一律拒绝并留痕**              |
| 「11 个阶段对吧？」                | "对，11 个"       | **"业务主链 11 个，加上 v5.9 插入的裁判子状态，Saga 实际注册 12 步"** |

---

## 6. 数字卡（被追问精确数字时用）

| 项目           | 数字                                                                        | 出处                          |
| ------------ | ------------------------------------------------------------------------- | --------------------------- |
| Saga 阶段数     | **12**（业务主链 11 + 裁判子状态 1）                                                 | `orchestrator.py:366-385`   |
| 分层           | L0 / L1 / L2 / L4 / L5 / L6 / L7（无 L3，L3 是辅助不入链）                          | 同上                          |
| 裁判票数         | **3**：validator → risk_guard → position_reviewer，串行短路                     | `referee_panel.py:19-21`    |
| 熔断阈值         | **连续 5 次失败 / 60 秒窗口**                                                     | `orchestrator.py:158`       |
| 舱壁并发         | **4**                                                                     | `orchestrator.py:190`       |
| 降级策略         | `HALT_BATCH`（默认）/ `SKIP_AND_MARK`                                         | `orchestrator.py:36-40`     |
| FDR alpha    | **0.10**，批次内，要求 m ≥ 2                                                     | `bh_fdr.py:16-28`           |
| 角色分类         | **4 类**：LLM_AGENT / DETERMINISTIC / INVARIANT_REFEREE / DEPRECATED        | `role_taxonomy.py:19-24`    |
| 冻结契约文件       | **3 个**：SKILL.md / spec.yaml / golden_cases.yaml                          | `contract_guard.py:24`      |
| 唯一可写契约 actor | `human_adr` + 非空 `adr_ref`                                                | `contract_guard.py:26`      |
| 因子生命周期       | CANDIDATE → SHADOW → ACTIVE → WATCH → DECAYING → DOWNWEIGHT → RETIRED     | `factor_lifecycle.py:29-36` |
| 技能写入状态机      | DRAFT → ACCEPTED → COMMITTED / REJECTED（终态无出边）                            | `state_machine.py:11-24`    |
| LLM 组件数      | 17 个文件（routing/breaker/limiter/budget/cache/parser/retry/health/lineage…） | `core/llm/`                 |



---

## 7. 可展示证据清单（面试前打开备用）

如果面试是远程/可共享屏幕，按这个顺序准备：

1. **`core/role_taxonomy.py`** 第 1-18 行 —— 角色四分法与那句判据，最能体现思维层次
2. **`core/llm/routing.py`** 第 1-20 行 —— 四条设计纪律，全是"为什么不做"
3. **`core/skill/contract_guard.py`** 第 55-78 行 —— 越权写 → 拒绝 + 留痕，二十行讲完
4. **`orchestration/orchestrator.py`** 第 322-365 行 —— N 不可倒退守卫，最硬的一段
5. **`core/invariant/referee_panel.py`** 第 1-25 行 —— 串行短路"不伪造判定"
6. **`core/stats/newey_west.py`** 第 1-12 行 —— "为什么不用 DSR"的推理链

---

## 8. 面试前最后三个提醒

1. **数字要准**。"11 阶段"这个口径必须先校正成"业务 11 + 裁判 1 = 12 个 Saga 步"，否则第一个追问就露怯。反过来，**主动校正**本身就是加分项——说明你不是背稿。
2. **多说"我否掉了什么"**。这一整套东西的价值，一半在"做了什么"，一半在"刻意不做什么"：不做静默 fallback、不做 LLM 裁判、不做宽松解析、不做全局 FDR、不盲目扩池。**每个"不做"背后都有具体失效模式**。
3. **主动交代边界**。样本 30 只（扩到 100 只 Sharpe 反而从 0.760 降到 0.686）、某些字段永久 NaN 不编造、Bulkhead 在当前并发下收益有限。承认这些，比声称"全都很完美"可信十倍。
