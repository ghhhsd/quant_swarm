# 白纸设计定稿 v2（Greenfield Architecture — Final Draft）

> 状态：设计定稿 v2（纯设计，不含代码，不承诺实施）。
> 相对 v1（`docs/greenfield_architecture_layers.md`）的修订：修正三处表述错误、
> 吸收「五件事 + 三点分歧 + 两条补充」的收敛结论，并把「纪律沉进结构」确立为全文主线。
> 外部评审复核（单写者假设 / 唯一写口权限 / referee 归位 / 常量口径）见 §10。
> 语境：把「量化科研多智能体自主进化系统」当作全新项目、零历史包袱重做。
> 关联：`storage_protocol.md`、`real_llm_onboarding_plan.md`、`architecture.md`、
> `factor_mining_implementation_plan.md`。

---

## 0. 一句话定调

**现有项目的护城河是纪律，不是代码；白纸重来要做的，就是把纪律沉进存储引擎、类型系统
和评测 harness，让「违反纪律」比「遵守纪律」更难。**

这一句替代 v1 的「最大收益是外包存储层」。外包存储只是手段，不是目的；真正的目的，
是把过去 35 天、83 次提交（`5b2b71a`→`ad73ab9`，2026-11-08→2026-12-12）里用「事后纪律
条款」打上的补丁，在第一天就写进数据模型、权限边界和类型系统。

**有据的规模证据**（用于说明「补丁堆积」这个事实，非用于论证技术选型）：
- 83 次提交 / 35 天，演进到 v6.24。
- 308 个源码文件（41,661 行）、157 个 `test_*.py`（176 个 `.py` / 18,609 行）、
  `events.py` 233 个事件常量、`scripts/` 47 个脚本、主设计文档最新章节 §58。
  （口径说明：上一轮把「不含测试的文件数 308」与「含测试的总行数 60,270」并列，
  属口径混用；本稿统一按「生产代码 / 测试代码」分开计。
  **233 的出处**：`ALL_EVENTS` 全量枚举长度 = 233，与 `events.py` 模块内大写字符串
  常量数一致；221 是 `^[A-Z_]* = "` 窄正则漏掉 12 个含数字的常量名，235 未在本工作树
  复现。此处按可复算的 233 钉死，不写「约」。）
  **口径更新（2026-12-13）**：上述 233 是写作时快照（`git show ad73ab9:.../events.py`
  = 233）；当前工作树 `HEAD=6aba248` 实测 `ALL_EVENTS=218`（Q68 删链 A 使 219→216，
  Effect 批次加回 2）。最新数字以 `docs/greenfield_refactor_design.md` §0 为准。
- `v6.0` provider 血统、`v6.1` 工具 purity、`v6.9` 裁判血统、`v6.13` 滚动别名漂移——
  这些全都是在「发现自我欺骗的新路径」之后才补的防线，而非第一天就有的结构。
- CURRENT_BASELINE: 1553 passed / 5 skipped（`README.md:231`、`docs/test_baseline.json`；5 skip = 1 lightgbm + 4 真机 LLM 门控；Q59 第二批迁测试再删后数字），
  几乎全在测**确定性代码**；「假 LLM 越权桩 / 未来函数桩 / 数据污染桩 / 分布回归桩」
  这套测**约束不变量**的 harness 仍属空白。

---

## 1. 核心原则：纪律的三种「沉淀」方式

白纸重来不是「重写纪律」，而是把纪律从「README 里的一句话」变成「引擎/类型/harness 里
的结构」。三种沉淀方式，对应三类纪律：

| 纪律 | 现状（事后条款） | 白纸（第一天结构） |
|---|---|---|
| 事实源唯一 + 不可篡改 | 进程内锁 + 跨进程文件锁 + 锁内回读链尾（`README.md:327`） | SQLite WAL + 外键 + INSERT-only 触发器/视图 + 密码学 content_hash |
| N 由系统派生 | 「生产者不得自报 `counted_in_n`」（`README.md:335`） | Agent 输出契约里**根本没有 N 字段可填**，trial 只在唯一写口产生 |
| 评分跨段不可比 | 版本进指纹 → 切评分段（v6.0/v6.7/v6.9/v6.12/v6.13 一串补丁） | 评估锚点是一等键，任何分数不带 `experiment_id` 即拒收 |
| 裁判不可进化 | 代码级守卫（语义层做对，v6.11） | 裁判与进化**物理隔离**：不同进程/权限/import，LLM 只产证据不产分数 |
| 静默失效不可表达 | 事后断言 + 负向对照一个个补 | 三态失败语义进类型系统：「缺失 ≠ 零、降级 ≠ 成功、桩 ≠ 真机」 |

---

## 2. 第一天写进结构的五件事

### 2.1 事实源交给 SQLite WAL，哈希链仍是密码学链（修正 v1 §C1）

**v1 的错误表述**：「`prev_id` 外键自引用 = 哈希链」。**这是错的，必须修正。**

外键保证的是**引用完整性**（`prev_id` 指向的 id 存在、未被删），不保证**内容完整性**
（payload 里某个数字是否被篡改）。两者是不同安全性质：

- 外键 → 挡住「删行、断链」，对应 append-only 纪律；
- 哈希链 → 挡住「改内容」，对应防篡改纪律。

白纸方案（并存的三个独立机制，各司其职）：

1. `id INTEGER PRIMARY KEY AUTOINCREMENT` — 引擎派生的 seq，单调，消解「seq 落不落盘」
   之争；
2. `prev_id INTEGER REFERENCES events(id)` — 外键自引用，保证顺序与引用完整；
3. `content_hash = H(event_type, payload, timestamp, prev_hash)` — 密码学链，保证内容
   不可篡改。

**三条必须写死的约束（v1 未写）**：
- `prev_id` **不参与** `content_hash` 计算。理由不是「循环依赖」——`id` 由 AUTOINCREMENT
  引擎派生、并不依赖 `prev_id`；真正的依据是**位置 / 事实分离**：
  `storage_protocol.md:118-122` 已裁定 seq 是派生量、不进哈希（`test_segment_log.py:91-113`
  亦验证 seq 不参与 content_hash），把引擎层的位置引用掺进密码学哈希会让「位置」与
  「事实」耦合；
- `prev_hash` 与 `prev_id` 是**两个字段**，不可合并：`prev_id` 是引擎顺序的引用，
  `prev_hash` 是密码学链尾，一个保证「引用完整」，一个保证「内容没被改」；
- 外键**不保证单调**：`prev_id` 合法地指向任何已存在行。「顺序正确」不靠
  `prev_id = (SELECT MAX(id) FROM events)` 这类触发器补，而由**写事务内回读权威链尾**保证（见下）。

**多写者 + 写事务内回读权威链尾（已实现，2026-12-12 白纸化收口）**：链式结构并不要求
单写者——只要「回读链尾」与「插入事件」落在同一写事务内，多连接 / 多进程由 SQLite 写事务
串行化天然同步。现行实现 `src/quant_swarm/core/event_log/sqlite_event_log.py:5-18`：`BEGIN
IMMEDIATE` 写事务内回读权威链尾定 `prev_hash`；`id AUTOINCREMENT` 派生单调 seq（不落盘、
不进哈希）；同一实例被多线程共用一条连接时另由进程内写锁串行化。这等价 v5.9「文件锁 +
锁内回读」，但跨进程无需手工锁。
- 历史依据（留痕，非现行状态）：`README.md:327` 的 v5.9 写序列化点与
  `docs/event_log_convergence_plan.md:130` 的缺口裁定曾指出「切段模式 `prev_hash` 取内存链尾，
  隐含单进程单实例单写者假设；多进程共写即写出 `prev_hash` 相同的两条事件 → 哈希链分叉」。
  该缺口在白纸化后由 SQLite `BEGIN IMMEDIATE` + 事务内回读解决，**不再需要单写者前提**。
- 精确化一处外部评审的并发断言：SQLite WAL 的写事务串行化会把「两个进程同时读到同一
  `MAX(id)` 再各自插入」串行化、或以 `SQLITE_BUSY_SNAPSHOT` 拒绝，不会静默造出两条同
  `prev_id` 的行；但 `MAX(id)` 触发器方案**仍应删除**——它把「链尾是谁」藏进引擎，一旦事实源
  换成分散写口的存储、或把 INSERT 分散到多个服务，分叉必然复现，正是上述 `v5.9 G2` 缺口。
- 时间戳纪律：`prev_hash` / `content_hash` 是唯一验链依据，废弃 timestamp 单调校验——多写者下
  提交序 ≠ 时间序，timestamp 倒序是常态而非篡改（`sqlite_event_log.py:7-9`）。

**INSERT-only 的实现（修正 v1 的偷懒表述）**：SQLite 无 `GRANT`，不能只写一句「INSERT-only
权限」。落地要三层：
- **视图 + `INSTEAD OF` 触发器**：生产代码只暴露 `events_view`；必须同时提供
  `INSTEAD OF INSERT`（转发到基表，否则视图根本不可写）与 `INSTEAD OF UPDATE/DELETE`
  （`SELECT RAISE(ABORT, 'append-only')`）——只写后两者会让生产代码插不进事件；
- **基表触发器**：`BEFORE UPDATE/DELETE` 上 `SELECT RAISE(ABORT, 'append-only')`，
  挡住绕过视图直连基表的路径；
- **受限 DAO**：应用层只暴露 `insert()`，物理上不提供 update/delete 方法。

（单调性由单写者假设与唯一写口保证，不另设触发器。）

这一层消解自研文件流的**引擎层**痛点：「两套事件流并存、从未交汇」
（`storage_protocol.md:84,97`）、seq 落盘、链头丢弃、P2-1 倒排索引
（换成 `WHERE event_type = ?`）。**多进程哈希分叉不在被消解之列**：它由单写者假设
约束，SQLite 只是把锁换成事务（见上）。

### 2.2 N 由系统派生：靠 schema，不靠纪律

现状「生产者不得自报 `counted_in_n`」是一句纪律，白纸把它做成**契约层不可表达**：

- Agent 的输出 schema（pydantic 强类型契约）里**没有 N 字段**，LLM 无法填、也无法伪造；
- trial 只在**唯一写口**（`TrialRecorder`）产生，N 由系统在写口派生，任何其他路径写不进去；
- **「唯一写口」必须落到权限层，否则只是约定**：pydantic 只挡住「LLM 输出里带 N」，
  挡不住「某个进化 Agent 自己 new 一个 trial 对象、绕过 `TrialRecorder` 直接写库」。
  落地复用 2.1 的受限 DAO 与 `INSTEAD OF INSERT` 视图：`trials` 表的写权限只经
  `TrialRecorder` 的 DAO 暴露，进化 Agent 侧只拿只读连接/视图，物理上拿不到 `insert()`
  入口。这与 2.4「裁判与进化物理隔离」用的是同一件武器（权限 / 进程隔离）。

「违反纪律」从「会被审计发现」变成「类型上写不出、权限上写不进」。

### 2.3 评估锚点是一等键

把 `v6.0/v6.7/v6.9/v6.12/v6.13` 一连串「版本进指纹 → 切评分段」的补丁，收敛为一个
**实验锚点主键**：

```
experiment_id = H(数据版本, 代码版本, provider + 实际 model, prompt/契约, 阈值版本, seed)
```

- 任何分数不带该键即**拒收**；
- 跨 `experiment_id` 的分数**不可比**（类型层 + 校验层双重强制）。

这是「自主进化」最隐蔽的自我欺骗来源：**分数变好可能只是锚点漂了，不是真的变好。**

### 2.4 裁判与进化物理隔离

v6.11 已在语义层做对（裁判不可进化、LLM 只产证据不产分数），白纸把它做进**部署边界**：

- 裁判进程与进化进程**不同进程、不同权限、不共享 import**；
- 裁判的输入是「证据」（回测结果、统计量），输出是「判定」，**它自己不产分数**；
- 进化 Agent 只能读到裁判的判定，读不到裁判的实现、也碰不到裁判的进程。

「不可进化」从「代码里的一道 if 检查」变成「进程边界外的物理隔离」。

### 2.5 三态失败语义进类型系统

现有最贵的坑全是「静默失效」，四个铁证：
- `is_st` 用今日快照 → 全历史恒 False（`049ad49`）；
- FTShare valuation 静默返回空壳（`20443de`）；
- `volume/100×均价` 错误近似（README v6.4）；
- DockerExecutor 丢结果只打印 EXEC_OK（`f9d0734`）。

根因（更精确的归因）：不是 Python 的 truthiness——本项目数据面是 polars / numpy，缺失是
`null` / `NaN`；真正的失效链是**「空结果或 NaN 被当作合法返回值继续参与计算，且没有覆盖度
断言」**：`README.md:88` 的 `0*NaN=NaN` 经 `.sum()` 污染整条组合收益（后改 `np.nansum`）、
`is_st` 今日快照被当作全历史真值、FTShare 空壳被当作成功返回。共同点是返回值类型里
没有「缺失 / 不可用」这一态，调用方无从区分「合法零」与「没取到」。

白纸让三态在类型层**不可错误表达**：

| 态 | 类型表达 | 语义 |
|---|---|---|
| 值 | `Some(T)` / 具体类型 | 有值 |
| 缺失 + 原因 | `Missing(reason)` | 为什么缺（数据源没字段 vs 源返回空壳，是两种缺失） |
| 不可用 | `Unavailable(reason)` | 降级/未接入/桩而非真机 |

配套：「降级 ≠ 成功」——降级必须是显式类型，而非「返回空结果但状态码 OK」。

---

## 3. 三点分歧的裁定（相对 v1 的修正）

| # | v1 表述 | 裁定 | 依据 |
|---|---|---|---|
| 1 | §D1「图框架 checkpoint 天然实现 Saga/三态/可重放」 | **图框架只做控制流；checkpoint 必须落到 C 层事实源，图状态只是投影**。否则造出第二真相源，与「事实源唯一」冲突 | `README.md:331`；`storage_protocol.md:39-42`（tracer 只引用不持有，同理） |
| 2 | §C1「外键自引用 = 哈希链」「INSERT-only 权限」 | **外键 ≠ 哈希链**（见 2.1）；**SQLite 无 GRANT，INSERT-only 需 INSTEAD OF 视图/触发器** | `README.md:321`；`core/event_log/chain_verifier.py` |
| 3 | §A1「ETL 输出即契约」 | **契约必须把口径字段升为一等列，且进主键**（见下） | `README.md:91-95,150`；`scripts/` 47 脚本 |

### 分歧 3 的深化：口径字段不只是「一等列」，要「进主键」

v1 说「ETL 输出即契约」，但「输出即契约」不够——契约必须把**口径字段**
（`adjust_mode` / `pit_date` / `source_id` / `coverage`）升为**一等列，并且进数据面板的
主键**。否则会重演 v5.13→v6.4 的返工：六源→单表、qfq→hfq、市值构造、amount 近似、
`is_st` 时点。

根因：数据被识别成「某资产某日期的值」，但真正决定一个值「是什么」的，是「什么口径、
什么时点、什么源」。若主键只是 `(asset, date)`，则 `adjust_mode` 一变，同一天就有两个
「收盘价」，系统分不清。

白纸方案：
- 物理上每个「口径组合」独立存，逻辑上通过「当前激活口径」的**视图**对外暴露；
- 「切到 hfq」=「切换视图指向」，而非「重写主表 + `--promote --rebuild` 才覆盖」
  （v6.3 `unify_fused_hfq.py` 的返工就不会发生）。
- **与 2.3 锚点的联动（不可省）**：视图指向属于「数据版本」的一部分，切换视图必须派生
  新 `experiment_id` 并切评分段，且视图切换本身是显式事件、不是隐式环境状态。否则
  「切 hfq 后分数变好」会被误读为进化信号，正是 `README.md:340` 要挡的「换脑子导致
  分数跳变按 config 段切分」。

---

## 4. 两条补充（v1 未覆盖）

### 4.1 事实源内部：事件 / 决策 / 评分应分三张表

v1 把「发生了什么」都塞进一张 `events` 表（或 JSONL 流），但「事件」「决策」「评分」是
三种性质不同的东西，混在一起是「可解释性」和「评估锚点」做不起来的结构性原因。

白纸至少分三张表：

| 表 | 职责 | 关键列 |
|---|---|---|
| `events` | 事实流（唯一真相源，append-only） | `id`/`prev_id`/`prev_hash`/`content_hash`/`event_type`/`payload`/`timestamp` |
| `decisions` | 决策 trace（派生投影，含裁判判定行） | `decision_id`/`event_ref`(FK)/`agent`/`input_snapshot`/`output_action`/`constraints_hit`/`score_id`(FK)/`referee`/`verdict` |
| `scores` | 评分（派生投影，锚点落点） | `score_id`/`event_ref`(FK)/`experiment_id`(FK)/`producer`/`N`/`value` |

**边界澄清（与 4.2 一致，不可造成第二真相源）**：三表中只有 `events` 是 append-only 事实源；
`decisions` / `scores` 是**可重建的派生投影**，各自带 `event_ref`（FK → `events.id`），
任何一条判定/分数都能追溯到产生它的那条事件，删掉这两张表可从 `events` 全量重放重建。
若把它们当独立事实源写，就违背了 §4.2 自己刚确立的「图状态是投影」原则，也违背
`README.md:331` 事实源唯一纪律。

**`referee` 不该出现在 `scores` 表（纪律在结构层被架空的典型）**：2.4 已定「裁判不产
分数、只产判定」。若 `scores` 带 `referee` 列，等于在数据模型层暗示「分数由裁判产出」，
与 2.4 直接冲突。精确化后：
- `scores.producer` = **产分数者**（进化 / 评估 Agent），分数是对候选的度量；
- 裁判的**判定**是 `decisions` 的一类行，带 `score_id`(FK) 引用被判定的分数，以及
  `referee`/`verdict`；裁判引用分数、判定分数，但不产分数；
- 判定的权威记录仍在 `events`，`decisions` 只是投影视角。

这样「一个分数在什么锚点下、由谁产出、被哪个裁判判定、N 是多少」变成跨表外键 join，
而非在扁平 event 的 payload 里塞字段去猜。这是 2.3（锚点一等键）、2.4（裁判隔离）与
v1 F4（观测 trace）在**数据模型层**的落地。

### 4.2 依赖方向：图框架不是真相源

v1 的依赖方向图把「F 可信」画成横切「D 编排」与「B 计算」，但没点破一个关键：**编排框架
（LangGraph 等）的 checkpoint/state 是投影，不是第二真相源**。白纸明确：图状态可以随时
丢弃，唯一真相是 C 层 `events` 表；图的「可重放」靠「从 events 重建图状态」，而非「信任
框架的 checkpoint」。

---

## 5. 完整图层清单（18 个编号图层，8 大类）

层数口径修正：v1 标题与 §1 写「14 项」，但按 `A1…H1` 编号实为 **18 项 / 8 大类**
（A2 + B2 + C3 + D2 + E1 + F4 + G3 + H1 = 18）。本稿按实测编号计数。
清单与 v1 一致，此处仅列清单（细节见 v1 或本稿 2/3/4 节）：

- **A 数据**：A1 数据 ETL（口径进主键）、A2 数据契约（强类型 + 静态校验）
- **B 计算**：B1 统计/回测纯函数（照搬 `core/stats/`）、B2 列式因子计算（DuckDB）
- **C 存储**：C1 SQLite 事实源（外键 + content_hash + INSERT-only + 单写者假设，见 2.1）、
  C2 DuckDB 派生层、C3 Parquet 面板
- **D 编排**：D1 受治理编排（控制流，checkpoint 落 C 层）、D2 DSL→AST→沙箱受限执行
- **E 安全**：E1 权限模型 + 沙箱 + 出口审计
- **F 可信**：F1 harness（四类假 LLM 桩）、F2 评估锚点（一等键）、F3 实验复现、F4 观测
  trace（分三表，见 4.1）
- **G 运维**：G1 调度/生命周期、G2 成本/预算、G3 桩→真机双态切换
- **H 协作**：H1 文档单一真相源 + ADR

---

## 6. 投入配比的翻转

| 图层 | 现有投入 | 白纸投入 | 说明 |
|---|---|---|---|
| C 存储（自研文件流/哈希链/索引） | ~90% | ~10% | 外包给 SQLite/DuckDB/pytest |
| F 可信/评测（LLM 行为 harness） | ~10% | ~60% | 护城河，现几乎空白，四类桩是落点 |
| B 计算（统计/回测纯函数） | 少量 | ~30% | 独立、可离线复现、可单独发包 |
| 其余（数据/编排/安全/运维） | 分散 | 不另计份额 | 三项白纸占比已合计 100%；此行指在上述层内补齐能力，非额外投入 |

> 数值是定性估计，非实测；但方向有硬证据：写作当时 1122 passed（历史快照，非最新数字；
> 最新数字见本文第 33 行基线标记与 `docs/test_baseline.json`）几乎全在测确定性代码，而测
> 约束不变量的 LLM harness 仍空白。

---

## 7. 落地顺序（每阶段都要有可失败断言）

1. **地基**：SQLite 事实源（分三表）+ 强类型契约 + 三态语义 + 实验锚点；
2. **纯函数层**：照搬 `core/stats/`（DSR/PBO/MP 去噪/NW+FDR），可独立发包；
3. **编排与 DSL→AST→沙箱**：双态（桩世界/真机世界）显式切换，参考 `real_llm_onboarding_plan.md`；
4. **四类假 LLM 桩 harness**（这是 60% 投入的落点）；
5. **真机接入、调度/成本、观测 trace**。

**全局判据**：任何一次「分数变好」，都能用 `experiment_id` 精确复现，并回答三个问题——
「N 从哪来、锚点有没有漂、裁判有没有被进化」。

### 7.1 实施进度（随落地更新）

| 阶段 | 状态 | 落点 |
|---|---|---|
| 1 地基：SQLite 事实源（四表） | ✅ 已落地 | `core/event_log/sqlite_event_log.py`（events/decisions/scores/trials 四表、`prev_id` 外键自引用 + `events_view`/INSTEAD OF 触发器 + 基表 BEFORE UPDATE/DELETE 双重 INSERT-only、链序=提交序、`_migrate_schema` 增量补列）；`bootstrap.py` 是唯一组合根工厂，生产组件直接依赖 `SqliteEventLog`（迁移期协议层/缺参哨兵已删），`GLOBAL_EVENT_LOG`/`GLOBAL_SQLITE_EVENT_LOG`/惰性代理已删除；`decisions` 补 `input_snapshot`/`score_id`/`referee`/`verdict`，`scores` 补 `n`；`trials` 表只经 `core/stats/trial_recorder.py` 的 `TrialRecorder` 受限写口（无 update/delete）、进化侧 `read_only_connection()` 拿 `query_only=ON` 只读连接 |
| 1 地基：三态语义 | ✅ 已落地 | `quant_panel/tristate.py`（`Some[T]`/`Missing`/`Unavailable`，`unwrap` 显式取值，已下沉中立包；`quant_swarm.core.tristate` 是薄 shim 转发）；`Panel.get_tri()` 三态列读取（区分字段缺失/全空壳/有值）；研究入口 `run_min_kernel` 三态覆盖度守卫（returns 空壳即显式拒绝，不静默算 0 Sharpe） |
| 1 地基：实验锚点 | ✅ 已落地 | `core/experiment_anchor.py`（`ExperimentAnchor.experiment_id`、`AnchoredScore` 无锚点拒收、跨锚点比较抛错）；`record_anchored_score` 已支持带 `n` 落 `scores.n` 列；`NightlyGrader.grade(anchor=...)` 已把生产评分经 `record_anchored_score`+`record_decision` 落派生投影表，跨锚点比较守卫在真实评分数据上生效 |
| 1 地基：口径字段进主键 | ✅ 已落地 | `quant_panel/contract.py` 增 `CaliberField` + `DataContract.caliber_fields`/`primary_key()`/`content_hash`（含口径），切口径即换契约哈希（原 v2 记 `core/data/contract.py` 已随阶段 2 迁出为 `quant_panel` 独立包） |
| 1 地基：强类型契约 | 🔶 部分 | dtype 强制已有（`dtype_contract.py`）；口径进主键已落地（`CaliberField` + `primary_key`/`content_hash` 含口径）；「激活口径视图」已落地（`quant_panel/caliber_view.py` 的 `CaliberView`/`activate_caliber`，切口径派生新 data_version 进 experiment_id，`CALIBER_VIEW_ACTIVATED` 显式事件）；仍缺「ETL 产出端到端接入口径物理列」（明确不做，语义已由进主键+进版本身份挡死） |
| 2 纯函数层 | ✅ 已落地 | 纯函数内核抽至顶层 `quant_stats/`（DSR/BH-FDR/PBO/MP 去噪/NW/p 值），零 `quant_swarm` 依赖、自带 `pyproject.toml` 可单独 `pip wheel`；`core/stats/` 留薄 shim 转发，7 项独立性/同一性测试防漂移 |
| 3 编排 + DSL→AST→沙箱 | ✅ 双态门控已落地（含执行层延伸） | `core/dsl/`（AST/semantic/contract 三层）+ `core/executor/`（Docker 强隔离）+ `core/runmode.py`（STUB/REAL 显式双态，禁止裸字符串/静默混用，模式指纹进事件）；`create_llm_client(mode=...)` 接入门控；执行层延伸：`ExecutorResult` 携带 run_mode+指纹、`SandboxLayer(runtime_mode=...)` 全路径打标、`assert_execution_countable`/`execution_trial_mode` 守卫使 STUB 结果自动不计 N（对齐 v6.0 降级产物纪律）；27 项测试 |
| 4 四类假 LLM 桩 harness | ✅ 已落地（模块级 + Orchestrator 全链路级） | `core/llm/fake_llm_stubs.py`（四类桩）+ 端到端约束拦截测试：越权桩→裁判不产分数/N 系统派生；未来函数桩→PITGuard 拦截；数据污染桩→口径进主键（改口径=换契约）；分布回归桩→不产生正常进化假结论。已推进到 Orchestrator 全链路级（`tests/orchestration/test_fake_stub_harness_e2e.py` 5 项，注入四类恶意桩跑完整 L0–L7 编排） |
| 5 真机接入/调度/成本/观测 trace | ✅ 运维门面 + 真机冒烟已落地 | `core/ops/run_context.py`（一次运行的调度/成本/trace 边界，三态表达成本缺失、STUB 成本 Unavailable 不计真机账、close 写 run_context_closed 事件），整合既有 CostTracker/Tracer 不重造；10 项测试。真机 HTTP 冒烟 D1–D7 已实测通过（门控，不进默认基线），见 `real_llm_onboarding_plan.md` |

**事件日志白纸化（2026-12-12）**：阶段 3b 只把全局单例的后端换成 SQLite，仍保留
`event_log or GLOBAL_EVENT_LOG` 的迁移期 DI 缝。本次彻底删除该缝：

- `GLOBAL_EVENT_LOG` / `GLOBAL_SQLITE_EVENT_LOG` / `LazySqliteEventLog` 全部移除，
  `core/event_log/__init__.py` 不再导出任何全局事实源；
- 迁移期为兼容旧代码引入的协议层一并删除（`protocol.py` 的 `EventLogLike` /
  `REQUIRED_EVENT_LOG` 缺参哨兵 / `require_event_log()` 守卫 / `MissingEventLogError`
  均不再存在）。生产组件**直接依赖 `SqliteEventLog` 实体类**，`event_log` 是必填参数
  （前面已有带默认值参数时为 keyword-only），没注入就是 `TypeError`——没有协议可绕、
  没有哨兵可漏，**不回退、不降级、不静默造库**；
- 唯一建库入口是组合根的 `create_event_log(path="events.db")`，一次运行创建一个
  `SqliteEventLog` 并向下显式传递；`run_full` / `run_min_kernel` / `run_shadow` /
  `run_ablation` 的 `__main__` 入口各自显式创建，测试用 tmp_path 隔离；
- `EventLog`（JSONL）只保留为**旧备份格式读取器**（`backup.py` / `observability.py`
  与兼容性测试夹具），不再是生产 DI 目标；
- 顺带修正的行为缺口：`SqliteEventLog.append` 补回自动检查点钩子（JSONL 版有、
  SQLite 版漏掉），使两后端方法面与行为一致。

> 「🔶 部分/端到端约束已接」含义：四类桩已能可编程注入坏输出，且「坏输出被上层
> 约束（裁判不产分数 / N 系统派生 / PIT / 口径进主键）拦截」的端到端断言已接上
> 现有 invariant/pit_guard/contract 模块；剩余是把这些约束测试进一步推进到
> Orchestrator 全链路级（当前是模块级约束不变量断言）。

---

## 8. 明确不做（沿用 `README.md:413-417` 红线）

- 技能市场 / 技能自动发现 / 技能自动生成；
- 涌现式蜂群（动态角色、自组织招募）；
- Agent 自行修改契约层（`SKILL.md`/`spec.yaml`/`golden_cases.yaml`）与工具白名单。

---

## 9. 收口

1. 白纸最大收益不是换技术栈，而是**把 11 条「事后纪律条款」变成第一天的数据模型与权限
   边界**。
2. 唯一值得「外包重做」的是存储层；其余层核心纪律照搬，从「补丁」变「起点」。
3. 五件事（SQLite 事实源 / N 靠 schema / 锚点一等键 / 裁判物理隔离 / 三态类型）是第一天
   的结构，不是 README 的条款。
4. 三点分歧 + 两条补充，是对 v1 的修正：外键≠哈希链、INSERT-only 需触发器/视图、
   口径进主键、checkpoint 落 C 层、事件/决策/评分分表。
5. 事实源**单写者假设**与 2.2 的**权限层唯一写口**是前述五件事成立的隐含前提，
   不是可选项（见 §10 复核一、二）。

---

## 10. 外部评审复核记录（2026-12-12）

按「纪律沉进结构」这条主线复核四处意见，三条全采纳、一条采纳结论并精确化论证：

| # | 意见 | 处置 |
|---|---|---|
| 一 | 2.1「`prev_id = MAX(id)` 单调性触发器」在并发下错误，等于把 v5.9 G2「多进程哈希分叉」搬进 SQLite | **采纳结论、精确化论证**：删该触发器与 INSERT-only 第四层，新增「单写者假设」段并改写「单点消解全部痛点」表述；同时注明 SQLite WAL 写事务串行化/`SQLITE_BUSY_SNAPSHOT` 不会静默造同 `prev_id` 两行，删除理由是「把单写者前提藏进引擎」，而非断言 SQLite 必然分叉 |
| 二 | 2.2「唯一写口」只是架构描述，缺数据库层权限 | **采纳**：补 `trials` 表写权限只经 `TrialRecorder` 受限 DAO 暴露，进化 Agent 只拿只读连接 |
| 三 | 4.1 `scores.referee` 与 2.4「裁判不产分数」冲突 | **采纳**：`scores` 改 `producer`；裁判判定作为 `decisions` 的一类行带 `score_id`/`referee`/`verdict` |
| 四 | 事件常量 221/233/235 三处口径对不上 | **采纳口径要求、不改数字**：钉死当时的 233 并给出 `ALL_EVENTS` 可复算出处，说明 221 是窄正则、235 未复现；2026-12-13 当前工作树已变为 218（Q68 删链 A + Effect 加回），见本文 §0 口径更新 |

依据：`README.md:327`（v5.9 写序列化点）、`docs/event_log_convergence_plan.md:130`
（切段模式链尾缺口的单写者裁定）、`README.md:331`（事实源唯一）、本工作树实测
写作时 `ALL_EVENTS == 233`（当前工作树为 218，见 §0 口径更新）。
