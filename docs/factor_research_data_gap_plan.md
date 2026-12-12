# 因子挖掘与回测：数据/信息缺口补齐方案（v6.23 预备）

> 本文档回答一个问题：**从因子挖掘与回测的纯研究角度（非项目自身实现角度），
> 系统还缺哪些信息维度，以及如何补齐。**
>
> 定位：本方案是「实施方案」，不是「已实现清单」。经用户确认后再进入编码。
> 对应设计文档章节号暂定 §53。

---

## 0. 结论速览

经对现有回测链路（`core/backtest/`、`quant_ingest/`、`main_tier/l5_vag/`）的完整
梳理，从因子研究有效性角度，存在**三处地基性缺口**，按优先级排序：

| 优先级 | 缺口 | 性质 | 不补的后果 |
|---|---|---|---|
| **P0** | 幸存者偏差（成分股时点 + 退市/ST 处理） | 回测结论可信度 | 所有回测数字系统性虚高 |
| **P0** | 行业分类标签（中性化必需） | 因子 Alpha 纯度 | 因子可能是「行业押注」假象 |
| **P1** | 股息率数据源（激活红利因子） | 风格覆盖完整性 | 因子库缺「红利」这一独立风格 |

三件事分别解决三个根本问题：**回测能不能信、因子纯不纯、风格全不全**。
它们都比「再加一个行情数据源」重要。

---

## 1. 现状盘点（代码级事实）

### 1.1 回测链路

```
PanelBuilder.build(df)                     # core/backtest/panel.py
    └─ assets = df[asset].unique()         # ← 股票池 = 「数据里出现过的资产」
        └─ 若数据只含存活股 → 退市股永不进入 → 幸存者偏差

BatchBacktester.backtest(codes)            # core/backtest/batch_backtest.py
    └─ positions = PositionBuilder(...)     # 截面 zscore → ±1 → 行归一化
    └─ gross = (pos[:-1] * ret[1:]).sum(1)  # 等权多空组合收益
    └─ net = gross - cost                   # 已接入成本模型（好）

PositionBuilder.build()                    # core/backtest/positions.py
    └─ z = cross_zscore(fv)                 # ← 纯截面 zscore，无行业/风格中性化
```

### 1.2 已具备的能力（不重复建设）

- **成本模型**：`core/cost/` 已有 `CostModel` + `get_scenario(BASE/STRESS_100)`，
  经济门 `EconomicGate` 已做「成本后 Sharpe + 容量 + NW 检验」——回测的可信度
  基础设施**部分**已到位。
- **PIT 财报**：`baostock_source.py` 已接 `query_profit_data`（含 `pubDate` 真实
  披露日），财报字段带 `announce_date` 做 PIT 对齐——这是领先项，保持。
- **索引标准化**：`quant_ingest/index_manager.py` 的 `MultiIndexManager` 已能检测
  IPO/退市资产增删并补 NaN——但**它依赖数据里本来就有退市股记录**，若上游
  数据源只拉存活股，它检测不到。
- **股息率字段**：`contract.py` 已有 `dividend_yield` 字段（`required=False`），
  `features/library.py` 已有 `dividend_yield_rank` 因子，但均标记 DEPRECATED。

### 1.3 缺口的确切位置

| 缺口 | 根源代码位置 |
|---|---|
| 幸存者偏差 | `panel.py` 的 `assets = df[asset].unique()` + 数据源只拉 `universe_100.txt` 存活股 |
| 行业标签缺失 | `dtype_contract.py` 有 `industry: pl.Utf8` 定义，但**无任何数据源填充** |
| 股息率缺失 | `contract.py` `dividend_yield` 字段 + `library.py` 因子已建，但无数据源 |

---

## 2. 三件补齐方案

### 2.1 P0-1：幸存者偏差修正

**目标**：让回测股票池 = 「每个历史时点真实可交易的全部股票」，而非「现在
还活着的股票」。

**核心动作分两层**：

#### 层一：可交易性掩码（`tradable_mask`，纯逻辑，不依赖新数据源）

在 `PanelData` 上新增一个 `(T, A)` 的布尔掩码，标记每个 `(date, asset)` 是否
可交易。初始版用**已有字段**推导：

```
可交易 = 当日有有效 close 且非 NaN
        AND 非涨跌停（可用 pre_close 与 high/low 判断：high==low 且无成交 → 一字板）
        AND 非停牌（当日无 returns/volume）
```

**收益**：即使不做成分股，也能先消除「涨跌停/停牌日错误成交」这个最明显的
可交易性偏差。这是**零新增数据源**就能拿到的一步，应最先做。

#### 层二：成分股时点 + 退市/ST 名单（需新数据源）

- **数据源选型**：baostock `query_stock_basic`（含 `ipoDate` 上市日、
  `outDate` 退市日、`type`/`status` 状态）——免费、已接入 baostock 客户端，
  只需加一个接口调用。
- **落地**：新增 `quant_ingest/universe_source.py`，产出 `universe.parquet`：
  `(asset, ipo_date, delist_date, is_st)` 长表。
- **接入**：`PanelBuilder` 或 `MultiIndexManager` 在构建网格时，用该表过滤：
  - `date < ipo_date` → 剔除（未上市）
  - `delist_date 非空 且 date > delist_date` → 剔除（已退市）
  - ST 期间 → 可选剔除或标记（A 股 ST 涨跌停 5%、流动性差，建议默认剔除）

**这是 P0 里最关键的一步**，因为它直接决定回测数字是否可信。

---

### 2.2 P0-2：行业分类标签 + 中性化

**目标**：让每个资产带一个行业标签，并在因子评估前做行业中性化，剔除
「因子其实是在押行业」的假 Alpha。

**分两步**：

#### 步一：行业标签落库

- **数据源选型**：baostock `query_stock_industry`（返回申万一级行业）——免费。
- **落地**：`universe_source.py` 顺带产出 `industry.parquet`：`(asset, industry)`。
  行业分类相对稳定（申万一级），可做成低频快照（季度刷新）。
- **契约**：`dtype_contract.py` 已有 `industry: pl.Utf8`，直接复用。

#### 步二：行业中性化

在因子值 → 持仓之间插入中性化环节（新增 `core/backtest/neutralize.py`）：

```
factor_neutral = factor - 行业均值（行业内 demean）
              或 factor - (行业哑变量回归残差)
```

- **v1 实现**：行业内横截面 demean（最简单、无依赖、可解释性强）。
- **接入点**：`PositionBuilder.build()` 的 zscore **之前**，或 `BatchBacktester`
  在 `evaluate_batch` 后、`build_batch` 前。
- **风格中性化**（市值/流动性）：v1 只做行业，市值中性化作为预留（`market_cap`
  字段已有，后续可加 OLS 残差化）。

**为什么必须做**：不做中性化，一个「买银行股」的因子会因银行板块整体走强
而被误判为「好因子」，实际只是行业 beta。行业中性化是因子研究的标准动作。

---

### 2.3 P1：股息率数据源接入（激活红利因子）

**目标**：让 `dividend_yield` 从「永久空」变成「真实有值」，激活
`dividend_yield_rank` 因子，补上「红利」这个独立风格。

**分三步**：

#### 步一：数据源接入

- **数据源选型**：baostock `query_dividend_data`（每股分红）或
  `query_history_k_data_plus` 的 `dividend` 字段——免费，已接入客户端。
- **口径**：股息率 = 近 12 个月每股现金分红合计 / 当前股价（或市值口径）。
  PIT 处理：用**分红实施公告日**，而非除权日或报告期，避免未来函数。

#### 步二：契约字段激活

- `contract.py` 的 `dividend_yield` 字段：移除 `【废弃】无数据源` 注释，
  补充真实数据源说明。`missing_policy` 保持 `NAN`（无分红股票为 0 或 NaN，
  需明确约定：建议无分红 → 0，而非 NaN，避免「缺失=有信息」）。

#### 步三：因子复活

- `features/library.py`：把 `dividend_yield_rank` 从 `DEPRECATED_FEATURES`
  移回活跃因子；补 IC/分层回测验证。

**收益**：红利是 A 股长期有效的独立风格（中证红利指数长期跑赢），补上后
因子库风格覆盖完整。数据成本极低。

---

## 3. 实施顺序与里程碑

| 里程碑 | 内容 | 新增依赖 | 测试 |
|---|---|---|---|
| M1 | 可交易性掩码（层一，零新源） | 无 | 涨跌停/停牌日被正确屏蔽 |
| M2 | 行业标签落库 + 行业中性化 | baostock `query_stock_industry` | 中性化后行业暴露≈0 |
| M3 | 成分股时点 + 退市/ST（层二） | baostock `query_stock_basic` | 退市股剔除、未上市剔除 |
| M4 | 股息率接入 + 红利因子复活 | baostock `query_dividend_data` | 股息率非空、因子 IC 有效 |

> M1 可独立先行（零数据源风险）；M2/M3 共享 `universe_source.py` 可合并开发；
> M4 相对独立可并行。

---

## 4. 明确「不做」的（避免过度设计）

| 事项 | 理由 |
|---|---|
| 逐笔 / tick / Level2 | 回测引擎是向量化日频，tick 用不上；实盘/日内策略时再议 |
| 另类数据（卫星/电商/招聘） | Two Sigma 审 10000 套留 1%，属「数据军备竞赛」顶端，与多因子科研定位不符；应押注「特征层」而非「数据层」 |
| EV/EBITDA | 价值因子进阶口径，PE/PB/PS 够用前性价比低；数据口径复杂 |
| 北向资金个股级 | 因子在政策+拥挤双杀下衰减，且无免费个股源，属负期望投入 |

---

## 5. 风险与注意点

1. **幸存者偏差是「静默」的**：数据源只拉存活股时，系统不会报错，只会
   静默虚高回测收益。M3 上线后应做**对照验证**：同一因子在「含退市股全
   universe」vs「当前 100 存活股」下 IC/Sharpe 的差异，量化偏差幅度。
2. **中性化方向**：行业中性化应在「因子值」层面做，而非「收益」层面做，
   否则会破坏因子经济含义。
3. **股息率 PIT**：分红数据极易产生未来函数（用公告日而非报告期），必须
   沿用财报已有的 `announce_date` PIT 纪律。
4. **baostock 依赖**：免费源有请求频率限制，`universe`/`industry` 是低频
   快照，股息率可日频增量，需复用现有 `baostock_source.py` 的限速/重试逻辑。
