# 架构总览（v3.1）

> 本文件是 v3.1 架构的**实现映射**，不是重新设计。
> 设计依据见架构设计白皮书 v3.1。

## 1. 核心理念

**"守强攻弱"**：保留真正站得住的防守设计，集中火力改造进攻端与统计硬伤。

- **防守底盘（冻结）**：不变核心隔离、VaG 门控骨架、Failure Trace 分流、Pareto 排序、组合 PnL 前置。
- **改造（进攻端 + 统计自洽）**：删除阈值自适应、补实盘经济性、补假设新颖性、快慢双环、事件溯源、可测口径。
- **候选层（shadow mode）**：C1.5 / C3+ / C5.5 / C6——默认进候选，经消融晋升主干。

## 2. 分层结构

```
┌─────────────────────────────────────────────────────────────┐
│ orchestration（入口）                                       │
│ run_min_kernel / run_shadow / run_ablation / run_full      │
└─────────────────────────────────────────────────────────────┘
                              │
        ┌─────────────────────┼─────────────────────┐
        ▼                     ▼                     ▼
┌───────────────┐    ┌───────────────┐    ┌───────────────┐
│ candidate_tier│    │ ablation      │    │ main_tier     │
│ C1.5/C3+/C5.5 │    │ 消融与可证伪   │    │ L0–L6         │
│ C6            │    │ 晋升/降级      │    │               │
└───────────────┘    └───────────────┘    └───────────────┘
        │                     │                     │
        └─────────────────────┼─────────────────────┘
                              ▼
┌─────────────────────────────────────────────────────────────┐
│ core（基础设施）                                            │
│ config / event_log / invariant / threshold_commit           │
│ data / dsl / executor / cost / backtest / stats / portfolio │
└─────────────────────────────────────────────────────────────┘
```

**依赖方向**：`core/` ← `main_tier/` ← `candidate_tier/` ← `ablation/` ← `orchestration/`（单向，无循环）。

## 3. 主干层（L0–L6）

| 层 | 文件 | 核心职责 |
|---|---|---|
| L0 | `main_tier/l0_governance/` | 三层配额、试验 N 记账、失败计数、难度信号、阈值 commit 生命周期 |
| L1 | `main_tier/l1_favor/` | 叙事预承诺（回测前）、非 LLM 事实校验、异构 LLM 校验、五类 Failure Trace |
| L2 | `main_tier/l2_agents/` | 分析师 → 多空辩论 → 策略研究员编码，全流程 JSON Schema |
| L3 | `main_tier/l3_evolution/` | 演化树（唯一事实源）、精英池（Pareto）、多样性约束、持仓拥挤度 |
| L4 | `main_tier/l4_sandbox/` | 门面：DSL 三层检查 + 受限执行，委托 `core.dsl` 和 `core.executor` |
| L5 | `main_tier/l5_vag/` | 三道检查（统计/边际/叙事）短路执行，N 从 L0 取，失败分流 |
| L6 | `main_tier/l6_skillstore/` | 技能库（投影视图）、状态机、事件溯源、快慢双环、盲样抽检 |

## 4. 候选层（Candidate Tier）

| 层 | 文件 | 核心职责 | 效应量预期 |
|---|---|---|---|
| C1.5 | `candidate_tier/c1_5_novelty/` | 三档新颖性判定（NOVEL/VARIANT/DUPLICATE）+ 异质信号注入 | 小（mde=0.05） |
| C3+ | `candidate_tier/c3_plus_crowding/` | 内部持仓重叠（约束）+ 外部拥挤代理（只观测） | 中（mde=0.08） |
| C5.5 | `candidate_tier/c5_5_economic/` | 三档成本 + 容量档位 + 衰减监控 | 大（mde=0.15） |
| C6 | `candidate_tier/c6_slow_loop/` | 前向验证 + 双向盲样 + 审批协议 | 中（mde=0.10） |

**shadow mode 纪律**：候选层产出不进主干决策链，只进消融比较。经消融强证据 + 正增益才晋升主干。

## 5. 横切层（ablation）

**最小可证伪内核**：LLM 假设 → 成本后回测 → DSR 门控 → 组合 PnL。

**消融流程**：

1. 构建可证伪基准（最小内核 N 轮，分市场状态）。
2. 对每个候选层，独立跑"最小内核 + 该层"vs"最小内核（不含该层）"。
3. 用功效预算（`EfficacyBudget`）判定证据强度。
4. 用晋升/降级协议（`PromotionProtocol`）决定层去留。

**四象限决策**：

| 证据强度 | 效应量 | 决策 |
|---|---|---|
| 强 | 正增益 | `PROMOTE`（晋升主干） |
| 强 | 负增益 | `DEMOTE`（降级候选） |
| 弱 | 无论正负 | `KEEP_CANDIDATE`（保持候选） |
| 强 | 零增益 | `KEEP_CANDIDATE`（证据强但无增益） |

## 6. 核心纪律

| 纪律 | 来源 | 落点 |
|---|---|---|
| 不变核心只读，篡改可检测 | arXiv:2610.30557 | `core/invariant/` |
| 阈值事前 commit，二次 commit 被拒 | v3.1 修正① | `core/threshold_commit.py` |
| N 按搜索批次记账，非全局/非单因子 | v3.1 修正① | `core/stats/trial_counter.py` |
| 叙事回测前预承诺 | v3.1 修正③ | `main_tier/l1_favor/narrative.py` |
| 组合 PnL 是最终指标 | v3.1 修正③ | `core/portfolio/` + `ablation/` |
| 候选层 shadow mode | v3.1 修正① | `candidate_tier/` |
| 弱证据不作晋升充分条件 | v3.1 修正② | `ablation/promotion.py` |
| 成本模型一阶修正标注 | v3.1 修正⑥ | `core/cost/honesty.py` |
| 不宣称 100% 安全 | v3.1 修正⑦ | `core/executor/metrics.py` |
| 事件溯源（路 A） | v3.1 修正⑥ | `core/event_log/` |

## 7. 实现状态

| 分区 | 状态 | 备注 |
|---|---|---|
| `core/` | ✅ 完整 | 12 个包 + 3 个单文件 |
| `main_tier/l0–l6` | ✅ 完整 | 7 个包 |
| `candidate_tier/c1.5–c6` | ✅ 完整 | 4 个包 |
| `ablation/` | ✅ 完整 | 10 个文件 |
| `orchestration/` | ✅ 完整 | 4 个入口 |
| `tests/` | ✅ 完整 | 32 个测试文件 |
| `docs/` | ✅ 本文件 | — |
| `scripts/` | ✅ 见 `scripts/` | 3 个脚本 |

**未实现项**（明确记录，留待 v4.0）：

- Docker 模式真实执行（`core/executor/docker_executor.py` 是接口桩）
- CSV / API 真实数据源（`quant_ingest/source.py` 是接口桩）
- LLM 真实客户端（`main_tier/l2_agents/llm_client.py` 的 `OpenAIClient` 是桩）
- 组合动态配置层（v4.0）
- 跨市场/跨资产泛化（v4.0）
- 数字签名（v4.0）