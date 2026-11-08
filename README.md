# 量化科研多 Agent 自主进化系统 (v3.1)

全自动、具备自我进化与免疫机制的量化因子挖掘与策略迭代系统。
通过 LLM 模拟对冲基金科研团队，实现完整的"假设 → 校验 → 编码 → 回测 → 演化 → 门控 → 验收 → 沉淀"闭环。

## 目录

- [核心特性](#核心特性)
- [快速开始](#快速开始)
- [目录结构](#目录结构)
- [核心纪律](#核心纪律)
- [使用方式](#使用方式)
- [运行测试](#运行测试)
- [文档](#文档)
- [实现状态](#实现状态)
- [未实现项](#未实现项)
- [许可](#许可)

## 核心特性

### 防守底盘（冻结）

- **不变核心隔离**：风控红线、仓位分配、AST 白名单绝对只读，篡改可检测。
- **阈值事前 commit**：冻结阈值运行前锁定，二次 commit 被拒，运行期禁止漂移。
- **失败分流**：五类 Failure Trace（SYNTAX / LOGIC / DATA / BACKTEST / GATE_REJECTED）+ 差异化自愈策略。
- **Pareto 排序**：三目标（Sharpe / 复杂度 / 边际增益）非支配排序。
- **组合 PnL 前置**：组合层是主干，作为消融的最终指标。

### 进攻端 + 统计自洽（改造）

- **删除阈值自适应**：挖不出因子时调整搜索侧，不碰验收侧。
- **实盘经济性**：三档成本（base / stress_50 / stress_100）+ 容量档位 + 衰减监控。
- **假设新颖性**：三档判定（NOVEL / VARIANT / DUPLICATE）+ 异质信号注入。
- **快慢双环**：快环产出候选池，慢环做前向验证 + 盲样抽检。
- **事件溯源**：演化树是唯一事实源，技能库是投影视图。
- **可测口径**：不宣称"100% 安全"，报"逃逸面测试通过率"。

### 候选层（shadow mode）

- **C1.5 新颖性门**：去重检索 + 机制模板开放集 + 异质假设注入。
- **C3+ 持仓拥挤度**：内部持仓重叠（约束）+ 外部拥挤代理（只观测）。
- **C5.5 实盘经济性**：三档成本后 Sharpe + 容量档位 + 衰减监控。
- **C6 慢环**：前向验证 + 双向盲样 + 审批协议。

**纪律**：候选层产出不进主干决策链，只进消融比较。经消融强证据 + 正增益才晋升主干。

## 快速开始

### 安装

```bash
# 克隆仓库
git clone <repo-url>
cd quant_swarm

# 安装（可编辑模式）
pip install -e .

# 或安装含开发依赖
pip install -e ".[dev]"
```

要求：Python >= 3.10，依赖 `polars` / `numpy` / `scipy`。

### 跑完整流程

```bash
python -m quant_swarm.orchestration.run_full
```

输出示例：

```
============================================================
量化科研多 Agent 自主进化系统 — 完整流程
============================================================

[阶段 1] 最小内核 + 组合层 PnL
------------------------------------------------------------
=== 最小内核 ===
测试: 50, 准入: 12
组合 Sharpe: 0.42
最大回撤: 0.18
总收益: 0.23
  [base] Sharpe: 0.42
  [stress_50] Sharpe: 0.38
  [stress_100] Sharpe: 0.32

[阶段 2] 候选层 shadow mode 并行
------------------------------------------------------------
[C1.5 shadow] {n_total: 20, n_novel: 5, n_variant: 8, n_duplicate: 7, ...}
[C3+ shadow] internal_overlap=0.62, flagged=False
[C5.5 shadow] {n_total: 3, n_passed: 2, ...}
[C6 shadow] round=1, forward=10, audited=3, approved=2

[阶段 3] 消融与可证伪基准
------------------------------------------------------------
=== 横切层：消融与可证伪基准 ===

基准（最小内核 3 轮）:
  整体 Sharpe: 0.42 ± 0.08
  [bull] Sharpe: 0.51 ± 0.12
  [bear] Sharpe: 0.28 ± 0.15

层消融结果:
  C5.5_economic:
    证据强度: strong
    效应量: 0.18
    决策: promote
    理由: 强证据 + 正增益 → 晋升主干
  C1.5_novelty:
    证据强度: weak
    效应量: 0.03
    决策: keep_candidate
    理由: 弱证据 (批次不足/功效不足)，保持候选

最终状态:
  C1.5_novelty: candidate
  C3+_crowding: candidate
  C5.5_economic: main
  C6_slow_loop: candidate
```

### 分阶段运行

```bash
# 仅最小内核
python -m quant_swarm.orchestration.run_min_kernel

# 仅候选层 shadow
python -m quant_swarm.orchestration.run_shadow

# 仅消融
python -m quant_swarm.orchestration.run_ablation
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
│   ├── core/                      基础设施（被所有层依赖）
│   │   ├── config.py              不变核心 + 冻结阈值 + 全局配置
│   │   ├── event_log/             不可变事件日志（哈希链 + 并发安全）
│   │   ├── invariant/             不变核心访问（递归哈希 + diff）
│   │   ├── threshold_commit.py    冻结阈值 commit（推导依据 + 二次拒绝）
│   │   ├── data/                  数据契约 + 合成数据 + 真实接口桩
│   │   ├── dsl/                   受限 DSL（AST + 语义 + 契约三层）
│   │   ├── executor/              受限执行（子进程/Docker）
│   │   ├── cost/                  成本模型 + 情景敏感性 + 容量曲线
│   │   ├── backtest/              向量化回测（面板预计算 + 批量）
│   │   ├── stats/                 DSR + BH-FDR + 搜索批次 N
│   │   └── portfolio/             ★ 组合层（主干，最终指标）
│   │
│   ├── main_tier/                 主干层（L0–L6）
│   │   ├── l0_governance/         治理与预算控制
│   │   ├── l1_favor/              FaVOR 逻辑校验
│   │   ├── l2_agents/             多 Agent 协作（分析/辩论/编码）
│   │   ├── l3_evolution/          进化发育树与精英池
│   │   ├── l4_sandbox/            安全执行与沙箱门面
│   │   ├── l5_vag/                预提交门控 VaG
│   │   └── l6_skillstore/         技能沉淀与独立验收
│   │
│   ├── candidate_tier/            候选层（shadow mode）
│   │   ├── c1_5_novelty/          假设新颖性门
│   │   ├── c3_plus_crowding/      持仓拥挤度约束
│   │   ├── c5_5_economic/         实盘经济性门控
│   │   └── c6_slow_loop/          慢环 + 盲样抽检
│   │
│   ├── ablation/                  横切层：消融与可证伪基准
│   │   ├── efficacy_budget.py     功效预算声明
│   │   ├── power_analysis.py      实际功效计算
│   │   ├── regime_split.py        分市场状态切分
│   │   ├── layer_switch.py        开/关定义
│   │   ├── layer_state.py         层状态持久化
│   │   ├── promotion.py           晋升/降级协议
│   │   ├── comparator.py          开/关比较器（组合 PnL 为最终指标）
│   │   ├── minimal_kernel.py      最小可证伪内核
│   │   ├── falsifiable_baseline.py 可证伪基准
│   │   └── orchestrator.py        消融编排器
│   │
│   └── orchestration/             主流程编排
│       ├── run_min_kernel.py
│       ├── run_shadow.py
│       ├── run_ablation.py
│       └── run_full.py
│
├── docs/                          文档
│   ├── architecture.md            架构总览 + 实现映射
│   ├── data_contract.md           数据契约参考
│   ├── dsl_reference.md           DSL 函数参考
│   └── glossary.md                术语表
│
├── scripts/                       脚本
│   ├── verify_chain.py            校验事件链完整性
│   ├── export_report.py           导出消融报告
│   └── calibrate_capacity.py      标定容量曲线参数
│
└── tests/                         测试（32 个文件）
    ├── conftest.py                共享 fixture
    ├── core/                      基础设施测试（13 个）
    ├── main_tier/                 L0–L6 测试（7 个）
    ├── candidate_tier/            C1.5–C6 测试（4 个）
    ├── ablation/                  消融测试（5 个）
    └── integration/               集成测试（2 个）
```

## 核心纪律

| 纪律 | 落点 | 说明 |
|---|---|---|
| 不变核心只读 | `core/invariant/` | 风控红线只能引用，不能修改；篡改可检测 |
| 冻结阈值事前 commit | `core/threshold_commit.py` | 运行期禁止漂移；二次 commit 被拒 |
| N 按搜索批次记账 | `core/stats/trial_counter.py` | 全局会过校正，单因子会低估 |
| 叙事回测前预承诺 | `main_tier/l1_favor/narrative.py` | 回测后校验一致性，防止事后合理化 |
| 组合 PnL 是最终指标 | `core/portfolio/` + `ablation/` | 不是单因子 Sharpe |
| 候选层 shadow mode | `candidate_tier/` | 产出不进主干决策链，只进消融比较 |
| 弱证据不作晋升 | `ablation/promotion.py` | 批次不足/功效不足的层保持候选 |
| 成本后 Sharpe | `core/cost/` | stress_100 下达标才算准入 |
| 不宣称 100% 安全 | `core/executor/metrics.py` | 报"逃逸面测试通过率"，不报绝对承诺 |
| 事件溯源（路 A） | `core/event_log/` | LLM 调用记录纳入事件流，物化视图不重跑 |

## 使用方式

### 作为库使用

```python
from core.data import SyntheticDataGenerator, SyntheticDataConfig
from core.backtest import PanelBuilder
from core.portfolio import PortfolioConfig, PortfolioBuilder

# 1) 生成合成数据
config = SyntheticDataConfig(n_days=500, n_assets=50, seed=42)
df = SyntheticDataGenerator(config).generate()

# 2) 构建面板
panel = PanelBuilder().build(df)

# 3) 组合 PnL
portfolio_config = PortfolioConfig(weighting="equal", cost_scenario="stress_100")
builder = PortfolioBuilder(panel, portfolio_config)
result = builder.build([
    "ts_mean(returns, 20) - ts_mean(returns, 60)",
    "ts_std(returns, 20)",
    "1.0 / pe_ratio",
])

print(f"组合 Sharpe: {result.net_sharpe:.3f}")
print(f"最大回撤: {result.max_drawdown:.3f}")
print(f"总成本: {result.total_cost:.3f}")
```

### 自定义数据源

```python
from core.data import DataSource, DataSourceRegistry
import polars as pl

class MyDataSource(DataSource):
    def load(self) -> pl.DataFrame:
        # 实现真实数据加载
        return pl.read_csv("data.csv")

    def get_version_hash(self, df: pl.DataFrame) -> str:
        # 实现版本哈希
        return f"v_{df.height}"

    def source_id(self) -> str:
        return "my_source"

# 注册
registry = DataSourceRegistry()
registry.register("my_source", MyDataSource())
df = registry.load("my_source")
```

### 自定义 DSL 函数

新增 DSL 函数需同步更新三处：

1. `core/dsl/functions.py` 的 `FUNCTION_SIGNATURES`（类型签名）
2. `core/dsl/functions.py` 的 `ALLOWED_FUNCS`（AST 白名单）
3. `core/backtest/factor_eval.py` 的 `FactorEvaluator._build_funcs`（实现）

详见 [DSL 参考](docs/dsl_reference.md#9-新增函数)。

## 运行测试

```bash
# 全部测试
pytest tests/ -v

# 按分区
pytest tests/core/ -v
pytest tests/main_tier/ -v
pytest tests/candidate_tier/ -v
pytest tests/ablation/ -v
pytest tests/integration/ -v

# 带覆盖率
pytest tests/ -v --cov=src/quant_swarm --cov-report=html

# 只跑快速测试
pytest tests/ -v -m "not slow"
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
- [DSL 参考](docs/dsl_reference.md) — 函数签名、类型推导、三层检查
- [术语表](docs/glossary.md) — 缩写、核心概念

## 实现状态

| 分区 | 状态 | 备注 |
|---|---|---|
| `core/` | ✅ 完整 | 12 个包 + 3 个单文件 |
| `main_tier/l0–l6` | ✅ 完整 | 7 个包 |
| `candidate_tier/c1.5–c6` | ✅ 完整 | 4 个包 |
| `ablation/` | ✅ 完整 | 10 个文件 |
| `orchestration/` | ✅ 完整 | 4 个入口 |
| `tests/` | ✅ 完整 | 32 个测试文件 |
| `docs/` | ✅ 完整 | 4 个文档 |
| `scripts/` | ✅ 完整 | 3 个脚本 |

## 未实现项

明确记录，留待 v4.0：

| 项目 | 位置 | 说明 |
|---|---|---|
| Docker 模式真实执行 | `core/executor/docker_executor.py` | 接口桩，`raise NotImplementedError` |
| CSV 真实数据源 | `core/data/source.py` | 接口桩，`raise NotImplementedError` |
| API 真实数据源 | `core/data/source.py` | 接口桩，`raise NotImplementedError` |
| LLM 真实客户端 | `main_tier/l2_agents/llm_client.py` | `OpenAIClient` 是桩 |
| 组合动态配置层 | — | 因子权重随市场状态变化（v4.0） |
| 跨市场/跨资产泛化 | — | 单一市场假设（v4.0） |
| 数字签名 | — | 防"重写整个事件链"（v4.0） |
| 小样本 t 分布 | `core/stats/pvalue.py` | 当前用正态近似（v4.0） |

**纪律**：在跑出第一轮真实数据结果之前，不再写架构文档。当前所有实现都是"准备好验证工具"，不是"已经验证"。

## 贡献

### 开发环境

```bash
# 安装开发依赖
pip install -e ".[dev]"

# 代码检查
ruff check src/ tests/
mypy src/

# 格式化
ruff format src/ tests/
```

### 提交规范

- 每个改动附带测试
- 涉及 `core/` 的改动必须同步更新测试
- 涉及不变核心 / 冻结阈值 / 数据契约的改动必须走人工审批 + 版本号变更

## 许可

MIT