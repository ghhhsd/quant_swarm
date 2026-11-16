# 量化科研多 Agent 自主进化系统 (v5.2)

全自动、具备自我进化与免疫机制的量化因子挖掘与策略迭代系统。
通过 LLM 模拟对冲基金科研团队，实现完整的"假设 → 校验 → 编码 → 回测 → 演化 → 门控 → 验收 → 沉淀 → Agent 自进化"闭环。

## 目录

- [核心特性](#核心特性)
- [v5.2 相对 v5.1 的修正](#v52-相对-v51-的修正)
- [五个架构目标](#五个架构目标)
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

## v5.2 相对 v5.1 的修正

v5.2 补齐 v5.1 的六处实伤：

1. **出处表单列 ResearchPolicy 为"本项目自研概念"**（诚实性）
2. **`two_phase_commit.py` → `atomic_replace.py`，`TwoPhaseCommitter` → `AtomicFileCommitter`**（错标签=bug）
3. **AuditedLLMClient 真正接入 L2 主链路**（落地质量）
4. **五个目标状态列把"进化"单拎出来标 ⚠️**（状态诚实）
5. **版本演进表补"v4.2 设计、v5.1 实现"**（血统自洽）
6. **tracer 显式声明"只引用不持有"，权威源在 event_log**（OTel 红线）

## 五个架构目标

| 目标 | 核心组件 | 状态 |
|---|---|---|
| **蜂群式 Agent 协同** | Orchestrator + Saga + Bulkhead + CircuitBreaker | ✅ 骨架实现，⚠️ 真并发未跑 |
| **Agent 自主进化** | L7 夜间评分 + 季度反思 + 提示词门控 | ⚠️ **待实现**（设计规格完整，代码未写） |
| **Session 记忆协同** | SessionManager + 三层记忆 + Context Window | ✅ 骨架实现 |
| **Skill 驱动研究闭环** | SkillRegistry + SkillExecutor + ToolRegistry | ✅ 骨架实现 |
| **持久化因子记忆** | FactorMemory（事件流投影） | ✅ 骨架实现 |
| **血统可追踪因子进化** | LineageGraph（networkx）+ RequestFingerprint + 快照 | ✅ 骨架实现，⚠️ 血统链尚未贯通 L2→L7 |

**v5.2 修正**：把"协同"与"进化"拆开标注，不再拿"协同骨架 ✅"冒充"协同进化 ✅"。

## 概念出处

| 概念 | 出处 | 本项目用法 |
|---|---|---|
| **Skill** | Agent Skills 开放标准（Linux Foundation AAIF） | 行为规范 `skills/<name>/SKILL.md` |
| **Tool** | MCP 规范 / OpenAI Function Calling | 可执行动作 `ToolContract` |
| **Event Sourcing / CQRS** | Martin Fowler / Greg Young | 事件流写、投影读 |
| **Atomic File Replacement** | POSIX `rename(2)` 原子语义 | Parquet 写入原子性（**不叫 2PC**） |
| **Compensating Event** | 事件溯源模式 | 失败后追加补偿事件（**不叫"回滚"**） |
| **Circuit Breaker / Bulkhead** | Michael Nygard《Release It!》 | LLM 熔断 / Agent 级资源隔离 |
| **OpenTelemetry** | CNCF 标准 | 可观测性（**sampled、ephemeral、observability-tier**） |
| **W3C Trace Context** | W3C 标准 | `trace_id` / `span_id` 传播 |
| **ResearchPolicy** | **本项目自研概念**（三方对话中形成，不对应任何现成标准；QuantaAlpha / CogAlpha 中无此抽象） | 确定性方向打分（policy of the policy） |

**v5.2 修正**：ResearchPolicy 单列"本项目自研概念"，不再塞进"无新造概念"的伞下。

## 版本演进

| 版本 | 核心变更 | 文献依据 |
|---|---|---|
| **v1.0** | 初始架构：L0–L6 + 多 Agent | TradingAgents, AlphaAgent, PhyloEvolve |
| **v2.0** | 加不变核心 + 冻结阈值 + 全局配置 | Governed Self-Evolution |
| **v3.0** | 加候选层 + 组合 PnL 前置 + 快慢双环 + 事件溯源 | 第三方第一轮批评 |
| **v3.1** | Candidate Tier + shadow mode + 消融功效预算 + 去重阈值冻结 | 第三方第二轮批评 |
| **v3.2** | 加 L7 Agent 自进化 + 拆 L1 为叙事门/因子门 | Steward (arXiv:2610.30557) |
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

**v5.2 修正**：v4.2 行补"设计"，v5.1 行补"实现"，不再同一件事占两个版本且不标注设计/实现关系。

## 快速开始

### 安装

```bash
git clone <repo-url>
cd quant_swarm
uv sync --extra dev