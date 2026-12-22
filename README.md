# 量化科研多 Agent 自主进化系统（设计版本 CURRENT_VERSION: v6.26）

全自动、具备自我进化与免疫机制的量化因子挖掘与策略迭代系统。
通过 LLM 模拟对冲基金科研团队，实现完整的"假设 → 校验 → 编码 → 回测 → 演化 → 门控 → 验收 → 沉淀 → Agent 自进化"闭环。

> 本文件描述**当前设计与实现状态**。设计正文见
> `docs/factor_mining_implementation_plan.md`（最新章节 CURRENT_VERSION: §70 / CURRENT_VERSION: v6.26）。
> 数据接入实施细节见 `docs/data_fill_strategy.md`（v6.24）。
> 数据接入与因子研究彻底解耦见 `docs/data_research_decoupling_design.md`（阶段 1 已落地：中立包 `quant_panel` + 生产侧产物物化 + 研究侧只吃钉版本 Panel + 15 条可失败断言；阶段 2 已落地见该稿 §10：生产侧迁出为独立包 `quant_ingest`、`quant_swarm.core.data` 彻底删除、数据侧事件名与事件日志依赖一并切断、断言 B1–B8 全绿；阶段 3 已落地见该稿 §11：探索态双态门控 + N 计数守卫 + 产物 catalog 与保留/回收，断言 C1–C12 全绿；阶段 4 已落地见该稿 §12：多进程写入数据链的文件锁串行化底座，断言 D1–D5 全绿；A′ 切主链路已落地见 `docs/quant_ingest_convergence_review.md` §9：fused 单表直读 Panel、产物层物理删除、窗口内指纹重放校验，14 条断言全绿）。
> 设计有任何变更时，必须同步更新本文件（见下方「维护约定」）。
> 包版本号见 `pyproject.toml`，与本文件的设计版本号是两个不同口径。

## 目录

- [核心特性](#核心特性)
- [架构目标与当前状态](#架构目标与当前状态)
- [v5.4–v6.1 关键演进](#v54v61-关键演进)
- [概念出处](#概念出处)
- [版本演进](#版本演进)
- [快速开始](#快速开始)
- [运行测试](#运行测试)
- [目录结构](#目录结构)
- [存储层三层职责](#存储层三层职责)
- [核心纪律](#核心纪律)
- [使用方式](#使用方式)
- [文档](#文档)
- [实现状态](#实现状态)
- [未实现项与明确不做的事](#未实现项与明确不做的事)
- [维护约定](#维护约定)
- [许可](#许可)

## 核心特性

### 防守底盘（冻结）

- **不变核心隔离**：风控红线、仓位分配、AST 白名单绝对只读，篡改可检测。
- **阈值事前 commit**：冻结阈值运行前锁定，二次 commit 被拒，运行期禁止漂移。
- **失败分流**：五类 Failure Trace（SYNTAX / LOGIC / DATA / BACKTEST / GATE_REJECTED）+ 差异化自愈策略。
- **Pareto 排序**：三目标（Sharpe / 复杂度 / 边际增益）非支配排序。
- **组合 PnL 前置**：组合层是主干，作为消融的最终指标。

### 进攻端（改造）

- **删除阈值自适应**：挖不出因子时调整搜索侧，不碰验收侧。
- **实盘经济性**：三档成本（base / stress_50 / stress_100）+ 容量档位 + 衰减监控。
- **假设新颖性**：三档判定（NOVEL / VARIANT / DUPLICATE）+ 异质信号注入。
- **快慢双环**：快环产出候选池，慢环做前向验证 + 盲样抽检。
- **事件溯源**：演化树是唯一事实源，技能库是投影视图。
- **可测口径**：不宣称"100% 安全"，报"逃逸面测试通过率"。

### 统计底座（v5.1 钉死，v5.2 落地）

- **N 口径按"被统计结果筛过即计数"**：五级层级 PROPOSED / PROXY_SCREENED / L2_ENCODED / BACKTESTED / ADMITTED。代理打分筛掉的也计入 N。
- **确定性 ResearchPolicy**：方向选择是可计算打分函数（pool-state + regime + 容量读数 → 带配额的排序队列）。
- **分阶段升档级联**：代理打分随样本量分阶段升档（冷启动 / WARM / MATURE）。

### 多因子筛选

- **边际增益 NW+FDR**：Newey-West + BH-FDR 统计检验（v5.x 起真正对批次 p 值序列做 BH 校正，边际增益 p 值用 NW 检验）。
- **过拟合防线（v6.21）**：PBO（Probability of Backtest Overfitting，CSCV 组合对称交叉验证）+ 矩阵去噪（Marchenko-Pastur RMT）补齐 López de Prado 框架最后两道统计防线——DSR 回答"Sharpe 是否真实"，PBO 回答"样本内冠军在样本外会掉队多少"，去噪回答"协方差/相关矩阵是否被噪声污染"。`core/stats/pbo.py`（`compute_pbo`）+ `core/stats/denoise.py`（`denoise_covariance` / `denoise_correlation` / `mp_threshold` / `orthogonalize`）。
- **子集级有效秩**：pairwise 相关性 + 协方差矩阵有效秩（v5.x 起接入主干入库门 `DiversityGate`，不再停留于 l3_evolution 孤岛）。
- **共拥挤拒绝**：因子级共拥挤升为入库侧拒绝理由（v5.x 起在 `VaGGate` 统计门后生效）。
- **族体系开放化**：族类别与配额可配置扩展。

### 候选层（shadow mode）

| 层 | 作用 | 预期效应量 |
|---|---|---|
| **C1.5 新颖性门** | 去重检索 + 机制模板开放集 + 异质假设注入 | 小（mde=0.05） |
| **C3+ 持仓拥挤度** | 内部持仓重叠 + 外部拥挤代理 + 因子级共拥挤 | 中（mde=0.08） |
| **C5.5 实盘经济性** | 三档成本后 Sharpe + 容量档位 + 衰减监控 | 大（mde=0.15） |
| **C6 慢环** | 前向验证 + 双向盲样 + 审批协议 | 中（mde=0.10） |
| **C7 ML 合成** | LightGBM 非线性合成（可选依赖，未安装时测试跳过） | 待验证 |
| **L7 Agent 自进化** | 夜间评分 + 季度反思 + 确定性门控 + 双层 Skill 治理 | 已接线，真实 LLM 待验证 |

### v5.5–v6.1 新增能力

- **可重算上下文（v5.5）**：`ContextAssembler` 按 role + mode 组装；System/契约层不可裁剪；任何删减写 `context_compacted` 事件并带前后 hash；真实 tiktoken 计数；post_hoc 信息在决策模式下物理隔离。
- **事件投影与位点校验（v5.5）**：FactorMemory / SessionManager / SkillStateTracker 均从事件流重建；位点落后或领先时抽样全量重放，不一致写 `projection_checksum_mismatch`。
- **受治理多智能体（v5.6）**：写事件 + 读投影 + 结构化契约；禁止未留痕的隐式传话；裁判角色不可进化（代码级守卫）；Saga 补偿、FSM、幂等、超时降级；强类型入口契约（错别字确定性抛错）。
- **Skill 双层契约（v5.7）**：冻结的 `SKILL.md` / `spec.yaml` / `golden_cases.yaml` 与可进化的 `LEARNINGS.md` 物理分离；契约哈希不随经验变化；经验受容量老化、scope 作用域、冲突清算、基线回滚、N 从计数器派生五重治理；评估锚点是开启进化的准入门槛。
- **架构目标闭环（v5.8）**：Session 跨轮延续 + 记忆读回进 prompt；EventLog 检查点 + 增量投影；"蜂群协同"正名为"受治理多智能体协作"。
- **协作可审计性（v5.9）**：Saga 节点三态 + 边通行记录（`skip_reason`）；事件流写序列化点与跨进程链尾修复；补偿不冲销 N 硬断言；裁判三票串行短路接线；agent-hop span 只挂 `event_ref`。
- **历史序列接入（v5.10）**：baostock 日线扩展（精确成交额/换手率/PE/PB/PS）+ 财报序列（真实 `pubDate` 做 PIT）+ 东财主力净流入；全部线下落盘 L1，与腾讯价量按 `(date, asset)` left join，低频财报不 ffill。
- **字符串日期导入兼容（v5.11）**：`_coerce_contract_dtypes` 支持 API 源返回的 string 日期（ISO `2026-11-27` 与紧凑 `20261127` 双格式，非法值置 null 不抛异常），修复 polars 2.x 移除 `String→Date` cast 后 FTShare 等源导入必崩的问题。
- **FTShare 历史序列接入（v5.11）**：`FTShareDataSource` 封装 MCP 会话与分页拉取，`scripts/fetch_ftshare_series.py` 两阶段落盘 `ftshare_valuation`（30 只 × 46,119 行，补 required 的 `market_cap`）与 `ftshare_capital_flow`（30 只 × 20,483 行，703 天资金流）；六源 join 后 17 个特征中 15 个可用。
- **多源加载进主链路（v5.12）**：`load_panel_multi_source(base_source_id, aux_source_ids, ...)` 把六源 join 端到端接进 Orchestrator 冷启动——价量基准 + 估值/财报 PIT/资金流辅助经 `MultiSourceAligner` left join（低频稀疏 NaN 不 ffill），`data_version_hash` 覆盖所有参与源。真实数据验证：43,620 行 × 1454 天 × 30 标的 × 18 字段。
- **冷启动显式切换（v5.12 续）**：`run_min_kernel(data_source="l1_multi")` 显式 opt-in 走六源多源加载（默认仍合成、不做隐式环境探测以保可重复）；`run_shadow`/`run_ablation`/`run_full` 透传 `data_source`/`layout`，整条冷启动链路可切真实数据。
- **组合层适配稀疏上市（v5.12 续）**：修复真实数据下组合 Sharpe=NaN——真实 30 只股票上市日不同，`returns` 早期行全 NaN，`0*NaN=NaN` 经 `.sum()` 污染整条收益；收益聚合改 `np.nansum`（未上市资产不贡献收益）。真实数据冷启动端到端跑通（Sharpe 1.106、15 个 OOS 批次）。
- **Provider 血统治理（v6.0；Q134 贯通画像 model）**：角色→provider 冻结路由表（带哈希、异构有上限）；`.env` 画像级 `REASONING_MODEL`/`DIVERSE_MODEL`/`CHEAP_MODEL` 须逐位贯通到实际 HTTP `body["model"]`、`routing.model` 与请求指纹，不得被 provider 层 `pinned_model` 顶替（Q134 修复）；服务端实际版本 `raw["model"]` 进 effective 指纹并写 `model_config_changed`；评分序列按模型配置段切分；禁止静默 fallback，降级产物隔离且不计 N、不得 promotion；裁判/确定性角色无 provider。
- **工具层血统（v6.1）**：Tool 按 pure / effectful 二分，effectful 钉死幂等键/已执行记录/不可重放三选一；调用事件化；聚合工具内部试验数经 `trial_counter` 系统派生进 N；实现哈希+依赖+数据快照进指纹；PIT/holdout 参数级 invariant；`TOOL_INFRA` 失败不计 N；MCP 请求响应落事件流、外部禁隐状态。
- **单表数据源收敛（v5.13）**：按用户决策（外部数据溯源由用户负责、项目只认一张表），`scripts/fuse_sources.py` 把六源经 `MultiSourceAligner` 融合成 `fused` 单表；主链路 `DEFAULT_MULTI_SOURCE` 改为 `{"base": "fused", "aux": []}`，`ParquetDataSource.append_partitioned` 支持每日增量只追加新交易日、旧分区不动；`scripts/fetch_incremental.py` / `fetch_12y_history.py` 分别承担每日增量与 12 年断点续拉。
- **历史市值构造（v5.14）**：`scripts/build_market_cap.py` 用新浪财报「实收资本(或股本)」× 腾讯不复权收盘价 × 面值/口径系数，补齐 `ftshare_valuation` 在 2014~2019 的 `market_cap` 缺口。系数由 2020~2026 重叠期对拍 FTShare 市值标定（601899=10、688981≈35.26，其余≈1），存 `raw/market_cap_coefficients.json`；送转股窗口的 PIT 时滞是正确行为（不用未来股本）。数值校验 69/88 组误差 <0.01%，落盘后 `ftshare_valuation` 从 1673 天扩到 2915 天（2014-12-01~2026-11-27）、早期市值 100% 非空且 pe/pb/ps 保持 NaN 不编造。
- **智兔单源最优方案（v6.2）**：实测五类外部源后确认智兔免费证书是唯一同时满足 12 年深度 + PIT 披露日 + 官方市值对拍 1.0 + 等比复权无负价的单源。新增 `ZhituDataSource`（2001 起价量/fr 复权、PIT 股本构造市值与换手率、带 plrq 的财报 PIT），替换腾讯价量线、新浪股本标定、东财财报链路；`scripts/build_fused_zhitu.py` 以智兔为基准融合 baostock 估值 + 东财 f52 资金流写 `fused_zhitu`（默认不破坏旧 fused，`--promote` 才覆盖）。600519 真实验证 2915 行 × 21 字段、市值 100% 非空、财报 PIT 正确稀疏。`main_net_inflow` 仍只认东财 f52（智兔口径不等价不可混拼），TqSdk/pytdx 数据能力不满足要求不接入。
- **价格口径统一为 hfq（v6.3）**：旧 fused 用腾讯 qfq（等差减法复权，高分红老股 2014~2018 出负价），12y 缓存用 hfq（等比乘法复权，恒正）；二者比值在 6.39~7.19 波动、非恒定，不能拼表。`scripts/unify_fused_hfq.py` 以 12y hfq 为统一口径重写主表：OHLC/returns/pre_close 全部 hfq 自洽，volume/amount 保留真实成交值，市值/估值从 `ftshare_valuation` 补 12 年，财报 PIT/资金流重叠期保留、早期留 null 不编造；硬校验负价与重复键。主表 fused 现为 **30 只 × 68,644 行、2014-12-01~2026-11-27、零负价、市值 100% 非空**，默认写 `fused_hfq`、`--promote --rebuild` 才覆盖。
- **字段口径修正三连（v6.4）**：① 财报 PIT 补齐前 6 年——新增 `scripts/fetch_zhitu_fundamental.py` 用智兔 `/hs/fin/ratios` 一次拉 30 只全历史（2014 起、带 plrq 披露日），roe 有值 618→818 行、yoy_revenue_growth 从几乎全空→818 行，质量/成长因子覆盖 12 年；② amount 成交额口径修正——腾讯日线本就无成交额，废弃 `volume/100×均价` 的错误近似（比真实小约 14.5 倍），改从 baostock 真实成交额补（600519=58.49 亿，对拍智兔一致），前 6 年无来源留 null 不编造；③ 标注废弃 `ev_ebitda`/`dividend_yield`/`northbound_net_flow`（永久无数据源），特征库新增 `DEPRECATED_FEATURES` 标记 `dividend_yield_rank`/`northbound_flow_intensity` 两个永远 NaN 的因子。

## 架构目标与当前状态

四个目标是一条纵向依赖链，而非并列功能：**持久化记忆（地基）→ Session 记忆 / Skill（两种时间尺度的记忆载体）→ 受治理多智能体协作（消费层）**。

| 目标 | 核心组件 | 当前状态 |
|---|---|---|
| **受治理多智能体协同** | Orchestrator + Saga + Bulkhead + CircuitBreaker + 结构化契约 + 裁判三票 | 已实现：固定角色分工、事件/投影/契约、裁判不可进化；节点三态与边通行可重放。非涌现式蜂群；真并发未跑 |
| **Agent 自主进化** | L7 夜间评分 + 季度反思 + 提示词门控 | 已实现：grade → reflect → gate → apply → rebuild 全链接通；真实 LLM 下待验证 |
| **Session 记忆协同** | SessionManager + 三层记忆 + ContextAssembler | 已实现闭环：跨轮复用同一 session_id，记忆经 Assembler 回流进 agent prompt 并留审计事件 |
| **Skill 驱动研究闭环** | SkillRegistry + SkillExecutor + ToolRegistry + 双层契约 + 五重治理 | 已实现闭环：写/读/评/撤回四段齐全，十条 P0 断言落地 |
| **持久化因子记忆** | FactorMemory（事件流投影）+ CheckpointStore | 已实现：append-only 事件流为真相源；写序列化点 = 进程内锁 + 跨进程文件锁，支持检查点恢复与增量回放 |
| **血统可追踪因子进化** | LineageGraph（networkx）+ RequestFingerprint + 快照 + agent-hop trace | 已实现：L2 → L7 贯通；provider 与服务端实际版本均进指纹；每跳一个 span，只携带 event_ref |
| **Provider 路由血统** | `core/llm/routing.py` + `model_lineage.py` | 已实现：冻结角色表 + 表哈希进快照；版本变更派生新 eval_anchor；失败只挂起不切换；降级产物隔离 |
| **工具层副作用血统** | `core/tool/contract.py` + `fingerprint.py` + `pit_guard.py` + `executor.py` | 已实现：purity 二分与三选一重放语义；调用事件化；聚合工具计 N；实现哈希进指纹；参数级 PIT；MCP 边界 |
| **白纸重构（v2 渐进迁移）** | `core/event_log/{sqlite_event_log.py,bootstrap.py}` + `core/tristate.py` + `core/experiment_anchor.py` + `core/stats/trial_recorder.py` + `core/llm/fake_llm_stubs.py` + `core/runmode.py` + `core/ops/run_context.py` | 全部 5 阶段主干落地：SQLite 四表事实源（events/decisions/scores/trials）、三态语义、实验锚点、口径进主键、四类假 LLM 桩端到端约束、STUB/REAL 显式双态门控、一次运行的调度/成本/trace 门面。事件日志已彻底白纸化：全局单例、`event_log or GLOBAL_EVENT_LOG` 迁移缝与协议层（`EventLogLike` / 缺参哨兵 / `require_event_log`）全删，组件直接依赖 `SqliteEventLog`，缺注入即 `TypeError`，组合根 `create_event_log()` 唯一建库；JSONL `EventLog` 降级为旧备份读取器。事实源结构收口（v6.25 续）：`prev_id` 外键自引用（引用完整）+ `content_hash` 密码学链（防篡改）+ `events_view`/INSTEAD OF 触发器（INSERT-only）三机制并存；`decisions` 补 `input_snapshot`/`score_id`/`referee`/`verdict`、`scores` 补 `n`；`trials` 表只经 `TrialRecorder` 受限写口、进化侧只读连接，N 口径从「不得自报」升级为「写不进/拿不到写口」。真机 HTTP 冒烟 D1–D7 已实测通过（2026-12-12，门控不进默认基线；服务端版本漂移 `qwen3.7-plus→qwen-plus` 进 eval_anchor 实证）。进度见 `docs/greenfield_architecture_layers_v2.md` §7.1 |
| **统计纯函数层独立发包** | 顶层 `quant_stats/`（自带 `pyproject.toml`）+ `core/stats/` 薄 shim | 已实现：DSR/BH-FDR/PBO/MP 去噪/Newey-West/p 值抽为零 `quant_swarm` 依赖的独立包，可单独 `pip wheel`；既有 `from quant_swarm.core.stats import X` 零改动；7 项独立性/同一性测试防漂移 |
| **显式双态门控 + 运维门面** | `core/runmode.py` + `core/ops/run_context.py` + `main_tier/l4_sandbox/sandbox.py` | 已实现：STUB/REAL 两态显式声明（禁裸字符串/禁静默混用，不一致抛 ModeViolationError），模式指纹进事件；执行层延伸——ExecutorResult 携带 run_mode+指纹、SandboxLayer 全路径打标、STUB 执行结果自动不计 N（不得 promotion）；RunContext 用三态表达成本/trace 缺失、STUB 成本 Unavailable 不计真机账、close 落 run_context_closed 事件；37 项测试 |

## v5.4–v6.1 关键演进

| 版本 | 关键变更 |
|---|---|
| **v5.4** | 双入口研究模式：用户叙事驱动（`user_directed`）+ 自主系统探索（`agent_autonomous` / `epsilon_explore`）；新增 NarrativeIntake、BudgetSplit、TaxonomyRegistry、DriftSentinel |
| **v5.5** | ContextAssembler 与真实 token 计数；显式压缩事件；Session/技能状态改为事件流投影与位点校验；权重进入事件 payload |
| **v5.6** | 多智能体协作治理定稿：受治理分工、写事件+读投影+强类型契约、审计三件套、prompt 注入防护、角色四分法、FSM 与降级策略 |
| **v5.7** | Skill 双层契约：契约冻结 + Learnings 五重治理 + 评估锚点准入 + N 从 trial_counter 派生；E1/E2/E3/E4 全部实施 |
| **v5.8** | 架构目标闭环：Session 跨轮延续与记忆读回；EventLog 检查点与增量投影；"蜂群"正名为"受治理多智能体协作" |
| **v5.9** | 协作可审计性：Saga 三态与边通行记录；写序列化点与跨进程链尾修复；补偿不冲销 N；裁判三票串行短路；agent-hop trace |
| **v5.10** | 历史序列接入：baostock 估值/换手/成交额 + 财报 `pubDate` PIT；东财主力净流入；两阶段脚本落盘 L1，多源 left join |
| **v5.11** | 字符串日期导入兼容（polars 2.x 双格式）；FTShare MCP 接入：市值 + 长周期资金流落盘，六源 join 解活 `main_flow_intensity` |
| **v5.12** | 多源加载进主链路：`load_panel_multi_source` 把六源 join 端到端接进 Orchestrator 冷启动，`data_version_hash` 覆盖所有参与源；冷启动显式 opt-in（`data_source="l1_multi"`）；组合层适配稀疏上市（收益聚合 `np.nansum` 修 Sharpe NaN） |
| **v5.13** | 单表数据源收敛：六源融合成 `fused` 单表、主链路只读 fused；追加式增量写入；每日增量 + 12 年断点续拉脚本与定时任务 |
| **v5.14** | 历史市值构造：新浪财报股本 × 腾讯不复权价 × 面值系数，FTShare 市值从 1673 天扩到 2915 天（2014 起），系数重叠期标定 + 数值对拍 |
| **v6.0** | Provider 血统治理：冻结角色路由表 + 服务商实际版本进指纹 + 评分分段 + 降级隔离；裁判无 provider |
| **v6.1** | 工具层血统：purity 二分 + effectful 三选一重放 + 调用事件化 + 聚合工具系统派生 N + 实现哈希进指纹 + 参数级 PIT + MCP 边界 |
| **v6.2** | 智兔单源最优方案：`ZhituDataSource`（等比复权 + PIT 股本构造市值 + 带披露日财报），`build_fused_zhitu.py` 融合写单表 |
| **v6.3** | fused 价格口径统一为 hfq 等比复权：`unify_fused_hfq.py` 重写主表 30 只 × 12 年、零负价、市值/收益率自洽 |
| **v6.4** | 字段口径修正：财报 PIT 补前 6 年（智兔 ratios）、amount 改真实成交额（弃错误近似）、废弃 3 个无源字段与 2 个无效因子 |
| **v6.5** | 扩池 100 只实测（中证 500 等间隔抽样）：fused 30→100 只 × 236,284 行；修复增量融合 schema bug（空财报表丢 5 列）；实测扩池 Sharpe 0.760→0.686（市值/资金流覆盖不足所致），未盲目扩池 |
| **v6.6** | 多 provider 运维三件套：密钥管理补强（.env 入 gitignore、qwen 键名对齐 DASHSCOPE_API_KEY、启动期 key 检查）、成本追踪熔断（CostTracker：token→金额 + 每日预算上限 + 聚合）、同 provider 瞬态重试（复用 RetryPolicy 接入内核，4xx 不重试） |
| **v6.7** | 模型名 .env 覆盖机制：`ProviderConfig` 新增 `model_env`（`OPENAI_MODEL`/`DEEPSEEK_MODEL`/`QWEN_MODEL`），`effective_model()` 优先取 env 覆盖、缺省回落 `pinned_model`；覆盖后的模型名进入请求指纹与血统 key，自动切新评分段（不改代码切模型且可重算） |
| **v6.8** | Provider 健康门控：冷启动连通探活（`probe_provider`：1-token 极小请求验证 key+端点+模型真实可用）+ 运行期暂停态（`ProviderHealthGate`：provider 不可用即暂停、显式拒绝并提示用户、resume 后恢复；不 fallback、不自动恢复） |
| **v6.9** | 裁判血统：裁判阈值（`FrozenThresholds`）获得与 provider 血统同等级的版本/切段/审批治理（`JudgeLineage`：阈值哈希进决策事件、变更即切段、`audit_judge_change` 强制 reason+approval_ref）；`ConfigVersionManager` 从死代码接入 orchestrator 主链路 |
| **v6.10** | 画像级 provider 覆盖（折中方案落地）：`.env` 暴露 `REASONING_PROVIDER`/`DIVERSE_PROVIDER`/`CHEAP_PROVIDER` 只覆盖「画像 → provider」层（「角色 → 画像」仍冻结），`effective_profile_mapping()` 缺省回落冻结值；覆盖进 `routing_table_hash` → 进任务快照 → 切换即切新评分段；覆盖值必须是已声明 provider，否则启动期硬失败 |
| **v6.11** | 异构 LLM 校验器归位：`HeterogeneousValidator` 彻底重命名为 `SemanticProbe`（文件 `validator.py`→`semantic_probe.py`、类/`SemanticProbeVerdict`/`SEMANTIC_PROBE_SCHEMA` 全对齐）、归类 `LLM_AGENT`（与裁判 `validator` 彻底解耦），从「一票否决的裁判」降为「提怀疑的选手」；`FactorGate` 去掉 `llm_pass=False` 一票否决、字段 `validator_verdict`→`semantic_probe_verdict`，LLM 校验结论只作旁路证据落事件流（`semantic_probe_verdict`/`semantic_probe_error`），最终 gate 由 `facts.py` 确定性校验 + 因果隔离/方向一致性决定（对齐微软白皮书：LLM 只产证据，分数在模型外由确定性规则算） |
| **v6.12** | 画像二元定制（provider + model）：画像 = `(provider, model)` 两个字段，`.env` 暴露 `REASONING_MODEL`/`DIVERSE_MODEL`/`CHEAP_MODEL` 覆盖画像级 model（缺省回落该 provider 的 `pinned_model`）；`RoutingDecision` 新增 `model` 字段、`effective_profile_model()`、`PROFILE_MODEL_ENV`；解决了 v6.7 的死穴——model 原来只能按 provider 覆盖，无法表达「同 provider 不同画像用不同 model」（如 reasoning 用 `deepseek-reasoner`、cheap 用 `deepseek-chat` 省钱）；画像级 model 也进 `routing_table_hash` → 换 model 即切段 |
| **v6.13** | 滚动别名漂移治理（方案 C）：`deepseek-flash`/`qwen-plus` 等滚动别名请求名不变、底层模型静默升级，且响应 `served_model` 也返回别名，导致既有 `ModelConfigRegistry.observe()` 探测不到换脑；新增「服务端 `/models` 的 `name` 字段对账」——`ProviderConfig` 加 `rolling_alias` 标记、`ModelConfigRegistry.observe_serve_name()` 以 name（大版本号）为信号源、`adapter.list_models()` + `audited_client.probe_serve_names()` 拉 `/models` 对账，大版本漂移即写 `model_config_changed`（`source="serve_name"`）切段记账、不阻断流程；检查点级漂移（如 V4.1→V4.1-1017，name 也不更新）属已知盲区，由裁判层兜底 |
| **v6.14** | Docker 沙箱隔离落地：`DockerExecutor` 从 `NotImplementedError` 桩实现为真实容器执行（`docker run --runtime=runsc --network=none --cap-drop=ALL --security-opt=no-new-privileges --read-only` 强隔离）；新增自包含求值脚本 `sandbox_runner.py`（空 builtins + 白名单函数 + 资源限制，容器/子进程共用，结果与进程内 eval 一致）；`SubprocessExecutor` 复用同一脚本，修复旧 wrapper「eval 后丢弃结果只打印 EXEC_OK、且依赖 host 包不注入数据」两个缺陷；`FactorEvaluator` 支持注入 executor（`evaluate` 走隔离求值）；`SandboxLayer` 通过 `SANDBOX_EXECUTOR_MODE` 环境变量 opt-in docker（默认 subprocess 向后兼容）；主链路 `_compute_metrics` 接入 sandbox executor，隔离失败为「硬失败」不静默降级为零矩阵；新增 `Dockerfile`（python:3.11-slim + numpy + 非 root 用户） |
| **v6.15** | 引擎层与隔离层正交解耦：新增 `core/executor/engine.py`（`EngineBackend` DOCKER/KIRI/PODMAN + `EngineConfig`）与 `core/executor/runtime.py`（`SandboxRuntime` RUNC/GVISOR/FIRECRACKER + `RuntimeConfig` + `is_linux_only`）；`DockerExecutor` 不再把 runtime 写死为 runsc，改为由 `engine`/`runtime_config` 注入，默认隔离运行时改 runc（Windows 上 runsc 不可用）；删除死代码 `_build_seccomp_profile()`；`Executor` 门面透传引擎/隔离配置；支持「引擎换 Kiri 提速 + 隔离保持 runc」「隔离上 gVisor 强隔离」等任意正交组合，隔离失败=硬失败纪律不变 |
| **v6.16** | gVisor 真机验证 + DockerExecutor stdin bug 修复：在 WSL2 内独立 Docker Engine（29.10.1）+ runsc（release-20261130.0）完成三连验证——runsc 可用（`--runtime=runsc hello-world` 成功）、Sentry 真实拦截（容器内 `/proc/version` 返回 `4.19.0-gvisor` 而非宿主内核）、沙箱端到端求值（`ts_mean` 正确、`__import__` 逃逸被拦截）；修复 `DockerExecutor` 未传 stdin 导致容器内 `eval("")` 报 SyntaxError 的真机 bug（命令加 `-i` + `subprocess.run` 传 `input=`）；WSL2 关键坑：gVisor 默认 systrap 平台 OOM，需 `--platform=ptrace`；arch 目录是 `x86_64` 而非 `amd64` |
| **v6.17** | 主链路接入 gVisor 并真机跑通因子回测：`SandboxLayer` 新增 `runtime_config`/`engine` 参数透传给 `Executor`→`DockerExecutor`，docker 模式从 `SANDBOX_RUNTIME` 环境变量 opt-in 隔离运行时（`gvisor`/`runsc`→GVISOR、`firecracker`→FIRECRACKER，缺省 runc，非法值回退）；WSL2 内以 `SANDBOX_EXECUTOR_MODE=docker SANDBOX_RUNTIME=gvisor` 跑通主链路 `SandboxLayer.execute("ts_mean(returns,20)")` 返回正确 (60,8) 因子矩阵、与进程内 eval 逐元素一致、逃逸被 DSL 拦截、容器内 `/proc/version` 返回 `4.19.0-gvisor`（铁证跑在 Sentry 非降级 runc）；真机修复 2 个跨平台 bug——`subprocess.run(input=...)` 需 bytes（Py3.10 报 TypeError）、`tempfile.mkdtemp()` 0700 致容器非 root 无法进入只读挂载（改 0755） |
| **v6.18** | 批量求值消除逐因子容器冷启动：`sandbox_runner.py` 新增 `run_batch`（同一受限环境依次求值多个表达式，输出 `results` 列表，向后兼容单 code 协议）；`DockerExecutor`/`SubprocessExecutor` 新增 `execute_batch`（一次容器/进程求值多个表达式，`return_value` 为 `list[ndarray|None]`，单表达式失败记 None 不影响整体）；`FactorEvaluator.evaluate_batch` 在 executor 支持批量时走 `_evaluate_batch_isolated`；WSL2 内 gVisor 批量求值 8 表达式一次容器、与进程内 eval 一致（容器启动 N→1）。Firecracker 暂缓（需 Go 工具链编译 + rootfs 构建，隔离收益相对 gVisor 有限，KVM 已确认满足）；Kiri 暂缓（无 runsc 会丢 gVisor 强隔离，提速收益被批量求值摊薄） |
| **v6.19** | 按优先级清完六项未实现项：① 悟道价量补齐 30 只 × 150 天完整落盘 `wudao_price_v3`（修复 `fetch_wudao_price.py` 缺 sys.path 引导 bug）；② 事件流自动检查点 + 旧快照回收（`AutoCheckpoint` + `CheckpointStore.prune` + `EventLog.install_auto_checkpoint` 可选挂载）；③ Bulkhead/CircuitBreaker 真并发场景（asyncio 真并发验证并发上限/无泄漏/熔断恢复）；④ 真实 LLM 供应商 L7 进化闭环（`smoke_l7_real_llm.py` 走真实 DeepSeek/Qwen 跑通七步 CoT，修复 prompt 缺 JSON 字段名契约）；⑤ effectful 工具真实外部源端到端（真实磁盘写盘验证三重放语义 + 失败 TOOL_INFRA）；⑥ 跨 provider 评分分段 eval_anchor 重绑接入 L7 断点检验（`NightlyGrader.grade` 写 eval_anchor + `PromptGate._assert_same_provider_segment` 跨段硬拒绝） |
| **v6.20** | 设计审查四修复：① 事件名单一真相源——145 个内部审计事件常量补登进 `core/events.py`（`ALL_EVENTS` 全量枚举），74 个源文件 191 处 `append("字面量")` 全量替换为常量引用，新增守护测试静态扫描断言"任何 append 字面量都必须已登记"（负向对照防假断言）；② 删除历史壳文件 `core/data.py`/`core/dsl.py`（与同名包并存导致解析歧义，已确认包优先、壳文件从未被 import）；③ 修复 README 三处过时章节锚点（§15/v6.1 → §48/v6.19）；④ 包版本号 `3.6.0` → `6.19.0` 对齐设计版本 |
| **v6.21** | 补齐 López de Prado 框架最后两道统计防线：① PBO（`core/stats/pbo.py` `compute_pbo`）——CSCV 组合对称交叉验证度量"样本内冠军在样本外掉队概率"，输出 PBO/logit/ω̄ 分布/绩效退化/一阶随机占优；② 矩阵去噪（`core/stats/denoise.py`）——Marchenko-Pastur RMT 协方差/相关系数去噪（`denoise_covariance`/`denoise_correlation`/`mp_threshold`，噪声特征值收缩保半正定、corr 支持 detoning 剥市场模式）+ 正交化 v1（`orthogonalize` 伪逆投影使非对角净暴露归零）。纯 numpy/scipy 零新增依赖，seed 可注入保可复现 |
| **v6.22** | import 前缀标准化 + 目录改回 `quant_swarm`：① 项目目录 `quant_swarm2` → `quant_swarm`（与包名 `quant-swarm`、git remote `quant_swarm.git` 对齐，修复 `.pth` 指向不匹配的环境残留）；② 全量 1514 处无前缀顶级包 import（`core.`/`main_tier.`/`candidate_tier.`/`ablation.`/`orchestration.`）迁移为 `quant_swarm.` 标准前缀（`scripts/migrate_imports.py` 自动化，含 7 处动态 import 字符串 + scripts 目录 + sys.path 引导修正）；③ 删除 `.venv/core/` 12 个 0 字节历史空壳，消除解析歧义；④ 现在从项目根直接 `pytest` 即可，无需 `cd src/quant_swarm` |
| **v6.23** | 因子回测数据/信息缺口补齐（三件，详见 `docs/factor_research_data_gap_plan.md`）：① **M1 可交易性掩码**（`core/backtest/tradable.py`）——用已有字段屏蔽涨跌停/停牌/无数据日，零新增数据源；② **M2 行业中性化**（`core/backtest/neutralize.py` + `IndustryDataSource`）——baostock 申万行业标签 + 行业内 demean，剔除"押行业"假 Alpha；③ **M3 幸存者偏差修正**（`UniverseDataSource` + `filter_universe`）——上市日/退市日/ST 名单过滤，消除回测收益静默虚高；④ **M4 股息率接入**（`DividendDataSource`）——激活 `dividend_yield` 字段与 `dividend_yield_rank` 红利因子，补上"红利"独立风格 |
| **v6.24** | 截面宽度扩展 30 → 5,583 只（同花顺 Market Dumps 接入，详见 `docs/data_fill_strategy.md`）：① **全市场日线基底** `market_daily`（`scripts/build_market_daily.py`）——2,428 分区 / 1,043.55 万行 / 5,583 标的 × 2,428 天（2016-12-05~2026-12-03），构建 25 秒，与 fused 量额对拍 volume 99.98% / amount 100.00%；② **自研等比复权**（`core/data/adjust.py`）——原始价 + 除权事件推导因子，向量化，摆脱智兔 `fr` 单点依赖；10 年滚动窗口下固定用后复权（前复权需窗口前价格无法自洽），极端收益率行数 0；③ **修复 L1 分区字符串日期过滤失效**（`parquet_source.py`，fused 同样受影响，字符串字面量比 Date 列抛 InvalidOperationError）；④ 新增 `scripts/fetch_ths_dump.py` / `scripts/run_ths_daily.py` / `scripts/compare_ths_fused.py`；⑤ **巨潮 ST/退市风险警示状态机**（`core/data/cninfo_source.py` + `scripts/fetch_st_intervals.py`）——修复 v6.23 `is_st` 取今日快照导致全历史恒 False 的静默失效；三路查询（category + 2 searchkey）合并，处理「撤消」异体字 / 「申请撤销」过程性公告 / 复合「撤销暨继续实施」三类坑，实测 100 只池 10 只曾 ST、13 个区间；⑥ 测试 +48 项（合计 1,010 passed） |


## 概念出处

| 概念 | 出处 | 本项目用法 |
|---|---|---|
| **Skill** | Agent Skills 开放标准（Linux Foundation AAIF） | 契约 `skills/<name>/SKILL.md` + 经验 `LEARNINGS.md`（v5.7 双层） |
| **Tool** | MCP 规范 / OpenAI Function Calling | 可执行动作 `ToolContract`；Skill 只声明白名单，注册权在 ToolRegistry |
| **Event Sourcing / CQRS** | Martin Fowler / Greg Young | 事件流写、投影读；快照只是加速结构，真相源是事件流 |
| **Atomic File Replacement** | POSIX `rename(2)` 原子语义 | Parquet 写入原子性（不叫 2PC） |
| **Compensating Event** | 事件溯源模式 | 失败后追加补偿事件（不叫"回滚"） |
| **Circuit Breaker / Bulkhead** | Michael Nygard《Release It!》 | LLM 熔断 / Agent 级资源隔离 |
| **OpenTelemetry** | CNCF 标准 | 可观测性（sampled、ephemeral、observability-tier；权威源在 `event_log`）；只读观测页 `scripts/observability_page.py` 按 Saga 代码流程投影四层视图（Saga 12 步 / 候选因子流水线 / LLM 原子耗时 / 原始事件），支持 `run_id` 全局切换与 URL `?run_id=`（Q138）、`--serve` 本地 HTTP 跑期 SSE 实时刷新（Q130），span 只持 `event_log_refs`（Q129）、预算剪枝与真失败按 `failure_category` 解耦（Q132） |
| **W3C Trace Context** | W3C 标准 | `trace_id` / `span_id` 传播 |
| **Progressive Disclosure** | Agent Skills 开放标准 | Skill 元数据常驻、正文按需加载 |
| **ResearchPolicy** | 本项目自研概念（不对应任何现成标准） | 确定性方向打分（policy of the policy） |

## 版本演进

| 版本 | 核心变更 | 文献依据 |
|---|---|---|
| **v1.0** | 初始架构：L0–L6 + 多 Agent | TradingAgents, AlphaAgent, PhyloEvolve |
| **v2.0** | 加不变核心 + 冻结阈值 + 全局配置 | Governed Self-Evolution |
| **v3.0** | 加候选层 + 组合 PnL 前置 + 快慢双环 + 事件溯源 | 第三方第一轮批评 |
| **v3.1** | Candidate Tier + shadow mode + 消融功效预算 + 去重阈值冻结 | 第三方第二轮批评 |
| **v3.2** | 加 L7 Agent 自进化（设计）+ 拆 L1 为叙事门/因子门 | Steward (arXiv:2610.30557) |
| **v3.3** | 僵尸层淘汰 + mde 推导 + Newey-West + 因果隔离 + shadow 只写不读 + 项目成功判据 | 第三方第三轮批评 |
| **v3.4** | Harness 工程升级：运行时引擎 + 工具层 + 输出治理 + 三层记忆 | Harness Engineering Guide |
| **v3.5** | 特征工程层 + 分层回测 + 组合约束 + 因子级拥挤代理 | 量化思维导图 |
| **v3.6** | MultiIndex 标准化 + 增量特征缓存 + ICIR 加权 + LightGBM 合成（C7） | 经典量化流水线 |
| **v3.7** | 轨迹记录器 + 符号方向一致性 + 假设池 | QuantaAlpha (arXiv:2602.07085) |
| **v3.8** | 族体系开放化 + 边际增益 NW+FDR + 子集级有效秩 + 共拥挤拒绝 + 子集选择器 | 第三方多因子筛选批评 |
| **v3.9** | Parquet 数据源 + manifest + dtype 强制 | 第三方 Parquet 评论 |
| **v4.0** | 存储层协议：三层职责 + 原子文件替换 + manifest v2 + 分段链头 + 保留策略 + holdout 隔离 + 备份恢复 + SLO | 第三方存储层评论 |
| **v4.1** | 因子→收益转化：经济性硬门 + PaperTrading 桩 + 容量衰减监控 + 因子退场状态机 + Regime-aware 加权 | 第三方因子→收益评论 |
| **v4.2** | N 口径设计 + 确定性 ResearchPolicy 设计 + 代理打分级联设计 + 族体系开放化 | 第三方自主发掘评论 |
| **v4.3** | Skill 系统对齐 Agent Skills 开放标准（删除 AgentPlaybook） | Agent Skills 标准 |
| **v5.0** | （已被 v5.1 修正）生产级可靠性方案，但存在 2PC/Saga 错配、科研纪律塌缩 | 第三方 v5.0 评审 |
| **v5.1** | N 口径实现 + ResearchPolicy 实现 + Tool/Skill/Session/Memory/Lineage/LLM 补全 | 三方共识修正表 |
| **v5.2** | 补齐 v5.1 六处实伤：ResearchPolicy 出处单列、AtomicFileCommitter 改名、AuditedLLMClient 接入 L2、目标状态拆分、版本演进补注、tracer 只引用不持有 | 第三方 v5.1 评审 |
| **v5.3** | L7 骨架落地 + 血统链 L2→L7 贯通 + Progressive Disclosure + Tool 版本管理 + 优先级队列 | 第三方 v5.2 评审 |
| **v5.4** | 用户叙事 + 自主探索双入口；NarrativeIntake / BudgetSplit / TaxonomyRegistry / DriftSentinel | 本地 v5.4 架构设计文档 |
| **v5.5** | 上下文工程与记忆系统：ContextAssembler、显式压缩、事件投影与位点校验 | 第三方 context/memory 评审 |
| **v5.6** | 多智能体协作与框架：受治理分工、契约、审计、注入防护、角色四分法、编排加固 | 第三方多智能体评审 |
| **v5.7** | Skill 双层契约与五重治理；十条 P0 断言 | 第三方 Skill 评审 |
| **v5.8** | Session 读回闭环 + EventLog 检查点 + 目标命名正名 | 架构目标评审 |
| **v5.9** | 协作可审计性五条：Saga 三态 / 写序列化点 / 补偿不冲销 N / 裁判三票 / agent-hop trace | 第三方多智能体评审 |
| **v6.0** | Provider 血统治理：冻结角色路由 + 服务端版本进指纹 + 评分分段 + 降级隔离 | 第三方 provider 评审（按本项目现状修正） |
| **v6.1** | 工具层血统：purity 二分 / 重放三选一 / 系统派生 N / 实现哈希 / 参数级 PIT / MCP 边界 | 第三方 tools 评审（按本项目现状修正） |

## 快速开始

```bash
git clone <repo-url>
cd quant_swarm

# 用 uv 安装（推荐）
uv sync --extra dev

# 可选：ML 合成依赖（LightGBM）
uv sync --extra ml
```

## 运行测试

```bash
# 在项目根目录
uv run pytest

# 或用已创建的虚拟环境
.venv/Scripts/python.exe -m pytest       # Windows
.venv/bin/python -m pytest               # macOS / Linux
```

> v6.22 起：import 已统一为 `quant_swarm.core.xxx` 标准前缀（此前须 `cd src/quant_swarm` 才能解析无前缀的 `core.xxx`），现在**从项目根直接 `pytest` 即可**，无需 cd。

当前基线：CURRENT_BASELINE: **1599 passed / 5 skipped / 0 failed**。5 项跳过 = 1 项可选 LightGBM 未安装（安装 `--extra ml` 后即可运行，另 1 项随 Q59 测试归档迁出）+ 4 项真机 LLM 冒烟门控（默认不跑，需 `REAL_LLM_SMOKE=1` 且加载 `.env`）。Q68 删除链 A 四入口与 replay 底座后由 1420 降至 1387，Q79 Effect 记账骨架 +24 升至 1411，Q80 L2/L7 LLM 读回 +10 升至 1421，Q81 N 计数 Effect 拦截 +11 升至 1432，Q82 事件 Effect 唯一索引 +9 升至 1441，Q83 B 类工具 Effect 接线 +14 升至 1455，Q84 三处 replay_context 恢复入口自动注入 +13 升至 1468，Q85 C 类 FSM/skill/记忆 Effect 拦截 +23 升至 1491，Q87 两项边界闭合（SAGA_STEP run scope / READ_ONLY 全链写屏障 + FACTOR_WEIGHT_UPDATED 抑制）+15 升至 1506（含 2 条写口 scope 兼容性回归守卫），Q59 删 9 个零测试引用死代码文件 + 静态删除守卫 7 项 +7 升至 1513（删源码不改用例，含 narrator 负向对照）；Q59 第二批「先迁测试再删」归档 44 个测试文件（主套件保留 69 用例）、删 55 文件/6,344 行、守卫 7→8 项，净降 229 至 1284；分层依赖冻结守卫 2 项 +2 升至 1286；Q59 第三批恢复并接线实验锚点/裁判隔离/运维门面（6 模块）+ 12 项接线守卫、迁回 5 个归档测试文件共 54 用例，+66 升至 1352；Q89 G1a qstats 目标包落地 +5 拓扑守卫升至 1357；Q89 G1b qpanel 目标包落地 +4 拓扑守卫升至 1361；Q89 G1c qdata 目标包落地 +5 拓扑守卫升至 1366；Q89 G0a qledger 地基（hash+锚点）+4 守卫升至 1370；Q89 G0b qledger 全量地基（event_log/effect/events/记账门面）+3 守卫升至 1373（+1 死代码守卫防漂移守卫 = 1374）；Q89 G4 qharness 门禁 +10 升至 1384；Q90 G5 qops 运维门面落地 +4 拓扑守卫升至 1388；Q90 G3 qverdict 裁判包落地 +4 拓扑守卫升至 1392；Q90 G2 qkernel 成本子包落地 +4 拓扑守卫升至 1396；Q90 G2 qkernel 全量 + G3 qagents 落地 +8 拓扑守卫升至 1400；Q90 G2 收尾 l4_sandbox 迁入 qkernel +4 拓扑守卫升至 1404；Q90 G3 收尾 qorchestrator 控制流包落地 +4 拓扑守卫升至 1408；Q90 G3 invariant 机制归 qverdict +4 拓扑守卫升至 1412；Q91 生产组合根收编到 `qops.composition_root` +4 拓扑守卫升至 1416；Q93 48 脚本级验证基础设施 +5 守卫升至 1421（`archive/q59_dead_code_tests/` 余 39 文件，不进 pytest testpaths）；Q94 修复两个 smoke 脚本确定性 TypeError（补必填 event_log）+ verify_gvisor 环境前置断言 +3 静态守卫升至 1424；Q95 真实数据+真机 LLM 流程修复 5 个生产 bug（date 序列化×2/沙箱非数值字段/RateLimiter 与 httpx 跨事件循环/失败 traceback）+7 守卫升至 1431。Q96 约束单一真相源注入 system（DSL 符号全集 + schema 字段约束）+ AST 失败反馈重试 + 解析容错 + 评审 A1/C1/C2/D1/D3-1 落地 +19 守卫升至 1450。Q97 G6 物理清零（76 真实实现迁入 q*，生产路径零 quant_swarm import）+ 真机扩展特征 Bug 修复 +7 守卫升至 1453。Q98 零 re-export 收尾：三个 quant_* 独立包 + quant_swarm 244 个生产 shim 全部物理删除，测试 import 迁 q* 真相源、shim 守卫改旧路径不可导入判据、shim 白名单清零；删除前后均 1453 passed，数量不变（删 4 shim 同一性测试 +4 真相源自洽测试）。Q99 删除整个 quant_swarm 包：版本真相源迁 qcommon/version.py、skills 迁 src/skills、tests 迁 src/tests，真机 skills 从新路径加载 6 角色成功；全量与真机均零回归（1453 passed，真机 exit=0/N=9/backtested=6）。Q102 CODEGEN_FAILED 可观测细分（纯函数分类 +12 守卫，事件名不分裂、控制流不变）升至 1465。Q109 L6 观察锚点（factor_oos_observation 事件 + observation_ref 业务去重 + run 边界守卫，+8 守卫，不改 effect_key）升至 1473。Q110 L6 治理入口接线 + oos_ic 就绪守卫（缺数据禁用 IC 判据、绝不喂 0，治理入口从事件流重建在池因子并按窗口 key 去重，+11 守卫）升至 1484。Q111 按优先级闭合 L6/L7 跨轮：P0 真实 OOS 数据源旁路（close→前瞻收益→walk-forward rank IC+Sharpe，严格隔离 VAG，+8）、P1 治理入口接可运行命令 run_l6_lifecycle_review.py（+4，去重锚点移到 OBSERVATION 事件）、P2 L7 条数门槛独立入口 run_l7_reflect.py（+8），升至 1504；Q135 路线 B 全量日更链路：删 10 个 30 只脚本及其 5 项旧测试、改写 2 个集成测试并补 1 项「--incremental --finalize 先续拉再追加」回归守卫（净 -7），由 1600 降至 1593，Q135 续补 `PIT 财务 glob.parent.exists 缺陷`回归守卫 +1 升至 1594。真相源见 `docs/test_baseline.json`，由 `src/tests/core/test_doc_baseline.py` 断言防漂移。

## 目录结构

```text
quant_swarm/
├── README.md                      本文件
├── pyproject.toml                 依赖 + 测试配置（无 console_scripts 入口，运维脚本见 scripts/）
├── src/                           包根（12 个 q* 生产包 + skills 数据 + tests；零 quant_swarm；事实源落 events.db）
│   │                              Q99 起 quant_swarm 包已整体删除，生产真相源 100% 在 q* 包
│   ├── qdata/         (29)        数据接入：fused 单表、合成数据、布局、对齐、复权
│   ├── qpanel/        (10)        中立契约包：Panel / ResearchMode / 三态判定（零上层依赖）
│   ├── qstats/         (8)        纯统计函数独立包：DSR / BH-FDR / PBO / 去噪 / Newey-West
│   ├── qledger/       (46)        唯一事实源：append-only SQLite 事件流 + Effect 记账 + 会话/记忆/预算
│   ├── qkernel/       (60)        DSL / AST / 沙箱 / 回测 / 成本 / 组合 / 特征解析 / 消融原语
│   ├── qagents/       (92)        L0–L7 角色：治理/叙事/编码/进化/Skill/Tool/消融编排/门控
│   ├── qverdict/      (13)        裁判 + 不变量 + 漂移 + 血统（不产分数）
│   ├── qorchestrator/  (4)        控制流：12 步 Saga / 强类型契约 / 单轮入口
│   ├── qops/           (9)        运维门面：组合根 / 运行身份 / 成本反馈 / 模式门控
│   ├── qllm/          (17)        LLM 基础设施：审计客户端 / 冻结路由 / 防御解析 / 限速 / 成本
│   ├── qcommon/        (3)        跨层中立类型：角色四分法 + version.py（版本号唯一真相源）
│   ├── qharness/       (2)        测试横切门禁（不进生产依赖图）
│   ├── skills/         (18)       Agent Skill 契约数据（6 角色 × SKILL.md/spec.yaml/golden_cases.yaml）
│   └── tests/         (212)       测试宿主（含各批次断言与负向对照；pytest testpaths=src/tests）
│
├── docs/                          设计与协议文档
│   ├── factor_mining_implementation_plan.md   主设计文档
│   ├── architecture.md / data_contract.md / dsl_reference.md
│   ├── glossary.md / storage_protocol.md / a_share_data_source_survey.md / real_llm_onboarding_plan.md
│
└── scripts/                       运维脚本（用 `python scripts/<name>.py` 直接运行，非 pip 入口）
```

## 存储层三层职责

三层职责的权威定义在 `core/storage/tier_contract.py`；协议细节见 `docs/storage_protocol.md`。原则：

- **事件层**：append-only 事件流是唯一事实源，哈希链保证不可篡改。
- **投影层**：FactorMemory / SessionManager / SkillStateTracker 等读模型全部可从事件流重建，位点可校验。
- **制品层**：不可变快照与产物（manifest v2、分段链头、备份），写入走原子文件替换，不叫 2PC。
- **DuckDB 派生层（v6.25 续，可选依赖）**：`core/storage/duckdb_projection.py` 把 SQLite 事实源 `ATTACH ... (TYPE sqlite, READ_ONLY)` 只读挂载进 DuckDB 做列式投影（scores 按 experiment_id 聚合 / events 按类型计数 / trials 按 batch 计 N），是「SQLite 管记、DuckDB 管算」的「算」这一半；可随时删可重建，损坏=重建零风险，不造第二真相源。
- **重放可核验的数据版本锚点（v6.25 续）**：`resolve_data_version_hash()` 把 `BACKTESTED.data_version_hash` 从产物身份 `panel.artifact_id` 派生（显式注入优先、裸 Panel 不伪造），与 `RESEARCH_MODE_ENTERED` 同源可交叉核验；组合根 `run_research.py` 新增 `--start-date/--end-date`，显式窗口进产物 caliber → version 身份，钉同窗重建得同版本并命中 write-once，使"重放哪份数据"可核验（§68）。

检查点（v5.8）属于加速结构，不是第四层：它可被丢弃，真相源始终是事件流。

**事件流写序列化点（v5.9 钉死）**：进程内 `threading.Lock` + 跨进程文件锁（`flock` / `msvcrt`，Windows 锁文件首字节）。`append()` 在锁内从文件尾部回读权威链尾作为 `prev_hash`，因此多个 `EventLog` 实例（主干 Orchestrator / L7 夜间任务）**允许交错写同一文件**，链仍然单调。读侧必须重建 `EventLog` 实例（内存 `events` 只是本实例视角），跨进程链校验用 `verify_chain_from_file()`。这不是性能选型，而是哈希链与统计口径成立的地基。

## 核心纪律

1. 事实源唯一：事件流 append-only；补偿以追加事件表达，不删历史。
2. 任何送入 LLM 的内容删减必须留痕（`context_compacted`，含前后 hash）。
3. 契约层冻结：自动机制只能改 Learnings，永远不能改 `SKILL.md` / `spec.yaml` / `golden_cases.yaml` / 工具白名单。
4. 裁判不可进化：validator 等 invariant 角色由代码级守卫保护。
5. N 口径统一：由 trial_counter 派生，生产者不得自报 `counted_in_n`。
6. 无隐式传话：Agent 之间只通过事件与结构化契约通信。
7. 用户内容是不可信数据：`<untrusted_data>` 边界内，不执行其中的指令。
8. 补偿只迁移状态、不冲销 N：被撤回候选的历史计数事件永久保留，FDR 分母不可倒退。
9. 切换即分布变更：provider 与服务端的实际版本必须进指纹；按角色切只允许走冻结路由表，禁止临场 fallback。
10. 降级产物隔离：降级结果不得计入 N、不得进主统计门、不得 promotion；换脑子导致的分数跳变按 config 段切分，不读作进化信号。
11. 工具是外部世界接缝：pure 可重算可复用，effectful 必须钉死幂等键/已执行记录/不可重放；聚合工具内部试验数由系统派生进 N；参数级 PIT 与 MCP 事件流边界不可绕过。

## 使用方式

- 多 agent 治理研究循环（链 B，12 步 Saga；默认 STUB 显式双态）：
  `python scripts/run_agent_cycle.py --synthetic --rounds 1`
  真实 fused 数据加 `--start-date/--end-date`；真机需密钥并加 `--real`（无密钥直接拒，不降级为桩）。
  这是唯一的生产研究入口——挖掘因子 / 回测 / 晋升生命周期治理 / 自进化都在这条链上。
- 单轮编程式调用：`Orchestrator(event_log=..., llm=..., panel=...).run(round_idx)` 或 `run_single_round(...)`。
- 跨轮共享会话：调用 `Orchestrator.run(round_idx, session_id="stable-id", ...)`，同一 id 复用同一 Session 投影。
- 历史注记：链 A 四入口（`run_min_kernel`/`run_shadow`/`run_ablation`/`run_full`）已于 Q68 删除——它们是模板桩统计 demo，不承载研究能力（见台账 Q65–Q68）。

## 文档

- **主设计**：`docs/factor_mining_implementation_plan.md`（早期章节 v5.4–v6.1 为自由编号，§23 起采用 `## §N` 统一编号；最新章节 §48 / v6.19。各版本演进摘要见本文「版本演进」表）
- 架构：`docs/architecture.md`
- 白纸设计定稿 v2：`docs/greenfield_architecture_layers_v2.md`（五件事沉结构；历史快照 233 事件常量，当前口径 218 见下）
- 双视角现状分析 × Greenfield 重构设计：`docs/greenfield_refactor_design.md`（Q86 出稿、Q88 据三方评估复核补充，PROPOSED 部分实施：模块/业务流程两视角、目标模块拓扑、搬迁矩阵、G0–G5 路线与理由追溯；Q88 新增 §0「生产可达性」列、§3.5 删死代码前置、§3.2/§3.4 区分「已落地可搬」与「从零接线」、§5.2 四选项加入「删死代码+补守卫+接线」最低代价档；2026-12-14 复核作废初稿数字：唯一入口静态闭包（解析 PEP 562 `_LAZY`/相对 import/祖先 `__init__`/importlib 字面量）实测不可达 65 文件/7,683 行、死代码 64 文件/7,497 行=19.5%，初稿 103f/11,194L/29.2% 漏判活代码 `l1_favor/narrator.py`，复算脚本见设计稿 §6。Q59 选项1 删档两批已完成：首档删 9f/1,153L，第二档先迁测试再删 55f/6,344L（44 测试文件归档、主套件留 69 用例、静态守卫扩至 8 项），64f 全部删除、生产死代码归零；分层依赖守卫 2 项冻结删除后实测的 10 条反向边（新增/修复均须显式改清单）；第三批从 git 历史恢复 6 模块并接真实写口——实验锚点→scores、裁判子进程判定→decisions、ops 门面→组合根，迁回 5 个归档测试文件（54 用例）+ 12 项接线守卫；Q59 选项 1 三步全部完成，目标拓扑/G0–G5 按选项 2 留档未实施）
- 两阶段数据链路评审稿：`docs/two_stage_data_pipeline_review.md`（准入 vs 存续的裁决链、冻结阈值、OOS 口径、两层幂等；全阶段数据驱动已实现——R1 主链恒零假指标已由 Q123 修复，含出处索引与数据边界）
- 真机测试审计报告：`docs/real_machine_audit_2026-12-18.md`（全入口真机实跑 + 整改结果；P1 主链性能 653s→217s（ndarray 逐元素递归序列化修复）、P2 verify_chain 适配 SQLite、P3 样例库链断裂、P4 L7 JSON 解析容错均已修复；P6/P7 澄清为审计口径错误非 bug；§5 带 cProfile 与真机证据）
- 数据契约：`docs/data_contract.md`
- DSL 参考：`docs/dsl_reference.md`
- 术语：`docs/glossary.md`
- 存储协议：`docs/storage_protocol.md`（三层职责；写序列化点语义见本节「存储层三层职责」；§3 定义 OTel 只引用不持有与只读观测页入口）
- OTel 风格观测页：`python scripts/observability_page.py --path events.db --out-dir observability`（只读事件流 → 自包含 `index.html` + `otel_export.json`；按 Saga 代码顺序的 12 步流水线 / 候选因子状态 / LLM 原子耗时 / 原始事件 Logs，支持 `?run_id=` 全局切换，不改事实源；Q138）；跑期实时刷新：`python scripts/observability_page.py --path events.db --serve --port 8765`（仅 loopback 只读 HTTP + SSE `/stream`，浏览器自动更新，不改事实源；Q130）；失败分类与预算剪枝观测解耦见 `src/qkernel/failure.py` 与 `docs/storage_protocol.md` §3（Q132）；辩论输出格式回灌重试写 `llm_call_retried`、Codegen AST 纠错最多 2 次且不放宽白名单（Q133）
- 工作日志与续接摘要：`.workbuddy/memory/YYYY-MM-DD.md`

## 实现状态

| 维度 | 状态 |
|---|---|
| L0–L7 全链路 | 已贯通，StubLLM 端到端冒烟覆盖 |
| 因子挖掘 Saga | 已实现 12 节点（含裁判三票子状态），三态事件 + 边通行记录 + 补偿注册 + FSM + 降级策略 |
| 事件溯源与哈希链 | 已实现，含位点校验、检查点增量回放、跨进程链尾权威回读 |
| Session 记忆闭环 | 已实现跨轮延续 + 读回注入 + 审计留痕 |
| Skill 双层契约与五重治理 | 已实现，十条 P0 断言全部落地 |
| 受治理多智能体协作 | 已实现，八条 P0 断言 + B/C/D 批次落地；三票串行短路 + 五跳 agent-hop trace |
| Provider 血统治理 | 已实现：冻结角色路由表 + effective 指纹 + 版本变更事件与评分分段 + 降级隔离；12 项 P0 断言 |
| 工具层副作用血统 | 已实现：purity 二分 + 三选一重放 + 调用事件化 + 系统派生 N + 实现哈希 + 参数级 PIT + MCP 边界；15 项 P0 断言 |
| 入库侧防冗余门 | 已实现（v5.x）：`DiversityGate` 接入 `VaGGate` 统计门后，结构近重复 / 收益共拥挤 / 子集有效秩 / 条件数四项入库侧拒绝；BH-FDR 真正批次校正；容量利用率→连续权重回写生命周期 |
| 多源特征接入 | 已实现（v5.4）：数据契约扩展估值/财报/资金流字段（`FieldSpec.required` 区分必需/扩展）；`FEATURE_LIBRARY` 新增 valuation/fundamental/capital_flow 三类 8 特征；`FactChecker` 机制族映射扩展；`PanelBuilder`/`FeatureBuilder` 宽容化（契约全集、数据子集）。多源对齐器 / 真实数据源 / 特征接 L1 生成仍未接（见未实现项） |
| 多源数据接入 | 已实现（v5.5）：`FundamentalDataSource`（财报按 `announce_date` PIT 过滤消除前视）+ `MultiSourceAligner`（以价量为基准、低频表 left join 保持稀疏 NaN）。真实数据接主链路已于 v5.12 完成（`load_panel_multi_source`） |
| 特征接入 L1 因子生成 | 已实现（v5.6）：`FeatureResolver` 把 `FEATURE_LIBRARY` 特征真正注入 DSL 执行环境（`RestrictedEnv`）；`DSLChecker` 白名单与 `FactChecker.check_data_observability` 对齐特征库；L1 生成表达式只能引用已注册特征、不能凭空发明字段。真实数据接主链路仍未接（见未实现项） |
| 真实数据接入骨架 | 已实现（v5.7）：落盘布局 `DataLayout`（`D:\quant_data`）+ 离线导入管线 `IngestPipeline`/`ColumnMapping` + 主链路桥接 `load_panel_from_parquet`；数据版本哈希进回测指纹。财报/资金流多源已于 v5.10–v5.12 落盘并接进主链路（`load_panel_multi_source`） |
| 悟道 A 股 MCP 数据源 | 已实现（v5.8）：`WudaoDataSource` 封装 `kline` 日 K 线拉取（单股逐拉保证 150 根完整、单位 ÷100 转小数、额度耗尽优雅降级）；契约扩展 OHLC 字段（`open/high/low/pre_close/amount`）；`scripts/fetch_wudao_price.py` 一键拉取+落盘。真实 30 只 × 150 天落盘因当日额度耗尽待明日执行 |
| 腾讯历史日线数据源 | 已实现（v5.9）：`TencentDataSource` 分段拉取腾讯 K 线（单次 ≤640 根、每段 ≤700 自然日、6 年分 4 段），突破 MCP 的 150 根深度 + 50 次/天额度限制；三入口轮换防 WAF、O-C-H-L 顺序解析、成交量单位统一、qfq 负价断言；`scripts/fetch_tencent_history.py` 两阶段落盘（raw 缓存断点续拉 + 合并落 L1）。**真实数据已落盘**：30 只 × 1454 交易日（6 年）× 40,638 行，12 个 OOS 批次 |
| 历史序列接入 | 已实现（v5.10）：`BaostockDataSource` 日线扩展（精确成交额/换手率 ÷100/PE/PB/PS，当日可见 PIT 安全）+ 财报序列（`pubDate` 真实披露日做 PIT，披露日对齐到下一交易日，`announce_date` 保留原值；营收同比缺上一年同期不近似）；`EastmoneyFlowDataSource` 主力净流入（f52，免费接口上限 120 天）。`scripts/fetch_history_series.py` 两阶段落盘三张隔离 L1 表。**真实落盘**：估值 30 只 × 40,683 行；财报 PIT 版 30 只 × 657 行；资金流 30 只 × 3,564 行（120 天）。四源 left join 后 `pb/pe_rank_60` 各 39,123 有效值 |
| FTShare 历史序列 | 已实现（v5.11）：`FTShareDataSource` MCP 会话+分页；`scripts/fetch_ftshare_series.py` 两阶段落盘 `ftshare_valuation` 30 只 × 46,119 行（1,673 日，market_cap/PE/PB/PS）+ `ftshare_capital_flow` 30 只 × 20,483 行（703 日，main_net_inflow）；六源 join 43,620 行，market_cap 非空 40,683，main_flow_intensity 从 0 解活到 20,442 有效值 |
| 多源加载进主链路 | 已实现（v5.12）：`load_panel_multi_source(base_source_id, aux_source_ids)` 把六源 join 端到端接进 Orchestrator 冷启动；`data_version_hash` 对对齐后整张 df 计算覆盖所有源；真实数据验证 43,620 行 × 1454 天 × 30 标的 × 18 字段 |
| 冷启动显式切换 | 已实现（v5.12 续）：`run_min_kernel(data_source="l1_multi")` 显式 opt-in 走六源多源加载（默认 `"synthetic"` 保可重复，不做隐式环境探测）；`run_full` 全链路透传；`DEFAULT_MULTI_SOURCE` 固定六源 |
| 组合层适配稀疏上市 | 已实现（v5.12 续）：收益聚合 `.sum` → `np.nansum`，未上市资产（returns NaN）不污染组合收益；真实数据 Sharpe NaN→1.106、15 个 OOS 批次 |
| 门控层全链路适配真实数据 | 已实现（v5.12 续）：`MinimalKernel`/`EconomicGate` 收益聚合同样改 `np.nansum`（v5.12 遗漏点），`run_min_kernel` 上抛 `candidates` 修复 shadow/ablation 回退占位的链路断裂 |
| 消融功效适配真实数据 | 已实现（v5.12 续）：真实数据 12 个 OOS 批次（6 年）下，mde 下调到 0.15、power 下调到 0.35（非严格显著性）、`_winsorized_var` 稳健 pooled_sd 抵御极端批次；消融三层产出确定性 on/off 决策（C1.5/C5.5 demote、C3+ promote） |
| 单表数据源收敛 | 已实现（v5.13）：`scripts/fuse_sources.py` 六源融合成 `fused` 单表；`DEFAULT_MULTI_SOURCE={"base":"fused","aux":[]}`；`append_partitioned` 追加式增量；`scripts/fetch_incremental.py`/`fetch_12y_history.py` 每日增量 + 12 年断点续拉 |
| 历史市值构造 | 已实现（v5.14）：`scripts/build_market_cap.py` 新浪股本 × 腾讯不复权价 × 重叠期标定系数，补 `ftshare_valuation` 2014~2019 市值；30 只标定完成、22,570 行落盘、2915 天覆盖、早期市值 100% 非空；16 项可失败断言（含负向对照） |
| 智兔单源最优方案 | 已实现（v6.2）：`ZhituDataSource` 全历史价量（fr/br 等比复权）+ PIT 股本构造市值/换手率 + 带 plrq 的财报 PIT（与东财逐项一致）；`scripts/build_fused_zhitu.py` 融合写 `fused_zhitu`（默认不破坏旧 fused）；真实 600519 验证 2915 行 × 21 字段、市值 100% 非空；13 项可失败断言（含负向对照） |
| 价格口径统一为 hfq | 已实现（v6.3）：`scripts/unify_fused_hfq.py` 以 12y hfq 等比复权重写主表（OHLC/returns/pre_close 自洽、volume/amount 真实值、市值估值补 12 年、财报 PIT 早期留 null）；主表 fused = 30 只 × 68,644 行 / 2014-12-01~2026-11-27、零负价、市值 100% 非空；负价/重复键硬校验 |
| 字段口径修正 | 已实现（v6.4）：财报 PIT 用智兔 ratios 补前 6 年（roe 618→818 行、yoy 几乎全空→818 行）；amount 弃腾讯错误近似改 baostock 真实成交额；`ev_ebitda`/`dividend_yield`/`northbound_net_flow` 标注废弃 + 特征库 `DEPRECATED_FEATURES` 标记 2 个无效因子 |
| 扩池实测（v6.5） | 已实现：100 只实验表 × 236,284 行在 `fused_100_exp`，主表 `fused` 恢复 30 只；四源 raw 100/100、智兔财报 99/100；实测 Sharpe 30 只 0.760 vs 100 只 0.686（新增 70 只市值/资金流 0% 覆盖），**不盲目扩池** |
| 增量融合 schema 修复 | 已实现（v6.5）：`fetch_incremental.py` 传带 schema 空财报表，避免 5 列丢失；修补 2 个已坏分区；3 项可失败断言（含负向对照 + 已落盘分区契约） |
| 增量新交易日覆盖度修复 | 已实现（v6.5，2026-12-02）：`refetch_new_days()` 对新交易日单日精确重拉腾讯价量（避开多日区间漏标的），落盘前 90% 覆盖率断言，残缺即拒写；3 项可失败断言（含负向对照 + 回退分支） |
| 数据接入与因子研究彻底解耦 | 已实现（2026-12-12，阶段 1）：边界定在「不可变、已对齐、自描述的数据产物」上——中立包 `quant_panel`（契约 / Panel / Artifact / 只读 `PanelReader` 抽象，零 `quant_swarm` 依赖）、生产侧 `ParquetArtifactStore`（write-once、版本由 `(name, caliber, content_hash, builder_version)` 派生、无 latest）+ `build_panel_artifact`（join/网格/ST 过滤全在生产侧）、研究侧入口 `run_min_kernel/run_shadow/run_ablation/run_full` 只接受 Panel 并由 `assert_countable` 拒绝探索态/匿名面板；`orchestration/data_loading.py` 已删除，可交易性掩码改由研究侧 `ensure_tradable_mask` 推导；组合根 `scripts/run_research.py` + 测试 fixture 显式注入。15 条可失败断言见 `tests/architecture/test_data_research_boundary.py`。阶段 2 已实现（2026-12-12，设计稿 §10）：生产侧物理迁出为独立包 `quant_ingest`（自带 pyproject / README / 事件名真相源 `events.py` / `EventSink` 注入协议），`quant_swarm.core.data` 与 `core/storage` 的 `manifest_v2`/`atomic_replace` 彻底迁出且不留 shim，127 测试 + 47 脚本全量改 import，13 条断言（`tests/architecture/test_quant_ingest_extraction.py`，B1–B8 含负向对照）全绿。阶段 3 已实现（2026-12-12，设计稿 §11）：探索态 provenance 接双态门控——`quant_panel` 新增 `ResearchMode`（FORMAL/EXPLORATORY 两态，无「自动」）+ `ResearchRun` 冻结声明 + `assert_mode_consistent`（匿名面板任何通道都拒、FORMAL 拒探索态产物、EXPLORATORY 放行但不计数）；研究侧 `core/research_mode.py` 派生 `trial_mode_for`/`assert_formal`/`enter_research_mode`；四个研究入口新增必填 keyword-only `mode`，`run_ablation`/`run_full` 探索态硬拒；`GovernanceLayer(research_mode=...)` 绑定后 `record_trial` 的 trial mode 由绑定派生、显式传冲突 mode 即 `ResearchModeViolation`；`SearchBatchCounter.record` 的 mode 收窄到 `TRIAL_MODES` 四值、未知即 `UnknownTrialModeError`；provenance 进版本身份（探索态不可原地转正）；生产侧 `quant_ingest/catalog.py` 提供 `ArtifactCatalog`（枚举/按 provenance 过滤/回收计划/`dry_run` 默认只读）——已发布产物永不进自动回收、探索态超 `exploratory_days` 进计划、pinned 硬拒、缺 `created_at` 保守不删、回收写 `ARTIFACT_RETIRED`。15 条断言（`tests/architecture/test_exploratory_gate_and_catalog.py`，C1–C12 含负向对照）全绿。阶段 4 已实现（2026-12-12，设计稿 §12）：多进程写入数据链的文件锁串行化底座——`quant_ingest/file_lock.py` 提供跨平台 `dir_lock`（`fcntl.flock`/`msvcrt.locking`，`O_CREAT|O_EXCL` 原子创建 + `open('rb')` 只读打开 + `LK_NBLCK` 手动重试，绕开 Windows `LK_LOCK` 的 EDEADLK 与写权限冲突两处缺陷）；三个加锁点——`atomic_replace._commit`（预检+rename 同临界区）、`parquet_source.append_partitioned`（判不存在+写入原子化，`committer.lock()` 进程内可重入）、`artifact_store.write`（write-once 判定原子化）。5 条断言（`tests/architecture/test_multiprocess_write_chain.py`，D1–D5 含确定性负向对照）全绿。A′ 切主链路已实现（2026-12-13，`docs/quant_ingest_convergence_review.md` §9）——物理删除 `artifact_store.py`/`panel_artifact.py`/`catalog.py`（保留服务 fused 写入链的 `manifest_v2`/`atomic_replace`/`file_lock`），生产侧唯一入口 `quant_ingest/fused_panel.py::load_fused_panel` 读窗口内 fused 分区 → 可选 ST/股票池过滤 → Panel，不写盘；窗口必填拒 None（Q35），`fused_fingerprint = sha256(排序((date=*, `_SUCCESS` 本分区 checksum) 列表))` 只覆盖声明窗口并填进 `panel.artifact_id`；重放传 `version_hash`/`builder_version`，不符抛 `DataChangedError`（不发数据变更事件，Q9）；provenance 由 mode 派生（Q39）；重放传 `--expected-filter-fingerprint`（由 drop_st + universe 派生）与本次过滤口径不符即抛 DataChangedError（Q39 闭合）。14 条断言（`tests/core/test_fused_panel.py`，含窗口隔离/每日新增不误报/窗口内改写检出/版本、builder 与过滤口径不符负向对照）全绿 |
| 顶层运行身份 | 已实现（2026-12-13，Q40 第一步）：`core/run_identity.py::RunIdentity` 把"一次顶层运行"提升为一等公民——uuid4 `run_id`（不依赖 Event 的 id/content_hash）+ mode/note + 窗口/数据指纹/builder_version/过滤口径，provenance 由 mode 派生；`enter_research_mode` 按 `scope={"run_id":...}` 幂等去重，一次 full run 三次 kernel 入口只写一条 `RESEARCH_MODE_ENTERED`（此前写三条，`query_latest` 取到的是最后一次 kernel 声明）；`run_full`/`run_min_kernel`/`run_shadow`/`run_ablation` 全链路下传 identity，组合根 `scripts/run_research.py` 创建并打印 run_id；不传 identity 保持旧行为（向后兼容）；mode 混用显式拒绝。13 条可失败断言（`tests/core/test_run_identity.py`，含 4 项负向对照）全绿。`resolve_data_version_hash` 仍是只读 ctx 的纯函数，未改语义；A′ 切主链路已落地：`data_fingerprint` / `artifact_id` / `BACKTESTED.data_version_hash` 同源于窗口内 fused 指纹（Q36/Q39），窗口 / builder_version / drop_st / universe 进同一声明，其中 drop_st/universe 另派生过滤口径指纹参与重放校验（Q39）；payload 仍保留 `artifact_id` 与 `data_fingerprint` 两个同值字段（去重未做，不影响语义） |
| 无消费者留痕清理（Q46） | 已实现（2026-12-13）：物理删除 `quant_ingest/manifest_v2.py`（`RuntimeFingerprint`/`DataManifestV2`/`ManifestBuilderV2`/`compute_version_hash_v2`）；`compute_version_hash` 的流式哈希内联进 `manifest.py`，`parquet_source.py` 四处 v2 调用点清零——`DATA_BATCH_COMMITTED`/`DATA_APPENDED` 不再写 `data_version_hash`/`runtime_fingerprint`，`DATA_LOADED` 与 `get_version_hash` 改用 v1 入口；独立包 `pyproject.toml` 去掉 scipy（唯一消费者已删）。负向对照：两处事件字段不得复活（`test_data_source.py`）、独立包不得重新声明 scipy（架构守卫）。专属测试 `test_manifest_v2.py` 删除，基线 1386 → 1383；生产侧同名不同义随字段移除消解（Q45），研究侧 `BACKTESTED.data_version_hash` 语义不变 |
| 台账未结项清理（Q3/Q12/Q13/Q47） | 已结案（2026-12-13 03:22，无未结项）：Q3 核实 `design_for_review.md` 从未进入 git 历史，评审职能由 `data_research_decoupling_design.md` / `quant_ingest_convergence_review.md` 承接；Q12 裁决 JSONL `EventLog` 不下线、定位旧备份兼容层——`core/__init__.py` 去掉无消费者的顶层再导出，新增静态守卫禁止业务模块 import JSONL 事件源（四个兼容白名单 + 负向对照 + 工厂运行时断言）；Q13 回写 `greenfield_architecture_layers_v2.md`「单写者假设」为已实现的 `BEGIN IMMEDIATE` 多写者回读链尾口径，历史 1122 passed 标注为写作时快照；Q47 厘清 `atomic_replace`/`file_lock` 保留理由——`_SUCCESS` checksum 是 fused 指纹真相源、`dir_lock` 保证历史分区不可变，与已删的 `manifest_v2` 纯留痕本质不同 |
| 断点续跑闭合（Q48/Q49） | 已闭合（2026-12-13 03:53）：Q48 跨进程演练确认 run 级恢复点能重建（resume_from 正确、进度保真、错配 run_id 拒），暴露两缺口；Q49 拍板闭合——`RunCheckpoint.resume(recovered, stages)` 复用原 run_id、从第一个未完成阶段续跑，**不重放已完成阶段、不重复写 RUN_PHASE_STARTED**，写 `RUN_PHASE_RESUMED` 留痕；`run_full` 增 checkpoint 参数、阶段完成落 `RUN_PHASE_COMPLETED`、续跑跳过已完成阶段；组合根标 COLD_START/INGEST + 新增 `--resume-run-id`（探索态不建恢复点）。阶段映射：组合根 COLD_START/INGEST → run_full MINE/GRADE/PROMOTE，REFLECT 留 L7。跨进程实测续跑后每阶段 COMPLETED 恰好 1 条、哈希链完整。新增 7 项断言（含负向对照） |
| effect 级执行日志与只读重建（Q62，Q61 统一模型批次 1） | 已实现（2026-12-13 09:36 用户拍板：effect 级 / 独立 ExecutionState 投影 / LLM 未落盘窗口重做 / 先做 run_min_kernel）：新增 `core/replay/`——`ExecutionState`（从事件流 fold 的投影，实现 Projection 三方法，可直接进现有 Checkpoint 复用 verify+replay_from）+ `ExecutionJournal`（step_key 内容寻址，命中读回校验 output_fp 并落 `EXEC_STEP_REPLAYED`，未命中执行+落 `EXEC_STEP_STARTED`/`EXEC_STEP_SNAPSHOT`，全带 run_id scope）+ `JournalRebuilder`（只读视图，类型层拒 append，结构性零副作用）。`run_min_kernel` 加可选 `journal` 参数：不传零回归（gov/gate 真实对象），传则内核运行段命中快照读回摘要、不重跑内核（读回路径 gov/gate 显式 None）。**两个能力同源**：只读重建=fold 出 state 纯读；断点续跑=从同 state 游标继续。checkpoint 早已存在（v5.8）只是未接线，本批证明 ExecutionState 可进 checkpoint 并对账。17 项断言含负向对照（篡改 fp 拒绝/跨 run 隔离/只读句柄拒绝/数据变更换键），全绿 |
| AutoCheckpoint 自动接线与只读重建加速（Q63） | 已实现（2026-12-13 10:04 用户要求）：`ExecutionJournal` 自持 AutoCheckpoint 并在 `call()` 末尾（state 已 fold 到最新）触发自动落盘/回收——**刻意不走** `event_log.install_auto_checkpoint()`，后者在 append 内部触发会捕获"位点含 SNAPSHOT、state 却缺它"的滞后投影。修正隐藏顺序 bug（断言 `test_auto_checkpoint_captures_triggering_effect` 钉死）。`JournalRebuilder(..., checkpoint_store=...)` 只读地从最新匹配 run_id 的检查点做 verify+replay 增量重建，对账失败/跨 run 一律退化全量 fold，不调会 append 的 `restore_checkpoint()`（结构性零副作用），位点前声明单独 fold 补齐 identity。组合根装配 journal（`--auto-checkpoint-interval` 可调，默认 100_000）、`run_full` 透传 MINE 阶段，不传 journal 零回归。真实合成 full run 实测：自动落检查点、回放 163 vs 全量 172 条、结果完全相等、事件流零追加、链完整。9 项断言（含触发点不漏/漂移退化/跨 run 隔离/失败不阻断/透传），全绿。其余四入口铺开留后续批次 |
| 阶段结果摘要与只读重建（Q52） | 已实现（2026-12-13 08:15 用户授权）：`run_full` 三阶段 `mark_completed` 挂 JSON 可序列化结果摘要（MINE：n_tested/n_admitted/portfolio_sharpe/portfolio_mdd；GRADE：n_total/n_flagged/flag_rate/mean_metric；PROMOTE：final_states/overall_sharpe_mean），随 `RUN_PHASE_COMPLETED` 带 run_id scope 落事件流；`RunRecovery.recover().progress[phase]["result"]` 只读重建即得，不需重跑阶段、也不再靠时间窗猜归属。摘要构造失败（不可序列化/结构错）显式 `RuntimeError` 拒收、不静默丢弃。真实端到端实测：完整 run 三阶段摘要全落盘、scope 精确查 3 条、哈希链 OK；崩在 GRADE 后续跑只推 GRADE/PROMOTE，前序摘要保留。3 项断言（含负向对照）。此前 Q52 的时间窗查法作废，仅留档 |
| 测试基线 | 当前基线：CURRENT_BASELINE: 1599 passed / 5 skipped / 0 failed（5 skip = 1 lightgbm + 4 真机 LLM 门控；Q68 删链 A 与 replay 底座后由 1420 降为 1387，Q79 Effect 记账骨架 +24 升至 1411，Q80 L2/L7 LLM 读回 +10 升至 1421，Q81 N 计数 Effect 拦截 +11 升至 1432，Q82 事件 Effect 唯一索引 +9 升至 1441，Q83 B 类工具 Effect 接线 +14 升至 1455，Q84 三处 replay_context 恢复入口自动注入 +13 升至 1468，Q85 C 类 FSM/skill/记忆 Effect 拦截 +23 升至 1491，下方 Q49/Q52/Q62/Q63 条目为历史累积留档、其代码已删；v6.24 复权推导 14 项 + 分区日期过滤 5 项 + 巨潮 ST 状态机 29 项；v6.24 续 ST 接入 13 项；v6.25 FTShare ST 优先级 1 项 + 会话管理整改 11 项约 15 测试 + 补偿显式声明/并发顺序一致性/checkpoint 主链路 5 项 + 文档基线护栏 5 项 + 检查点级漂移事后检测 5 项 + 治理机制可达性静态扫描 7 项 + 护栏完整性 6 项 + 版本号单一事实源 8 项 + 事件索引 11 项 + 投影可证伪与原子性 6 项 + SQLite 事实源 8 项 + SQLite 等价证明 18 项 + SQLite 方法面/实例探针 2 项 + SQLite 备份/观测 7 项 + 三态语义 12 项 + 实验锚点 8 项 + 四类假 LLM 桩 9 项 + 口径进主键 7 项 + 越权桩约束 6 项 + 未来函数/数据污染桩约束 7 项 + 统计纯函数层独立发包 7 项 + 显式双态门控 15 项 + 运维门面 10 项 + DSL 执行层双态延伸 12 项 + 事件日志白纸化（全局单例与 DI 缝删除、显式注入负向对照）2 项 + 数据接入↔因子研究解耦阶段 1（产物即接口）15 项 + 阶段 2（生产侧迁出 `quant_ingest`，B1–B8 含负向对照）13 项 + 阶段 3（探索态双态门控 + N 计数守卫 + 产物 catalog/回收，C1–C12 含负向对照）15 项 + 阶段 4（多进程写入数据链文件锁，D1–D5 含确定性负向对照）5 项 + 事件名真相源分包 1 项 + 事实源结构收口（prev_id 外键/events_view 视图/派生投影字段补齐/trials 受限写口，含结构层+权限层负向对照）3 项 + 锚点与决策接入真实评分链（grade 落 scores/decisions + N 经 TrialRecorder 落 trials + 跨锚点比较守卫）6 项 + 口径切换一等事件与激活视图（CaliberView + data_version 锚点联动 + CALIBER_VIEW_ACTIVATED 事件）6 项 + 三态下沉中立包与数据/评测路径推广（Panel.get_tri 三态列读取 + 研究入口覆盖度守卫）5 项 + 四类假 LLM 桩 harness 上 Orchestrator 全链路（越权/未来函数/数据污染/分布回归桩端到端约束拦截）5 项 + DuckDB 派生/列式层（只读 ATTACH 投影 scores/events/trials 与 SQLite 直查一致 + 缺依赖显式抛 DuckDBUnavailable）5 项 + run 级生命周期与恢复点（RunPhase 阶段枚举 + RunCheckpoint 恢复点落事件流 + RunRecovery 断点续跑重建，含非法跳阶段/run_id 错配/空 run 负向对照）14 项 + 成本→收益反馈（decide 纯函数判定 + CostBenefitFeedback 归因账 + 反馈不越权负向对照）11 项 + 裁判物理隔离（RefereeVerdict 结构层不含分数 + IsolatedReferee 证据进/判定出 + 子进程屏蔽进化侧符号负向对照）8 项 + 重放可核验数据版本锚点（artifact_id 派生/显式注入优先/裸 Panel 不伪造 + 窗口进 caliber 与 write-once 核验，含 5 项负向对照）9 项 + 顶层 run 身份重构（稳定 run_id/幂等单声明/scope 可查/mode 混用拒绝，含 4 项负向对照）13 项 + A′ 切主链路（窗口内 fused 指纹/每日新增不误报/历史改写检出/版本、builder 与过滤口径不符抛错，含负向对照）14 项 + JSONL 事件源兼容层守卫 1 项（Q12，含负向对照）+ 断点续跑闭合 7 项（Q49：resume 从断点续跑/已完成阶段不重放/重放拒绝/全完成拒绝/stages 子集跳过 REFLECT/run_full 阶段落事件流/续跑跳过已完成阶段/run_id 错配拒绝，含负向对照）+ 阶段结果摘要与只读重建 3 项（Q52：MINE/GRADE/PROMOTE 摘要随 RUN_PHASE_COMPLETED 带 run_id scope 落流且 `RunRecovery.recover().progress` 只读重建/续跑保留前序摘要并落新摘要/摘要不可序列化显式拒绝，含负向对照）+ effect 级执行日志与只读重建 17 项（Q62：journal 首调落快照/命中读回不重做 action/内容寻址键不碰撞/跨 run 隔离/篡改 output_fp 拒绝/不可序列化拒绝/Projection 往返/版本不符拒绝/checkpoint 增量回放+位点漂移拒绝/游标进度 fold/只读零副作用/只读句柄拒绝/rebuild==事件流真相/真实内核续跑不重复 MINIMAL_KERNEL_ROUND/数据变更换键重跑，含负向对照）+ AutoCheckpoint 自动接线与只读加速 9 项（Q63：跨阈值自动落/触发点 effect 不漏/keep 回收/落盘失败不阻断/加速==全量真相/只读零 append/漂移退化全量/跨 run 不借检查点/加速路径 identity 完整/run_full 透传 journal，含负向对照）+ 链 B 生产入口 STUB 真跑 6 项（Q68：12 步 Saga/agent 网络/N 系统派生/显式模式，含 REAL 无密钥拒绝、STUB 夹带 provider 拒绝两负向；同时删链 A 相关约 40 项净减）+ Effect 记账骨架 24 项（Q79：内容寻址键不含步号/provider 与 impl 进键/噪音剔除但 seed 保留/per-run 隔离/严格拒无 scope Effect/重复硬失败/fp 冲突拒绝/补货币读回不重复/补偿栈与进度 fold/只读零 append/投影往返，含负向对照）+ L2/L7 LLM Effect 读回 10 项（Q80：首跑落 _effect 元数据且 fp=请求指纹/RESUME 命中不重调桩不重复计费且写 EFFECT_REPLAYED/READ_ONLY 命中零 append/READ_ONLY 未命中抛停零副作用/provider 变更换键重做留痕/篡改快照指纹拒绝/跨 run 隔离/trace_id 噪音不进键/多 narrative 独立读回，含负向对照）+ N 计数 Effect 拦截 11 项（Q81：首跑把 _effect 并入 TRIAL_RECORDED 同一次 append/RESUME 命中从事件 payload 读回 TrialRecord 不增 N 不重复 append/READ_ONLY 命中零 append/READ_ONLY 未命中抛停/impl_fp 变更换键/跨 run 隔离/mode 进键换键/同 hid 不同阶段仍是不同 Effect 保护 N 语义/无 context 负向对照仍重复计数/键碰撞负向/原子性读回，含负向对照）+ 事件 Effect 唯一索引 9 项（Q82：append 层 primary 同键硬失败+事务回滚/replay 审计事件复用同键允许/无 _effect 事件不受影响/REDO 顶层字段不误抓/命中读回路径不触发/直接 SQL INSERT 撞 DB 索引兜底/partial 索引存在性/不同键与不同 run 共存/骨架 fold 兜底防御，含负向对照）+ B 类工具 Effect 接线 14 项（Q83：首跑原子落 _effect 到 TOOL_COMPLETED/RESUME 命中 EXECUTED_RECORD 读回不重跑 handler/PURE 复用既有重算/UNREPLAYABLE 命中仍拒绝/READ_ONLY 命中零 append/READ_ONLY 未命中抛停零副作用/EFFECT_REPLAYED fold 累加 replay_count 不重复/impl 与依赖与数据快照变更换键/跨 run 不命中/trace_id 噪音不进键/TOOL_INFRA 失败不计 N/无 context 负向对照仍重复执行，含负向对照）；Q87 边界闭合 +15 项（test_boundary_closure 14 + replay_entry 全链零 append 1，含写口 scope 合并负向对照/两处签名静态守卫）；Q59 第二批迁测试再删：44 个测试文件归 `archive/q59_dead_code_tests/`（231 用例归档、69 用例留主套件），删 55 文件/6,344 行，静态守卫 7→8 项，全量 1284/5/0；分层依赖冻结守卫 2 项 +2 升至 1286；Q59 第三批接线 +66 升至 1352；Q89 G1a qstats 目标包落地 +5 拓扑守卫升至 1357；Q89 G1b qpanel 目标包落地 +4 拓扑守卫升至 1361；Q89 G1c qdata 目标包落地 +5 拓扑守卫升至 1366；Q89 G0a qledger 地基（hash+锚点）+4 守卫升至 1370；Q89 G0b qledger 全量地基（event_log/effect/events/记账门面）+3 守卫升至 1373（+1 死代码守卫防漂移守卫 = 1374）；Q89 G4 qharness 门禁 +10 升至 1384；Q90 G5 qops 运维门面落地 +4 拓扑守卫升至 1388；Q90 G3 qverdict 裁判包落地 +4 拓扑守卫升至 1392；Q90 G2 qkernel 成本子包落地 +4 拓扑守卫升至 1396；Q90 G2 qkernel 全量 + G3 qagents 落地 +8 拓扑守卫升至 1400；Q90 G2 收尾 l4_sandbox 迁入 qkernel +4 拓扑守卫升至 1404；Q90 G3 收尾 qorchestrator 控制流包落地 +4 拓扑守卫升至 1408；Q90 G3 invariant 机制归 qverdict +4 拓扑守卫升至 1412；Q91 生产组合根收编到 `qops.composition_root` +4 拓扑守卫升至 1416；Q93 48 脚本级基础设施 +5 升至 1421；Q94 smoke 脚本签名修复 + verify_gvisor 前置断言 +3 守卫升至 1424；Q95 真实数据+真机 LLM 流程 +7 守卫升至 1431；Q96 约束注入 + AST 纠错 + 解析容错 + 评审 A1/C1/C2/D1/D3-1 落地 +19 守卫升至 1450；Q97 G6 清零 + 真机扩展特征修复 +7 守卫升至 1453；Q98 物理删除全部 re-export shim（三 quant_* 包 + quant_swarm 244 shim）+ 测试迁真相源，零回归保持 1453；Q99 quant_swarm 包整体删除（版本→qcommon/skills→src/skills/tests→src/tests）+ 真机 6 角色加载成功，零回归；Q102 CODEGEN_FAILED 可观测细分 +12 守卫升至 1465；Q109 L6 观察锚点 +8 守卫升至 1473；Q110 oos_ic 就绪守卫 + 治理入口接线 +11 守卫升至 1484；Q111 L6 真实 OOS 旁路+治理命令+L7 条数门槛独立入口 +20 守卫升至 1504；5 skip = 1 项可选 lightgbm 未安装（另 1 项随 Q59 归档）+ 4 项真机 LLM 冒烟门控默认跳过，原 REAL_DATA_SMOKE 1 项随链 A test_real_data_smoke.py 删除）） |

## 未实现项与明确不做的事

**尚未完成**

- **Docker 沙箱隔离**（v6.14 已实现代码）：`DockerExecutor` 已从桩实现为真实容器执行，`FactorEvaluator`/主链路已接入隔离求值（`SANDBOX_EXECUTOR_MODE=docker` opt-in），gVisor（runsc）主链路已真机验证（v6.17，容器内 `/proc/version` 4.19.0-gvisor 铁证）+ 批量求值冷启动 N→1（v6.18）。
- LightGBM 为可选依赖，未安装时 2 项测试跳过。
- **多源数据对齐与真实数据接入**（v5.4–v5.12 已就绪）：`MultiSourceAligner`、`FundamentalDataSource`、`FeatureResolver`、`DataLayout`/`IngestPipeline`/`build_panel_artifact`、`WudaoDataSource`、`TencentDataSource`、`BaostockDataSource`、`EastmoneyFlowDataSource`、`FTShareDataSource` 已实现；**6 年真实价量 + 估值/换手/成交额 + 财报 PIT 历史已落盘**，v5.11 补齐 `market_cap`（FTShare 1,673 日）与 703 日长周期资金流，v5.12 把六源 join 端到端接进冷启动并修复稀疏上市组合 NaN（收益聚合 `np.nansum`），全链路（L1 因子生成/统计门/消融/shadow）在真实数据下端到端跑通（12 个 OOS 批次），消融功效目标下调到真实数据可达档位（mde=0.15/power=0.35）。六源 join 后 17 个特征中 15 个可用（`main_flow_intensity` 已解活）。仍未做：`dividend_yield`/`ev_ebitda`/`northbound_net_flow` 三个永久缺字段（前者百度估值仅 5 指标无股息率、中者无接口、后者 2024-08-19 起官方停披露；均保持 NaN 不编造）。A′（2026-12-13）后研究侧主链路入口由 `build_panel_artifact` 换为 `load_fused_panel`（产物层已删，上述历史能力保留在 fused 构建侧）。

**v6.19 已完成的原未实现项**（2026-12-03）

- 悟道 MCP 价量补齐：剩余 10 只已补，全 30 只 × 150 天完整落盘 `wudao_price_v3`（4438 行，returns 100%；取代 v2 的 20 只），修复 `fetch_wudao_price.py` 缺 sys.path 引导 bug。
- 事件流自动检查点触发 + 旧快照回收：`AutoCheckpoint`（interval 阈值惰性触发 + keep 回收）+ `CheckpointStore.prune()`；`EventLog.install_auto_checkpoint()` 可选挂载（默认关闭，不侵入 append 热路径）；修复 `create_checkpoint` 空文件边界 + 自动触发递归。
- Bulkhead / CircuitBreaker 真并发场景：`tests/core/llm/test_concurrency.py` 用 asyncio 真并发验证每 provider 并发上限、全局并发闸、acquire/release 无泄漏、熔断阈值/恢复/重置、完整链路并发一致性。
- 真实 LLM 供应商 L7 进化闭环：`scripts/smoke_l7_real_llm.py` 走真实 DeepSeek/Qwen 跑通 QuarterlyReflector 七步 CoT，3 条合法提案全部通过 schema+白名单+作用域+数字出处校验；修复 `_build_reflection_prompt` 缺 JSON 字段名契约（真实 LLM 暴露，StubLLM 掩盖）；`smoke_connectivity.py` 确认真实 `model` 字段与 usage 形态。
- effectful 工具真实外部源端到端：`tests/core/tool/test_v619_effectful_real.py` 用真实磁盘写盘验证 IDEMPOTENT_KEY / EXECUTED_RECORD / UNREPLAYABLE 三语义 + 写盘失败 TOOL_INFRA 不计 N。
- 跨 provider 评分分段 eval_anchor 重绑接入 L7 断点检验：`NightlyGrader.grade()` 写入 `eval_anchor`，`PromptGate._assert_same_provider_segment()` 在 within-skill 复核前断言 before/after 各自同段，跨段硬拒绝（空锚点历史事件兼容跳过）。

**明确不做（评审列为反模式）**

- 技能市场、技能自动发现、技能自动生成： Skill 由人编写，机器只改 Learnings。
- 涌现式蜂群（动态角色、自组织招募）：与 v5.6 治理基线冲突，若要做需先改治理前提。
- Agent 自行修改契约层与工具白名单。

## 路线 B：全市场日更链路与 30 只脚本清退（v6.26 / Q135，2026-12-22）

- **架构目标与状态**：生产默认读取源为 `fused_all`（Q115，全市场约 5,500 只 × 22 列），不再维护 30 只 `fused` 平行补数链路。原 18:00 的 30 只增量任务与 18:30 的全市场价量任务已合并为单一 `f8dfbce6...`（18:30、ACTIVE），`941a9c94...` 已 PAUSED。
- **核心特性**：`scripts/fetch_incremental.py` 由 30 只增量改造为全市场日更编排（交易日检查 → `run_ths_daily.py` → `fetch_ftshare_all.py --incremental --finalize --verify` → `build_valuation_full.py --incremental` → `build_fused_all.py --incremental --deep-source ftshare_all` → `verify_full_chain()`）；解除 `fetch_ftshare_all.py` 写死 `END_DATE="20261203"`，深度源按缓存最大日期+1 续拉；`build_fused_all.py` 新增 PIT as-of 财务合并（`announce_date <= trade_date` 取最近一期，修复 Q118 遗留 `roe` 全空）；全链路 `append_partitioned` + 新分区覆盖率/空值断言，残缺拒写、旧分区不动。
- **脚本清退**：删除 10 个有全量替代的 30 只脚本（`fetch_ftshare_series.py`、`fetch_tencent_history.py`、`fetch_wudao_price.py`、`fetch_history_series.py`、`fetch_zhitu_fundamental.py`、`build_market_cap.py`、`build_fused_zhitu.py`、`fuse_sources.py`、`unify_fused_hfq.py`、`fetch_12y_history.py`），删除旧测试 `test_build_market_cap.py`，`scripts/` 由 51→41 个，测试基线 `CURRENT_BASELINE: 1599 passed / 5 skipped / 0 failed`。历史章节中提到的 30 只脚本均为当时记录，以本节与 `docs/factor_mining_implementation_plan.md` §70 为准。
- **未实现项**：`financials_full` 自身仍停在 11-13（全市场财报披露日源未日更，PIT as-of 会沿用最近已披露值，不编造）；同花顺 dump T+1 节奏导致当日日更最多拿到 T-1 价量；`market_daily_full`/`fused_full`/`fused_deep` 历史表保留不动。

## 过渡归档清退（Q136，2026-12-22）

- **目录结构变更**：物理删除 `archive/`（Q59 过渡留档 `archive/q59_dead_code_tests/` 40 文件，含 39 个依赖已删 `quant_swarm.*`/`quant_ingest`/`quant_panel` 旧包的测试）。这些用例本就不在 pytest `testpaths` 内，Q98/Q99 删除旧包后已不可运行；守卫 `src/tests/architecture/test_dead_code_guard.py` 相应由「断言归档存在」改为「断言 `archive/` 清零」（先红后绿），测试基线保持不变。

## L2 analyst 并发与只读顺序守卫（Q137，2026-12-22）

- **核心特性**：`MultiAgentNetwork.run()` 以 `ThreadPoolExecutor(max_workers=2)` 并发执行互不依赖的 `analyst_technical` / `analyst_fundamental`（`enable_analyst_parallel=True` 可关闭回退），结果按固定顺序汇总供辩论消费；debate / plan_gate / codegen 保持严格顺序。`_trace_hop` 的 span 登记与 `AGENT_HOP_STARTED/COMPLETED` 写入经 `_hop_order_lock` 串行化，append-only 哈希链与观测页只读投影语义不变。
- **线程/loop 安全**：`RateLimiter` 改为 `threading.BoundedSemaphore` 跨 loop 共享闸、`QuotaManager` 加 `RLock`、`AuditedLLMClient._get_http` per-loop 缓存、`Tracer` 与 `StubLLMClient._counter` 加锁；新增 4 项可失败断言守卫（真并发 Barrier、串行负向对照、链校验/只读 sha256、跨线程 bulkhead、配额原子性）。
- **观测口径**：OTel `agent_hop:*` 的 duration 是同一 hid 的首末事件跨度（Q129 归档 9 个 hop 合计 4411.5s vs run wall 591.2s），不是独占执行耗时；单次可执行耗时以 `llm:*` span 为准（73 次 515.6s，严格串行）。

## 观测页 run_id 切换与代码流程重设计（Q138，2026-12-23）

- **先回答「为什么不支持按 run_id 切换」**：旧版（`scripts/observability_page.py` Q129–Q137）已有 `traceSelect` 下拉，但**只切 Trace 瀑布图**；KPI、Metrics、Logs 全库聚合不随选择变化，下拉标签为「Trace」而非 `Run ID`，也不支持 URL `?run_id=`，因此体感上不支持按 run_id 切换。
- **全局作用域**：投影新增 `runs[]` 索引与 `flow[run_id]` 流程视图；`logs[].stage` 按真实 `saga_step_started/completed/skipped/failed` 的 seq 区间归属。顶部 `Run ID` 选择器驱动 KPI、Saga 步骤、候选因子、LLM 耗时、原始事件全部切换，并同步 `?run_id=`；SSE 刷新保留当前选中 run。
- **按代码流程重设计**：① Saga 12 步骨架（顺序恒等 `src/qorchestrator/orchestrator.py:526-548`，未发生标 `pending`，点击阶段过滤候选与事件）→ ② 候选因子流水线（按真实 hid 聚合叙事/粗筛/analysts/debate/plan/codegen/backtest/referee/gate/promoted 状态，显式标注生命周期跨度≠独占耗时）→ ③ LLM 原子耗时（按角色汇总真实 `llm:*` span，区分 Q137 的 `agent_hop` 跨度口径）→ ④ 可回溯原始事件流（点击 `event_log_ref` 跳转 seq）。
- **只读与兼容**：`traces`/`metrics`/`logs` 与 `qs.otel.view/v1` schema 保持兼容；OTel 只引用不持有、SQLite `mode=ro` + `PRAGMA query_only=ON`、预算剪枝与真失败解耦均不变；新增 2 项可失败断言守卫（多 run 全局切换与代码顺序、原子耗时与预算剪枝负向对照）。

## L1 叙事可观测性三处断口修复（Q139，2026-12-23）

- **代码事实先行**：Q129 归档 `seq62` 叙事要求「买卖价差收缩至历史 10% 分位」，而 `DATA_CONTRACT`(23 字段) + `FEATURE_NAMES`(17 特征) 无 bid/ask/spread/depth 类字段；模型在 codegen 臆造 `bid_ask_spread_quantile`（`seq360-361` AST 拒绝）。`FactChecker.check_data_observability` 虽存在，但只校验已生成表达式且生产路径零调用；三处断口为 ① `narrator.py` 无 system 契约与字段清单、② `narrative_gate.py` 只做非空校验、③ `_l1_proxy_screen` 以 `mechanism_family` 作粗筛 code 且冷启动直接放行。
- **落地（不新增数据字段）**：`Narrative` 增 `observable_fields` 并纳入 `to_dict()/content_hash()` 预承诺锁定；`FactChecker.check_narrative_observability` 以 `EXTENDED_ALLOWED_FIELDS` 单一真相源校验声明字段；`Narrator._call_llm` 注入 `dsl_contract_text()` 到 system 契约并要求 JSON 输出非空 `observable_fields`，`_parse` 拒绝缺声明；`NarrativeGate.commit` 确定性拒绝清单外字段；`_l1_proxy_screen` 前置可观测性兜底 + 用声明字段作去重 code（`PROXY_SCREENED` 记 `code_source`）；`StubLLMClient` 叙事输出同步声明合法字段保持 replay 幂等。
- **边界**：用户自由文本叙事与历史叙事空声明仍兼容；代理化降级（B）与 codegen 失败分类拆分（C）未实施，待另行拍板。

## 维护约定

**设计文档 `docs/factor_mining_implementation_plan.md` 有任何变更时，必须同步更新本 README.md**，至少覆盖：架构目标与状态、核心特性（v5.4–v6.1 新增能力）、版本演进、目录结构、实现状态、未实现项。每批实施完成后一并更新测试基线数字，并在 `.workbuddy/memory/YYYY-MM-DD.md` 留下续接摘要。

**架构决策记录见 `docs/adr/`**：关键架构决策（真相源、裁判隔离、数据源纪律、六条纪律、数据解耦、版本口径）以 ADR 形式沉淀，作为「为什么这么做」的单一真相源。设计文档描述「怎么做」，ADR 描述「为什么」。版本口径由 `docs/version_truth.json` 单一真相源统一（`CURRENT_VERSION:` 标记受 `tests/core/test_version_truth.py` 断言防漂移），测试基线由 `docs/test_baseline.json` 单一真相源统一（`CURRENT_BASELINE:` 标记受 `tests/core/test_doc_baseline.py` 断言防漂移）。

**讨论问题台账见 `docs/discussion_ledger.md`**：设计 / 评审讨论中碰到的每个问题都登记于此，有结论标 `CONCLUDED` 并附出处，无结论标 `TODO`/`PARTIAL` 并写清待决点，防止问题在讨论中丢失。每批收尾时回看：解决的问题回填结论，新碰到的问题追加。

**12 步 Saga 恢复/只读重建设计见 `docs/saga_non_idempotent_actions_design.md`**（Q72/Q73 出稿，`REVIEW` 未实施；Q74–Q77 四项已全部拍板）：逐行核查 12 步的非幂等动作，归为 LLM 调用 / 工具执行 / 外部状态写 / 事件 append 四类，钉内容寻址 Effect 键与双模式同源 fold；明确不改 Saga 线性语义、N 幂等放 Effect 记账层而非 TrialCounter。已拍板：① greenfield 直接建 `effect_key` 唯一索引、无历史库兼容（Q74）；② LLM 请求已发响应未落盘窗口重做+重复计费、不引入 pending 预占（Q75）；③ 注入函数一律 `UNREPLAYABLE`，需可重放改走 ToolContract（Q76）；④ `DuplicateEffectError` 硬失败，非软拒（Q77）。**第 1 步 Effect 记账骨架已实施（Q79）**：`src/quant_swarm/core/effect/`（内容寻址键 + 事件元数据 + `ExecutionState.from_events` 只读投影），24 项断言含负向对照；仍零行为变更，未接 Saga 步骤、唯一索引未建。**第 2 步 A 类 LLM 读回已实施（Q80）**：`core/effect/llm_replay.py` 同源判定 + `AuditedLLMClient` 可选 `replay_context`（默认 None 零行为变更）+ 10 项断言；命中读回不重复计费、RESUME 写 EFFECT_REPLAYED、READ_ONLY 零 append、provider 变更换键重做留痕。落点修正：读回判定在客户端层（L2 调用全汇聚 `complete()`），`_effect.fp` 用请求指纹（resume 可重算）而非响应指纹。**第 3 步 C 类 N 计数拦截已实施（Q81）**：`core/effect/trial_replay.py` 同源判定 + `GovernanceLayer` 可选 `replay_context`（默认 None 零行为变更）+ 11 项断言；命中从 TRIAL_RECORDED 事件 payload 读回 TrialRecord、不增 N 不重复 append，`_effect` 并入同一次 append 保证原子性，READ_ONLY 未命中抛停。落点修正：四处 `record_trial`（orchestrator 4/5/6 + narrator）全经门面，拦截统一放门面层；N 语义不变（不加 hid 去重、同 hid 不同阶段仍是不同 Effect），mode/impl_fp 进键防口径串味。**第 5 步 D 类事件 Effect 唯一索引已实施（Q82）**：`SqliteEventLog` 加表达式 partial 唯一索引 `idx_events_effect_primary`（只索引 primary、replay 审计事件复用同键不冲突）+ append 事务内预检抛 `DuplicateEffectError`（Q77 硬失败）+ 8 项断言；这是全局 D 类防线（不依赖 context）。落点修正：effect_key 走 payload `_effect`（不入 scope）、索引用 `json_extract` 表达式 partial 索引。**第 4 步 B 类工具接线已实施（Q83）**：`core/effect/tool_replay.py` 同源判定 + `ToolExecutor` 可选 `replay_context`（默认 None 零行为变更）+ 14 项断言；首跑 `_effect` 原子并入 TOOL_COMPLETED、RESUME 命中复用既有三选一并写 EFFECT_REPLAYED、READ_ONLY 命中读回固化 output 零 append。落点修正：Saga 主链并不调用 ToolExecutor（L4 走 `sandbox.executor`、唯一调用点 `runtime_engine.py` 已弃用），原稿"`_l4` 接 `_replay()`"基于错误假设，故改接组件层可选 context、三选一语义本体完整复用。**恢复入口自动注入已实施（Q84）**：`core/effect/recovery.py` 的 `ReplayContexts` 一次 fold 出 `ExecutionState`，llm/trial/tool 三处 context 共享同一 state/run_id/mode（杜绝三份真相）；`run_agent_cycle.py` 新增 `--replay-mode {off,RESUME,READ_ONLY}`（默认 off 零行为变更）+ `--resume-run-id` 复用原 run_id，非 off 时自动装配注入（LLM→build_llm、trial/llm→Orchestrator 惰性组件、tool 随聚合挂载）；READ_ONLY 无源 run 显式拒绝。首跑写 `_effect`、同 run_id 恢复命中读回（e2e 实测 131 项命中、LLM/trial 事件零新增、llm_call_redo=0），+13 项断言（test_replay_contexts 9 + test_replay_entry 4）。恢复命中后 `get_trial_n()=0` 是读回不重复记账的预期（FDR 分母以事件流为准）。`第 5 步 C 类 FSM/记忆` 已由 **Q85** 实施：`core/effect/state_replay.py` 通用判定层（命中即跳过、C 类无读回值）+ 三组件可选 `replay_context`（`FactorLifecycleManager` FSM 键=fid+to_state、无 rebuild 命中保留内存推进只抑制 append；`SkillStore` SKILL_OP 三态写口；`SessionManager` MEMORY_OP 三层记忆）+ `ReplayContexts.state_write_context` 共享 state + Orchestrator 下传，+23 项断言（test_state_write_replay 10 + test_state_write_wiring 13）。e2e 两处纠偏：记忆键不用 item 内容哈希（统计值变→永不命中）、session_id 不进键（chain-B 恢复每轮新建随机 session_id），改用 run 级稳定身份；最终 e2e 首跑 95 LLM+36 trial+3 memory effect、同 run 恢复命中 134 项、三类事件零新增。`FACTOR_WEIGHT_UPDATED`/`commit_grading`/编排层 SHADOW_STARTED 等不在范围。

## 许可

MIT（见 `pyproject.toml`）。
