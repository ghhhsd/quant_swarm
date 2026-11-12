# 术语表

## A

**AST（Abstract Syntax Tree）**
抽象语法树。受限 DSL 的第一层检查，拦截非法节点/函数/字段。

**Ablation（消融）**
关掉某层 vs 开启某层，比较组合 PnL 差异，判定层是否值得进主干。

## B

**BH-FDR（Benjamini-Hochberg FDR）**
多重检验校正方法。DSR 的补充，用于同批次内的因子筛选。

## C

**Candidate Tier（候选层）**
C1.5 / C3+ / C5.5 / C6，shadow mode 并行运行，经消融晋升主干。

**Capacity Tier（容量档位）**
TIER_SMALL / TIER_MEDIUM / TIER_LARGE / TIER_REJECT，资金规模适配度。

**Commit（提交）**
冻结阈值 / 叙事 / 技能的状态转移，写入不可变日志。

## D

**DSR（Deflated Sharpe Ratio）**
校正多重检验后的 Sharpe 是真实的概率。考虑偏度/峰度。

**Decision（决策）**
门控 / 晋升 / 审批的判定，写入事件流。

## E

**Efficacy Budget（功效预算）**
每层消融需要的最小批次、可容忍效应量、目标功效，事前声明。

**Event Sourcing（事件溯源）**
演化树是唯一事实源，技能库是投影视图。路 A：LLM 调用记录纳入事件流。

## F

**Failure Trace（失败轨迹）**
五类失败（SYNTAX / LOGIC / DATA / BACKTEST / GATE_REJECTED）+ 差异化自愈策略。

**Falsifiable Baseline（可证伪基准）**
最小内核 N 轮的组合 PnL 分布，分市场状态。消融的参照。

## G

**Gate（门控）**
L5 VaG 的三道检查（统计 / 边际 / 叙事），短路执行。

## H

**Heterogeneous Validator（异构校验器）**
L1 用不同源/不同温度的 LLM 校验叙事，削弱同源自证。

## I

**Invariant Core（不变核心）**
风控断路器、仓位分配、AST 白名单。绝对只读，演化产物只能引用。

## L

**Layer Switch（层开关）**
开/关定义，显式化"层启用 vs 层关闭"的语义。

**Layer State（层状态）**
MAIN / CANDIDATE，持久化到不可变日志，可回退。

## M

**Minimal Kernel（最小可证伪内核）**
LLM 假设 → 成本后回测 → DSR 门控 → 组合 PnL。所有消融的基线。

## N

**Narrative（叙事）**
L1 的预承诺，含方向 / 生效条件 / 衰减特征。回测前哈希锁定，回测后校验一致性。

**N 按搜索批次**
DSR/FDR 的试验次数 N 按"搜索批次/演化谱系"记账，不是全局、不是单因子。

## P

**PnL（Profit and Loss）**
组合层面的净收益，成本后。消融的最终指标。

**Pareto Front（Pareto 前沿）**
三目标（Sharpe / 复杂度 / 边际增益）非支配排序。

**Promotion（晋升）**
强证据 + 正增益 → 候选层进主干。弱证据 → 停留候选。

## S

**Shadow Mode（影子模式）**
候选层产出不进主干决策链，只进消融比较。

**Search Batch（搜索批次）**
一轮演化产生多少试验。N 按批次记账。

**Skill Store（技能库）**
技能沉淀的投影视图，从事件流重建。

## T

**Trial Counter（试验计数器）**
按搜索批次记录每次试验的完整信息（hid、trial_index、net_sharpe、n_obs）。

**Threshold Commit（阈值提交）**
冻结阈值 + 推导依据写入不可变日志，二次 commit 被拒。

## V

**VaG（Pre-Commit Gating）**
L5 预提交门控，因子入库前的三重检查。

**Variant（变体）**
C1.5 三档判定的中间档——语义近但 AST 远，或反之。

## W

**Walk-Forward**
滚动窗口切分，OOS 批次独立评估。

**Weak Evidence（弱证据）**
功效不足或效应量不足的消融结论，不作为晋升充分条件。

## 缩写

| 缩写 | 全称 |
|---|---|
| DSR | Deflated Sharpe Ratio |
| FDR | False Discovery Rate |
| VaG | Pre-Commit Gating |
| OOS | Out-of-Sample |
| AST | Abstract Syntax Tree |
| DSL | Domain-Specific Language |
| PnL | Profit and Loss |
| MDE | Minimum Detectable Effect |