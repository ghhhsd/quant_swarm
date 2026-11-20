# 量化科研多 Agent 自主进化系统 (v5.3)

全自动、具备自我进化与免疫机制的量化因子挖掘与策略迭代系统。
通过 LLM 模拟对冲基金科研团队，实现完整的"假设 → 校验 → 编码 → 回测 → 演化 → 门控 → 验收 → 沉淀 → Agent 自进化"闭环。

## 目录

- [核心特性](#核心特性)
- [v5.3 相对 v5.2 的修正](#v53-相对-v52-的修正)
- [五个架构目标](#五个架构目标)
- [概念出处](#概念出处)
- [版本演进](#版本演进)
- [快速开始](#快速开始)
- [目录结构](#目录结构)
- [存储层三层职责](#存储层三层职责)
- [核心纪律](#核心纪律)
- [使用方式](#使用方式)
- [运行测试](#运行测试)
- [文档](#文档)
- [实现状态](#实现状态)
- [未实现项与 TODO](#未实现项与-todo)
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

- **边际增益 NW+FDR**：Newey-West + BH-FDR 统计检验。
- **子集级有效秩**：pairwise 相关性 + 协方差矩阵有效秩。
- **共拥挤拒绝**：因子级共拥挤升为入库侧拒绝理由。
- **族体系开放化**：族类别与配额可配置扩展。

### 候选层（shadow mode）

| 层 | 作用 | 预期效应量 |
|---|---|---|
| **C1.5 新颖性门** | 去重检索 + 机制模板开放集 + 异质假设注入 | 小（mde=0.05） |
| **C3+ 持仓拥挤度** | 内部持仓重叠 + 外部拥挤代理 + 因子级共拥挤 | 中（mde=0.08） |
| **C5.5 实盘经济性** | 三档成本后 Sharpe + 容量档位 + 衰减监控 | 大（mde=0.15） |
| **C6 慢环** | 前向验证 + 双向盲样 + 审批协议 | 中（mde=0.10） |
| **C7 ML 合成** | LightGBM 非线性合成 | 待验证 |
| **L7 Agent 自进化** | 夜间评分 + 季度反思 + 确定性门控 | 待验证 |

## v5.3 相对 v5.2 的修正

v5.3 补齐 v5.2 遗留的四处实伤，并新增三项落地：

### 修正（延续 v5.2 未完成项）

1. **L7 Agent 自进化骨架落地**：`main_tier/l7_agent_evolution/` 从"设计规格完整、代码未写"改为"骨架实现"——夜间评分、季度反思、确定性门控、共享记忆四个组件的最小可运行版本。
2. **血统链贯通 L2 → L7**：`LineageGraph` 从"骨架实现，血统链尚未贯通"改为"L2 → L3 → L6 → L7 贯通"——`agent_trace` 事件、`skill_call` 事件、`factor_state_transition` 事件统一进 `LineageGraph`。
3. **tracer 显式声明"只引用不持有"**：`core/observability/tracer.py` 文档明确标注——tracer 只持有 `span_id` 引用，权威源在 `event_log`；OTel 红线：observability 数据是 sampled、ephemeral、observability-tier，不进事实层。
4. **AuditedLLMClient 真正接入 L2 主链路**：`main_tier/l2_agents/base_agent.py` 的 `_call_llm` 从"直接调 LLMClient"改为"调 AuditedLLMClient"，请求指纹 + 快照 + 限流全部生效。

### 新增（v5.3 首次落地）

5. **`core/skill/loader.py` 支持 Progressive Disclosure**：Skill 加载从"一次性读全量正文"改为"启动时仅读 name + description，正文按需加载"——对齐 Agent Skills 开放标准的加载模式。
6. **`core/tool/registry.py` 加 Tool 版本管理**：ToolContract 新增 `version` 字段，ToolRegistry 支持按 semver 查询，Skill 的 `required_tools` 可声明版本约束（如 `dsl_generation@>=1.0.0`）。
7. **`core/llm/throttler.py` 加优先级队列**：从"单一令牌桶"改为"按 Priority 分级的令牌桶"——Supervisor / VaG 门控请求优先于普通探索请求。

## 五个架构目标

| 目标 | 核心组件 | 状态 |
|---|---|---|
| **蜂群式 Agent 协同** | Orchestrator + Saga + Bulkhead + CircuitBreaker | ✅ 骨架实现，⚠️ 真并发未跑 |
| **Agent 自主进化** | L7 夜间评分 + 季度反思 + 提示词门控 | ✅ 骨架实现（v5.3 落地），⚠️ 真实 LLM 下未验证 |
| **Session 记忆协同** | SessionManager + 三层记忆 + Context Window | ✅ 骨架实现 |
| **Skill 驱动研究闭环** | SkillRegistry + SkillExecutor + ToolRegistry + Progressive Disclosure | ✅ 骨架实现（v5.3 加 Progressive Disclosure） |
| **持久化因子记忆** | FactorMemory（事件流投影） | ✅ 骨架实现 |
| **血统可追踪因子进化** | LineageGraph（networkx）+ RequestFingerprint + 快照 | ✅ L2 → L7 贯通（v5.3） |

**v5.3 修正**：L7 从"待实现"改为"骨架实现"；血统链从"尚未贯通"改为"L2 → L7 贯通"。

## 概念出处

| 概念 | 出处 | 本项目用法 |
|---|---|---|
| **Skill** | Agent Skills 开放标准（Linux Foundation AAIF） | 行为规范 `skills/<name>/SKILL.md` |
| **Tool** | MCP 规范 / OpenAI Function Calling | 可执行动作 `ToolContract` |
| **Event Sourcing / CQRS** | Martin Fowler / Greg Young | 事件流写、投影读 |
| **Atomic File Replacement** | POSIX `rename(2)` 原子语义 | Parquet 写入原子性（**不叫 2PC**） |
| **Compensating Event** | 事件溯源模式 | 失败后追加补偿事件（**不叫"回滚"**） |
| **Circuit Breaker / Bulkhead** | Michael Nygard《Release It!》 | LLM 熔断 / Agent 级资源隔离 |
| **OpenTelemetry** | CNCF 标准 | 可观测性（**sampled、ephemeral、observability-tier**；权威源在 `event_log`） |
| **W3C Trace Context** | W3C 标准 | `trace_id` / `span_id` 传播 |
| **Progressive Disclosure** | Agent Skills 开放标准 | Skill 元数据常驻、正文按需加载 |
| **ResearchPolicy** | **本项目自研概念**（三方对话中形成，不对应任何现成标准；QuantaAlpha / CogAlpha 中无此抽象） | 确定性方向打分（policy of the policy） |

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
| **v5.1** | N 口径实现（v4.2 设计、v5.1 实现）+ ResearchPolicy 实现（v4.2 设计、v5.1 实现）+ Tool/Skill/Session/Memory/Lineage/LLM 补全 | 三方共识修正表 |
| **v5.2** | 补齐 v5.1 六处实伤：ResearchPolicy 出处单列、AtomicFileCommitter 改名、AuditedLLMClient 接入 L2、目标状态拆"协同/进化"、版本演进补注、tracer 只引用不持有 | 第三方 v5.1 评审 |
| **v5.3** | L7 骨架落地 + 血统链 L2→L7 贯通 + Progressive Disclosure + Tool 版本管理 + 优先级队列 | 第三方 v5.2 评审 |

## 快速开始

### 安装

```bash
git clone <repo-url>
cd quant_swarm

# 用 uv 安装（推荐）
uv sync --extra dev

# 可选：ML 合成依赖
uv sync --extra ml
```

## 存储层三层职责

quant_swarm/
├── README.md                      本文件
├── pyproject.toml                 依赖 + 测试配置 + CLI 入口
├── events_dir/                    事件流目录（v4.0 分段）
│
├── src/quant_swarm/
│   ├── __init__.py
│   │
│   ├── core/                      基础设施
│   │   ├── config.py              不变核心 + 冻结阈值 + 全局配置 + 族体系
│   │   ├── event_log/             不可变事件日志（分段 + 链头）
│   │   ├── storage/               存储层协议
│   │   │   ├── tier_contract.py   三层职责定义
│   │   │   ├── atomic_replace.py  原子文件替换（v5.2 改名，不叫 2PC）
│   │   │   ├── manifest_v2.py     manifest（含 runtime_fingerprint）
│   │   │   ├── segment_log.py     事件流分段 + 链头
│   │   │   ├── retention.py       保留策略
│   │   │   ├── holdout_isolation.py holdout 物理隔离
│   │   │   ├── backup.py          备份与恢复
│   │   │   └── observability.py   存储 SLO
│   │   ├── invariant/             不变核心访问
│   │   ├── threshold_commit.py    冻结阈值 commit
│   │   ├── data/                  数据契约 + 合成数据 + 真实接口桩
│   │   │   ├── contract.py
│   │   │   ├── synthetic.py
│   │   │   ├── source.py
│   │   │   ├── parquet_source.py  Parquet 数据源
│   │   │   ├── manifest.py        manifest
│   │   │   ├── dtype_contract.py  dtype 代码强制
│   │   │   └── index_manager.py   MultiIndex 标准化
│   │   ├── features/              特征工程层
│   │   │   ├── library.py         特征库（9 个硬编码）
│   │   │   ├── builder.py         特征构造器
│   │   │   ├── cache.py           增量缓存
│   │   │   └── registry.py        特征注册表
│   │   ├── dsl/                   受限 DSL（AST + 语义 + 契约）
│   │   ├── executor/              受限执行（子进程/Docker）
│   │   ├── cost/                  成本模型 + 情景敏感性 + 容量曲线
│   │   ├── backtest/              向量化回测
│   │   ├── stats/                 统计工具
│   │   │   ├── trial_counter.py   N 口径（按"被统计结果筛过"）
│   │   │   ├── deflated_sharpe.py DSR
│   │   │   ├── bh_fdr.py          BH-FDR
│   │   │   └── pvalue.py          p 值
│   │   ├── research/              确定性 ResearchPolicy（本项目自研概念）
│   │   │   └── research_policy.py
│   │   ├── tool/                  Tool 层（MCP 对齐）
│   │   │   ├── contract.py        ToolContract（v5.3 加 version）
│   │   │   ├── registry.py        ToolRegistry（v5.3 支持 semver）
│   │   │   └── executor.py        ToolExecutor
│   │   ├── skill/                 Skill 系统（对齐 Agent Skills）
│   │   │   ├── schema.py
│   │   │   ├── parser.py
│   │   │   ├── validator.py
│   │   │   ├── registry.py
│   │   │   ├── loader.py          v5.3 支持 Progressive Disclosure
│   │   │   └── executor.py        SkillExecutor
│   │   ├── session/               Session 层
│   │   │   ├── schema.py
│   │   │   ├── manager.py         SessionManager（三层记忆）
│   │   │   └── projection.py      投影重建
│   │   ├── memory/                因子记忆
│   │   │   └── factor_memory.py   事件流投影
│   │   ├── lineage/               跨层血统
│   │   │   └── lineage_graph.py   networkx 实现（v5.3 L2→L7 贯通）
│   │   ├── llm/                   AuditedLLMClient
│   │   │   ├── fingerprint.py
│   │   │   ├── snapshot_store.py
│   │   │   ├── defensive_parser.py
│   │   │   ├── throttler.py       v5.3 加优先级队列
│   │   │   └── audited_client.py
│   │   ├── observability/         可观测性
│   │   │   └── tracer.py          只引用不持有，权威源在 event_log
│   │   ├── execution/             实盘执行
│   │   │   └── broker_adapter.py
│   │   └── portfolio/             组合层（主干，最终指标）
│   │
│   ├── main_tier/                 主干层
│   │   ├── l0_governance/
│   │   ├── l1_favor/              FaVOR（叙事门 + 因子门）
│   │   ├── l2_agents/             多 Agent 协作
│   │   │   └── base_agent.py      v5.3 接入 AuditedLLMClient
│   │   ├── l3_evolution/          进化发育树
│   │   ├── l4_sandbox/            沙箱
│   │   ├── l5_vag/                预提交门控
│   │   ├── l6_skillstore/         技能库
│   │   └── l7_agent_evolution/    Agent 自进化（v5.3 骨架落地）
│   │       ├── nightly_grader.py
│   │       ├── quarterly_reflector.py
│   │       ├── prompt_gate.py
│   │       ├── prompt_store.py
│   │       └── shared_memory.py
│   │
│   ├── candidate_tier/            候选层（shadow mode）
│   │   ├── c1_5_novelty/
│   │   ├── c3_plus_crowding/
│   │   ├── c5_5_economic/
│   │   ├── c6_slow_loop/
│   │   └── c7_ml_synthesis/
│   │
│   ├── ablation/                  横切层：消融与可证伪基准
│   │
│   └── orchestration/             主流程编排
│       ├── run_min_kernel.py
│       ├── run_single_round.py
│       ├── run_shadow.py
│       ├── run_ablation.py
│       ├── run_full.py
│       └── orchestrator.py        Saga + CircuitBreaker + Bulkhead
│
├── skills/                        Skill 目录
│   ├── analyst-technical/SKILL.md
│   ├── analyst-fundamental/SKILL.md
│   ├── debate-bull/SKILL.md
│   ├── debate-bear/SKILL.md
│   ├── codegen/SKILL.md
│   └── validator/SKILL.md
│
├── docs/                          文档
│   ├── architecture.md
│   ├── data_contract.md
│   ├── dsl_reference.md
│   ├── glossary.md
│   ├── success_criteria.md
│   ├── harness_engineering.md
│   └── storage_protocol.md
│
├── scripts/                       脚本
│   ├── verify_chain.py
│   ├── export_report.py
│   ├── calibrate_capacity.py
│   └── migrate_csv_to_parquet.py
│
└── tests/                         测试
    ├── conftest.py
    ├── core/
    │   ├── stats/test_trial_counter_v2.py
    │   ├── research/test_research_policy.py
    │   ├── tool/test_tool_registry.py
    │   ├── skill/test_skill_executor.py
    │   ├── session/test_session_manager.py
    │   ├── memory/test_factor_memory.py
    │   ├── lineage/test_lineage_graph.py
    │   ├── llm/test_audited_client.py
    │   ├── observability/test_tracer.py
    │   └── execution/test_broker_adapter.py
    ├── main_tier/
    │   └── l7_agent_evolution/test_l7.py        【v5.3 新增】
    ├── candidate_tier/
    ├── ablation/
    └── orchestration/test_orchestrator.py