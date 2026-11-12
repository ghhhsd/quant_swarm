# 量化科研多 Agent 自主进化系统 (v3.5)

全自动、具备自我进化与免疫机制的量化因子挖掘与策略迭代系统。
通过 LLM 模拟对冲基金科研团队，实现完整的"假设 → 校验 → 编码 → 回测 → 演化 → 门控 → 验收 → 沉淀 → Agent 自进化"闭环。

## 目录

- [核心特性](#核心特性)
- [v3.5 新增](#v35-新增)
- [快速开始](#快速开始)
- [目录结构](#目录结构)
- [核心纪律](#核心纪律)
- [使用方式](#使用方式)
- [运行测试](#运行测试)
- [文档](#文档)
- [实现状态](#实现状态)
- [未实现项](#未实现项)
- [版本演进](#版本演进)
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

### 候选层（shadow mode）

| 层 | 作用 | 预期效应量 |
|---|---|---|
| **C1.5 新颖性门** | 去重检索 + 机制模板开放集 + 异质假设注入 | 小（mde=0.05） |
| **C3+ 持仓拥挤度** | 内部持仓重叠（约束）+ 外部拥挤代理（只观测）+ 因子级拥挤代理 | 中（mde=0.08） |
| **C5.5 实盘经济性** | 三档成本后 Sharpe + 容量档位 + 衰减监控 | 大（mde=0.15） |
| **C6 慢环** | 前向验证 + 双向盲样 + 审批协议 | 中（mde=0.10） |
| **L7 Agent 自进化** | 夜间评分 + 季度反思 + 确定性门控 | 待验证 |

**纪律**：候选层产出不进主干决策链，只进消融比较。经消融强证据 + 正增益才晋升主干。

## v3.5 新增

### 1. 特征工程层（`core/features/`）

**问题**：LLM 能生成的因子被限制在六个原始字段的简单组合内，无法表达偏度切换、OIB 背离、VWAP 偏离等有实证支撑的因子。

**方案**：
- `FEATURE_LIBRARY` 硬编码 9 个特征：skewness_20/60、kurtosis_20、vwap_deviation_20、oib_proxy、amihud、turnover_acceleration、ema_20/60。
- 特征构造是确定性的，不经 LLM。LLM 只能"选择"和"组合"特征，不能"发明"特征。
- 特征名可像字段一样被 DSL 引用（`EXTENDED_ALLOWED_FIELDS`）。
- 扩展特征走 `FeatureRegistry.register()`，写入不可变日志，需人工审批。

### 2. 分层回测（`main_tier/l5_vag/layered_backtest.py`）

**问题**：统计显著 ≠ 经济学有效。一个因子可能 DSR 通过，但分层回测显示"只有第一组有效"，是极端值驱动的伪因子。

**方案**：
- 按因子值分 5 组，检查：多空收益单调性（Spearman > 0.6）、top/bottom 组 t 统计量（Newey-West）、因子衰减（IC 首尾比 > 0.4）。
- 失败归为 `GATE_REJECTED`，`failure_stage="layered_backtest"`，回灌负样本库。
- 插在 L5 的统计检查之后、边际增益之前。

### 3. 组合约束（`core/portfolio/constraints.py`）

**问题**：组合可能集中在少数股票，或换手率过高导致成本侵蚀收益。

**方案**：
- `PortfolioConfig` 新增 `max_single_position`（默认 5%）、`max_turnover_per_rebalance`（默认 30%）、`constraint_iterations`（默认 10）。
- `PortfolioConstrainer` 用"裁剪+归一化"迭代，不引入 cvxpy。
- 换手上限按比例缩放，重新归一化。

### 4. 因子级拥挤代理（`candidate_tier/c3_plus_crowding/external_proxy.py`）

**问题**：C3+ 只度量"内部持仓重叠"和"市场级外部拥挤"，不度量"这个因子是否拥挤"。

**方案**：
- `_factor_crowding_proxy`：相关性上升（近期 vs 长期）+ 回撤聚集（该因子与多个其他因子同时回撤）。
- 只观测，不参与 flagged 判定（与外部代理分层原则一致）。

### 5. Harness 工程升级（v3.4 遗留）

- **运行时引擎**：`RuntimeEngine` 把 L2 从"串行流水线"改为"循环"（思考 → 工具 → 治理 → 记忆）。
- **工具层**：`ToolLayer` 注册、权限、参数验证、执行隔离。
- **输出治理**：`OutputGovernor` 在循环内拦截格式错误，重试。
- **三层记忆**：`SharedMemory` 按 Agent 角色分层加载。

## 快速开始

### 安装

```bash
# 克隆仓库
git clone <repo-url>
cd quant_swarm

# 用 uv 安装（推荐）
uv sync --extra dev

# 或 pip
pip install -e ".[dev]"
```

要求：Python >= 3.10，核心依赖 `polars` / `numpy` / `scipy`。

### 跑完整流程

```bash
python -m quant_swarm.orchestration.run_full
```

### 跑单轮（含 v3.5 特征 + 分层回测）

```bash
python -m quant_swarm.orchestration.run_single_round
```

输出示例：

```
=== 单轮结果: h_12345 ===
成功: True
阶段: l3_admitted
表达式: ts_mean(skewness_20, 20) - ts_mean(returns, 60)
净 Sharpe (stress_100): 0.41
门控: 通过
  分层回测: 单调性=0.72, top_t=2.31, bottom_t=-1.82, 衰减比=0.61
入池: sharpe=0.41, gain=0.08
耗时: 2.34s
```

### 分阶段运行

```bash
python -m quant_swarm.orchestration.run_min_kernel  # 最小内核
python -m quant_swarm.orchestration.run_shadow      # 候选层 shadow
python -m quant_swarm.orchestration.run_ablation    # 消融
```

## 目录结构

```
quant_swarm/
├── README.md                      本文件
├── pyproject.toml                 依赖 + 测试配置 + CLI 入口
├── events.jsonl                   事件流（运行期生成）
│
├── src/quant_swarm/
│   ├── __init__.py
│   │
│   ├── core/                      基础设施
│   │   ├── config.py              不变核心 + 冻结阈值 + 全局配置 + 可演化提示词注册表
│   │   ├── event_log/             不可变事件日志（哈希链 + 并发安全）
│   │   ├── invariant/             不变核心访问（递归哈希 + diff）
│   │   ├── threshold_commit.py    冻结阈值 commit（推导依据 + 二次拒绝）
│   │   ├── data/                  数据契约 + 合成数据 + 真实接口桩
│   │   ├── features/              【v3.5 新增】特征工程层
│   │   │   ├── library.py         特征库（硬编码白名单）
│   │   │   ├── builder.py         特征构造器（确定性）
│   │   │   └── registry.py        特征注册表（人工审批扩展）
│   │   ├── dsl/                   受限 DSL（AST + 语义 + 契约三层）
│   │   ├── executor/              受限执行（子进程/Docker）
│   │   ├── cost/                  成本模型 + 情景敏感性 + 容量曲线
│   │   ├── backtest/              向量化回测（面板预计算 + 批量）
│   │   ├── stats/                 DSR + BH-FDR + 搜索批次 N + Newey-West
│   │   └── portfolio/             ★ 组合层（主干，最终指标）
│   │       ├── config.py          组合配置（含 v3.5 约束字段）
│   │       ├── weighting.py       加权规则
│   │       ├── turnover.py        换手分解
│   │       ├── constraints.py     【v3.5 新增】组合约束优化
│   │       └── portfolio_builder.py 组合构建
│   │
│   ├── main_tier/                 主干层
│   │   ├── l0_governance/         治理与预算控制
│   │   ├── l1_favor/              FaVOR 逻辑校验（拆门）
│   │   │   ├── narrative_gate.py  叙事门（不依赖 code）
│   │   │   ├── factor_gate.py     因子门（依赖 code）
│   │   │   ├── narrative.py       叙事结构 + 哈希预承诺
│   │   │   ├── facts.py           非 LLM 事实校验
│   │   │   ├── validator.py       异构 LLM 校验器
│   │   │   ├── consistency.py     叙事-结果一致性
│   │   │   └── failure.py         五类 Failure Trace
│   │   ├── l2_agents/             多 Agent 协作
│   │   │   ├── network.py         编排
│   │   │   ├── analyst.py         技术/基本面分析师
│   │   │   ├── debate.py          多空辩论
│   │   │   ├── codegen.py         策略研究员编码
│   │   │   ├── plan_gate.py       【v3.4】计划门
│   │   │   ├── runtime_engine.py  【v3.4】运行时引擎
│   │   │   ├── tool_layer.py      【v3.4】工具层
│   │   │   ├── output_governor.py 【v3.4】输出治理
│   │   │   ├── agent_registry.py  【v3.3】Agent 注册表
│   │   │   ├── base_agent.py      Agent 基类
│   │   │   ├── llm_client.py      LLM 抽象
│   │   │   └── schema.py          JSON Schema
│   │   ├── l3_evolution/          进化发育树与精英池
│   │   ├── l4_sandbox/            安全执行与沙箱门面
│   │   ├── l5_vag/                预提交门控 VaG
│   │   │   ├── gate.py            三道检查（统计 + 分层回测 + 边际 + 叙事）
│   │   │   ├── layered_backtest.py 【v3.5 新增】分层回测
│   │   │   ├── statistical.py     统计检查
│   │   │   ├── marginal.py        边际增益
│   │   │   ├── consistency.py     叙事一致性
│   │   │   └── result.py          GateDecision（含 v3.5 layered_backtest 字段）
│   │   ├── l6_skillstore/         技能沉淀与独立验收
│   │   └── l7_agent_evolution/    【v3.2】Agent 自进化
│   │       ├── nightly_grader.py  夜间评分
│   │       ├── quarterly_reflector.py 季度反思
│   │       ├── prompt_gate.py     确定性门控
│   │       ├── prompt_store.py    提示词存储
│   │       └── shared_memory.py   三层共享记忆
│   │
│   ├── candidate_tier/            候选层（shadow mode）
│   │   ├── c1_5_novelty/          假设新颖性门
│   │   ├── c3_plus_crowding/      持仓拥挤度约束
│   │   │   └── external_proxy.py  【v3.5】加因子级拥挤代理
│   │   ├── c5_5_economic/         实盘经济性门控
│   │   └── c6_slow_loop/          慢环 + 盲样抽检
│   │
│   ├── ablation/                  横切层：消融与可证伪基准
│   │   ├── efficacy_budget.py     功效预算（mde_derivation 必填）
│   │   ├── power_analysis.py      实际功效计算
│   │   ├── regime_split.py        分市场状态切分
│   │   ├── layer_switch.py        开/关定义
│   │   ├── layer_state.py         层状态持久化
│   │   ├── promotion.py           晋升/降级协议（含僵尸层淘汰）
│   │   ├── comparator.py          开/关比较器（分层判据）
│   │   ├── minimal_kernel.py      最小可证伪内核
│   │   ├── falsifiable_baseline.py 可证伪基准
│   │   └── orchestrator.py        消融编排器
│   │
│   └── orchestration/             主流程编排
│       ├── run_min_kernel.py
│       ├── run_single_round.py    【v3.5】集成特征 + 分层回测
│       ├── run_shadow.py
│       ├── run_ablation.py
│       └── run_full.py
│
├── docs/                          文档
│   ├── architecture.md            架构总览 + 实现映射
│   ├── data_contract.md           数据契约参考
│   ├── dsl_reference.md           DSL 函数参考（含特征）
│   ├── glossary.md                术语表
│   ├── success_criteria.md        项目级成功判据
│   └── harness_engineering.md     Harness 工程指南映射
│
├── scripts/                       脚本
│   ├── verify_chain.py            校验事件链完整性
│   ├── export_report.py           导出消融报告
│   └── calibrate_capacity.py      标定容量曲线参数
│
└── tests/                         测试
    ├── conftest.py                共享 fixture
    ├── core/                      基础设施测试
    │   ├── test_features.py       【v3.5 新增】
    │   ├── test_portfolio_constraints.py 【v3.5 新增】
    │   └── ...
    ├── main_tier/
    │   ├── test_layered_backtest.py 【v3.5 新增】
    │   └── ...
    ├── candidate_tier/
    │   ├── test_crowding_proxy.py 【v3.5 新增】
    │   └── ...
    ├── ablation/
    └── integration/
```

## 核心纪律

| 纪律 | 落点 | 说明 |
|---|---|---|
| 不变核心只读 | `core/invariant/` | 风控红线只能引用，不能修改；篡改可检测 |
| 冻结阈值事前 commit | `core/threshold_commit.py` | 运行期禁止漂移；二次 commit 被拒 |
| N 按搜索批次记账 | `core/stats/trial_counter.py` | 全局会过校正，单因子会低估 |
| 叙事回测前预承诺 | `main_tier/l1_favor/narrative_gate.py` | 回测后校验一致性，防止事后合理化 |
| 组合 PnL 是最终指标 | `core/portfolio/` + `ablation/` | 不是单因子 Sharpe |
| 候选层 shadow mode | `candidate_tier/` + `main_tier/l7` | 产出不进主干决策链，只进消融比较 |
| 弱证据不作晋升 | `ablation/promotion.py` | 批次不足/功效不足的层保持候选 |
| 僵尸层淘汰 | `ablation/promotion.py` | 累计批次超阈值仍无正证据，归档 |
| 成本后 Sharpe | `core/cost/` | stress_100 下达标才算准入 |
| 不宣称 100% 安全 | `core/executor/metrics.py` | 报"逃逸面测试通过率"，不报绝对承诺 |
| 事件溯源（路 A） | `core/event_log/` | LLM 调用记录纳入事件流，物化视图不重跑 |
| L7 进化对象限定 | `main_tier/l7_agent_evolution/prompt_gate.py` | 只有 5 个可演化 Agent 的提示词可被修改 |
| 执行方可进化，校验方/评分方/提案方不可进化 | 类型约束 | 防止"运动员兼裁判" |
| mde 必须由经济先验反推 | `ablation/efficacy_budget.py` | 不能自我申报 |
| 层增益用 Newey-West + BH-FDR | `core/stats/newey_west.py` | 不是 DSR（DSR 校正的是因子 Sharpe） |
| shadow 输出只写不读 | `candidate_tier/shadow_output.py` | 防依赖型事实晋升 |
| 特征构造确定性 | `core/features/` | LLM 只能选择/组合，不能发明特征 |
| 特征扩展需审批 | `core/features/registry.py` | 与不变核心同等待遇 |
| 组合约束是风控底线 | `core/portfolio/constraints.py` | 不是优化选项 |

## 使用方式

### 作为库使用

```python
from core.data import SyntheticDataGenerator, SyntheticDataConfig
from core.backtest import PanelBuilder
from core.features import FeatureBuilder
from core.portfolio import PortfolioConfig, PortfolioBuilder

# 1) 生成合成数据
config = SyntheticDataConfig(n_days=500, n_assets=50, seed=42)
df = SyntheticDataGenerator(config).generate()
panel = PanelBuilder().build(df)

# 2) 构造特征
feature_builder = FeatureBuilder(panel)
feature_panel = feature_builder.build_all()

# 3) 组合 PnL（含 v3.5 约束）
portfolio_config = PortfolioConfig(
    weighting="equal",
    cost_scenario="stress_100",
    max_single_position=0.05,
    max_turnover_per_rebalance=0.30,
)
builder = PortfolioBuilder(panel, portfolio_config)
result = builder.build([
    "ts_mean(skewness_20, 20) - ts_mean(returns, 60)",
    "ts_std(returns, 20)",
    "1.0 / pe_ratio",
])

print(f"组合 Sharpe: {result.net_sharpe:.3f}")
print(f"最大回撤: {result.max_drawdown:.3f}")
```

### 自定义特征

```python
from core.features import FeatureRegistry, FeatureSpec
from core.event_log import GLOBAL_EVENT_LOG
import numpy as np

registry = FeatureRegistry(GLOBAL_EVENT_LOG)
spec = FeatureSpec(
    name="my_custom_feature",
    feature_type="custom",
    input_fields=("returns", "volume"),
    compute_fn=lambda panel: panel["returns"] * panel["volume"],
    description="自定义特征",
)
registry.register(spec, approved_by="your_name")
```

### 自定义数据源

```python
from core.data import DataSource, DataSourceRegistry
import polars as pl

class MyDataSource(DataSource):
    def load(self) -> pl.DataFrame:
        return pl.read_csv("data.csv")

    def get_version_hash(self, df: pl.DataFrame) -> str:
        return f"v_{df.height}"

    def source_id(self) -> str:
        return "my_source"

registry = DataSourceRegistry()
registry.register("my_source", MyDataSource())
df = registry.load("my_source")
```

## 运行测试

```bash
# 全部测试
uv run pytest tests/ -v

# v3.5 新增测试
uv run pytest tests/core/test_features.py -v
uv run pytest tests/core/test_portfolio_constraints.py -v
uv run pytest tests/main_tier/test_layered_backtest.py -v
uv run pytest tests/candidate_tier/test_crowding_proxy.py -v

# 带覆盖率
uv run pytest tests/ -v --cov=src/quant_swarm --cov-report=html
```

### 脚本

```bash
# 校验事件链完整性
python scripts/verify_chain.py --path events.jsonl

# 导出消融报告（Markdown）
python scripts/export_report.py --output report.md

# 标定容量曲线参数
python scripts/calibrate_capacity.py --output capacity.json
```

## 文档

- [架构总览](docs/architecture.md) — 分层结构、核心纪律、实现映射
- [数据契约](docs/data_contract.md) — 字段规格、缺失策略、扩展方式
- [DSL 参考](docs/dsl_reference.md) — 函数签名、类型推导、三层检查、特征列表
- [术语表](docs/glossary.md) — 缩写、核心概念
- [成功判据](docs/success_criteria.md) — 项目级成功判据
- [Harness 工程映射](docs/harness_engineering.md) — 运行时引擎/工具层/输出治理/三层记忆

## 实现状态

| 分区 | 状态 | 备注 |
|---|---|---|
| `core/` | ✅ 完整 | 13 个包 + 3 个单文件 |
| `core/features/` | ✅ v3.5 新增 | 9 个特征 + 注册表 |
| `core/portfolio/constraints.py` | ✅ v3.5 新增 | 单票上限 + 换手上限 |
| `main_tier/l0–l6` | ✅ 完整 | L1 已拆门 |
| `main_tier/l5/layered_backtest.py` | ✅ v3.5 新增 | 单调性 + t 统计量 + 衰减 |
| `main_tier/l7` | ⚠️ 设计完成，待实现 | 设计规格 |
| `candidate_tier/` | ✅ 完整 | 4 个候选层 |
| `candidate_tier/c3+_proxy` | ✅ v3.5 扩展 | 因子级拥挤代理 |
| `ablation/` | ✅ 完整 | 10 个文件 |
| `orchestration/` | ✅ 完整 | 5 个入口 |
| `tests/` | ✅ 完整 | 36 个测试文件（新增 4 个） |
| `docs/` | ✅ 完整 | 6 个文档 |
| `scripts/` | ✅ 完整 | 3 个脚本 |

## 未实现项

明确记录，留待后续版本：

| 项目 | 位置 | 说明 |
|---|---|---|
| **L7 Agent 自进化** | `main_tier/l7_agent_evolution/` | 设计规格完整，代码待实现 |
| **Docker 模式真实执行** | `core/executor/docker_executor.py` | 接口桩 |
| **CSV / API 真实数据源** | `core/data/source.py` | 接口桩 |
| **LLM 真实客户端** | `main_tier/l2_agents/llm_client.py` | `OpenAIClient` 是桩 |
| **组合动态配置层** | — | 因子权重随市场状态变化 |
| **跨市场/跨资产泛化** | — | 单一市场假设 |
| **数字签名** | — | 防"重写整个事件链" |
| **小样本 t 分布** | `core/stats/pvalue.py` | 当前用正态近似 |
| **代码化 Alpha 表示** | — | 与 L4 受限 DSL 冲突，远期评估 |
| **真实特征数据源** | `core/features/` | 部分特征需要高频数据（`requires_intraday=True`），当前用日频代理 |

**纪律**：在跑出第一轮真实数据结果之前，不再写架构文档。当前所有实现都是"准备好验证工具"，不是"已经验证"。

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

## 贡献

### 开发环境

```bash
pip install -e ".[dev]"
ruff check src/ tests/
mypy src/
ruff format src/ tests/
```

### 提交规范

- 每个改动附带测试
- 涉及 `core/` 的改动必须同步更新测试
- 涉及不变核心 / 冻结阈值 / 数据契约 / 特征库的改动必须走人工审批 + 版本号变更

## 许可

MIT