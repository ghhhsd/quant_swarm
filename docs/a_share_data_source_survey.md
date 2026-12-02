# A 股「历史 + 全市场」数据源调研（2026-12-01）

> 背景：当前主表 `fused` 只有 30 只 × 12 年（68,704 行），横截面宽度是因子挖掘的硬瓶颈。
> 本文调研能拉历史、覆盖全 A 的替代数据源，并对照项目 21 个契约字段给出选型建议。
> 所有价格/权限数字为公开口径汇总，签约前以官方最新条款为准。

---

## 0'. 方案 B 实机验证结果（2026-12-01，用户选定 B 后实测）

> 本节是**本机实测**，不是文档推断。改动：安装 cnequity 0.26.0 到项目 `.venv`；配置文件 `E:\work Buddy\cnequity\config.toml`（`[data].root` 指向 E 盘，遵守"数据不落 C 盘"）；正式湖 `E:\work Buddy\cnequity\lake`。

### 实测结论：CNEquity 能覆盖"全 A + 12 年行情底座"，但**不能单独替代现有源**

| 验证项 | 实测结果 | 判定 |
|---|---|---|
| 安装 / CLI | `pip install cnequity`（清华镜像）成功，v0.26.0；`cne config validate` 通过 | ✅ |
| 数据落 E 盘 | `[data].root = "E:/work Buddy/cnequity/lake"`，`config path` 确认 | ✅ |
| 行情拉取 | 单只 `600519.SH` backfill：2014-12-01 ~ 2026-11-30 共 50 行（分段采样），OHLCV 齐全 | ✅ 历史可达 2014 |
| `volume` 单位 | `data_version=v2`，单位为**股**（契约保证 `amount ≈ close × volume`） | ✅ 与项目一致 |
| `amount` 成交额 | **实测全为 null**——TDX 主源在本机不可用，降级到新浪源，新浪不提供成交额 | 🔴 仍需 baostock 补（项目已有方案） |
| TDX 主源 | `servers="auto"` 的 11 台内置服务器中 8 台 TCP 7709 可达，但 `cne init --profile demo` **卡在 tdx_protocol 请求 5 分钟无响应**（日志：5 个并发槽全挂起），超时被终止 | 🔴 主源在本机不可用 |
| 全市场 init 成本 | quick 档全市场近 3 年、full 档自 2016-01-01；单机首次需数小时且 TDX 卡点未解 | 🟡 暂不可行 |
| 财报 PIT | 文档明确：回填值是**修订后**的，配首次披露日 → `pit_quality="reconstructed"`，`pit_mode="strict"` 会拒绝 | 🔴 不能当严格 PIT 用 |
| 资金流 | `fund_flow` 历史起点 **2023-09-11**，且 `best_effort` 默认关闭 | 🔴 比项目现有 29.8% 覆盖更差 |

### 因此方案 B 的实际定位要调整

原设想"CNEquity 一个湖替掉所有 L1 源"**不成立**。可行的是**混合架构**：

- **CNEquity 只做行情底座**：全 A 标的池（含退市股）、OHLCV 到 2014 起、行级溯源、版本化股票池——这些是它相对现有链路的真正增量。
- **保留 baostock 补 `amount`**、保留现有估值链路；财报 PIT 继续用智兔（真披露日 + 稀疏不 ffill），CNEquity 的 reconstructed 财报只可作交叉校验，**不得进 fused**。
- **资金流继续用现有东财源**，CNEquity 的 fund_flow 覆盖太短。
- 全市场 init 前必须先解决 TDX 卡点（换可用服务器池 / 排查协议握手），否则只能用 backfill 按标的逐步扩池。

### 已产生的本地产物

- `E:\work Buddy\cnequity\config.toml` — 正式湖配置（root 在 E 盘，`servers="123.125.108.101:7709"` 显式指定）
- `E:\work Buddy\cnequity\demo.toml` + `demo-lake\` — demo 失败现场（日志在 `demo-lake\logs\`，可用于排查 TDX）
- `E:\work Buddy\cnequity\lake\` — 正式湖，已含 600519.SH 两段 backfill 数据（尚未接入项目）
- 项目 `.venv` 新增依赖：`duckdb 2.0.1`、`pyarrow 26.0.1`、`curl_cffi`、`httpx 0.29.0` 等（cnequity 0.26.0 依赖树）

---

## 0. 结论摘要（先看这段）

**重要前提：当前瓶颈不是"数据源不支持"，而是"标的池硬编码 30 只"。**
`scripts/fetch_12y_history.py:37` 的 `DEFAULT_CODES` 写死 30 只，但脚本已支持 `--codes` 参数（第 169、174 行）。现有链路（腾讯 K 线 + baostock 估值 + 智兔财报 + 东财资金流）本身就能拉更多标的。**换源之前先扩池，成本几乎为零。**

但换源确实能解决三个"扩池也补不上"的洞：

| 现有链路的洞 | 影响 | 哪个源能补 |
|---|---|---|
| 财报 PIT 靠智兔免费证书，量大后是否限流未知 | 质量/成长因子有效样本只有 818 个披露点 | **Tushare `fina_indicator`（带 `ann_date`）** / CNEquity |
| `amount` 前 6 年 null（腾讯源无成交额，靠 baostock 补） | 流动性因子缺半程 | **Tushare `daily`（自带 amount）** / AkShare 东财 K 线 |
| 资金流只有 120 日窗口 | `main_net_inflow` 覆盖率 29.8% | **Tushare `moneyflow`（2010 年起）** / CNEquity |

**首选组合**：Tushare Pro 2000 积分档（¥200/年）做 PIT 财报 + 估值 + 资金流回填，价量继续走腾讯/baostock 双源。
**架构最契合**：CNEquity——本地 Parquet、行级溯源、严格 PIT、保留退市股，与本项目事件溯源纪律天然对齐，且免费。
**不推荐**：TradingView（上一轮已排除）、Wind/Choice/iFinD（对本项目过重）。

---

## 1. 候选源横向对比

| 源 | 历史深度 | 覆盖 | PIT 财报 | 资金流历史 | 估值历史 | 成本 | 接入 |
|---|---|---|---|---|---|---|---|
| **Tushare Pro** | 日线全部历史；财报全部历史；资金流 2010 起 | 全 A + 退市股（`list_status=D`） | ✅ `fina_indicator` 带 `ann_date` 真实披露日 | ✅ `moneyflow` 2010 起（2000 积分）；DC 口径 2023-09-11 起（5000 积分） | ✅ `daily_basic` 含 PE/PB/PS/**股息率**/总市值，2000 积分起 | ¥200/年（2000 积分，200 次/分，日 10 万次） | Python SDK + HTTP |
| **CNEquity** | `cne init --profile full` 走长历史；默认档近 3 年 | 沪深京全市场，**保留退市股** | ✅ 按披露时点严格 PIT（`as_of`） | ✅ 资金流数据集（默认关闭，需配置打开） | ✅ `valuation_metrics` | 免费（Apache-2.0，基础采集零 Token） | `pip install cnequity`，Parquet + DuckLake + MCP |
| **AkShare / efinance** | 视上游；东财日线可回溯很长 | 全 A 最广（含宏观/另类） | ⚠️ 有财报接口但无统一 `ann_date` 契约 | ✅ 东财 120 日为主 | ⚠️ 多为当前截面 | 免费 | pip，纯爬虫聚合 |
| **Baostock（项目已用）** | 日线 1990 起，复权因子直给 | 全 A（**不含北交所**） | ⚠️ 季度指标有 `statDate`，**无真实披露日** | ❌ 无 | ✅ PE/PB/PS/PCF + 换手率（项目实测茅台 2016-01-04 起） | 免费 | Python TCP，非线程安全 |
| **聚宽 JQData / 米筐 RQData** | 全 A 全历史 | 全 A + 期货期权 | ✅ 平台自带 PIT 语义 | ✅ | ✅ | 聚宽试用 3 个月、专业版约 ¥9,800/年；米筐试用 15 天、正式版数万元 | Python SDK |
| **CSMAR / RESSET** | CSMAR 最早 1949；RESSET 1995 起 | 全 A，含退市/更名/上市状态变更 | ✅ 学术级 PIT | 部分 | ✅ | 高校/机构订阅为主 | Stata/R/Python 直调，非 daily API |
| **Wind / Choice / iFinD** | 完整 | 全品类 + 一致预期 | ✅ | ✅ | ✅ | Choice ¥0.6–1.8 万/年；iFinD ¥1.2–1.4 万；Wind ¥3.98 万起 | 终端插件 / Python API |

---

## 2. 逐字段覆盖矩阵（对照项目 21 字段）

| 项目字段 | 当前状态 | Tushare 能补什么 | CNEquity 能补什么 |
|---|---|---|---|
| `open/high/low/close/volume` | 100%，30 只 | 全 A、全部历史，配合 `adj_factor` 自算 hfq | `daily_bars` + `adj_factors`，原始价与复权因子分开存 |
| `pre_close` | 100% | `daily` 直接给 | 可由前一日 close 派生 |
| `amount` | 仅 58.6%（前 6 年 null） | ✅ `daily.amount` 全历史补齐 | ✅ 日线含成交额（Published 单位需在 schema 页核对：股 vs 手） |
| `returns` | 100% | 本地派生，无需源 | 本地派生 |
| `pe/pb/ps` | 100%（baostock，2016 起为主） | ✅ `daily_basic`，历史更长 | ✅ `valuation_metrics` |
| `market_cap` | 100%（构造值） | ✅ `daily_basic.total_mv/circ_mv`（单位：万元） | ✅ `valuation_metrics` |
| `turnover` | 58.6% | ✅ `daily_basic.turnover_rate` | 日线/估值数据集 |
| `roe` | 1.2%（818 个披露点） | ✅ `fina_indicator.roe` + `ann_date`，全历史 PIT | ✅ `financial_statement_items` 按披露时点 PIT |
| `gross_margin` | 1.2% | ✅ `fina_indicator.gross_margin` | 同上 |
| `yoy_revenue_growth` | 1.2% | ✅ `fina_indicator.or_yoy`（营收同比） | 同上 |
| `announce_date` | 1.2% | ✅ `fina_indicator.ann_date`（真实公告日，对齐纪律完全吻合） | ✅ 严格 PIT 语义 |
| `main_net_inflow` | 29.8%（120 日窗口） | ✅ `moneyflow.net_mf_amount`（万元，2010 起） | ✅ 资金流数据集（需配置打开） |
| `ev_ebitda` | 【废弃】，无源 | 🟢 **可复活**：`fina_indicator.ebitda` + `daily_basic.total_mv` 可构造 | 需核对财报字段是否含 EBITDA |
| `dividend_yield` | 【废弃】，百度估值无此字段 | 🟢 **可复活**：`daily_basic.dv_ratio` / `dv_ttm` 直接提供 | 需核对 |
| `northbound_net_flow` | 【废弃】，官方 2024-08-19 停个股级披露 | ❌ 无解（项目已认定不会恢复） | ❌ 同样无解 |

**这是本次调研最有价值的发现**：Tushare 的 `daily_basic` 直接提供股息率、`fina_indicator` 直接提供 EBITDA。项目在 v6.4 因"无数据源"标废弃的两个字段，`ev_ebitda` 和 `dividend_yield`（进而两个永远 NaN 的因子 `dividend_yield_rank`、`northbound_flow_intensity` 中的前者），技术上都可以复活。只有北向资金是政策性永久缺失。

---

## 3. 三个推荐组合

### 方案 A（推荐，低摩擦）：Tushare 2000 积分 + 现有价量双源

- **改什么**：新增 `tushare_source.py` 适配器（新 provider），只拉四类：PIT 财报、估值历史、资金流历史、成交额回填。价量继续用腾讯 K 线 + baostock。
- **标的池**：`--codes` 扩到 100~300 只（中证 500 成分或全 A 分层抽样），历史仍从 2014-12 起。
- **成本**：¥200/年。
- **收益**：一次补齐 PIT 财报深度、长历史资金流、两个废弃字段复活、成交额全程。
- **风险**：`moneyflow` 是 Tushare 自产口径（主动买卖单统计），与项目现在使用的东财 `push2his/fflow/daykline` **不等价**——项目此前已因新浪资金流与东财 f52 口径不等价（33/120 对反向）而拒接新浪。换资金流源必须先做**同标的同日重叠期方向一致性标定**，不能直接混用。

### 方案 B（架构最契合）：CNEquity 作本地数据湖底座

- **改什么**：`cne init --profile full` 建本地 Parquet 湖，项目 fused 直接读湖导出，替换现有多源拼接脚本。
- **优势**：每行带 `source` / `data_version` / `fetched_at`，与项目"append-only 事件流是事实源"纪律同构；版本化股票池保留退市股，直接解决幸存者偏差；严格 PIT 财报按披露时点，与项目 `announce_date` 纪律一致；MCP 原生，可给 Agent 直接查。
- **成本**：免费，但首次全市场初始化需数小时，`full` 档历史深度和具体字段需实测确认（文档标注 0.x，v0.25.0 起湖目录为唯一存储，旧湖升级有断代）。
- **适合**：如果你打算长期迭代这个项目，想把数据治理一并纳入现有事件溯源体系，这个方案的边际收益最大。

### 方案 C（零预算过渡）：只扩池，不换源

- 用 `fetch_12y_history.py --codes ...` 把 30 只扩到 100 只，价量/估值走现有腾讯 + baostock，财报继续智兔。
- 财报 PIT 和资金流深度问题依旧存在，但**价量类因子（动量/波动/流动性）的截面宽度瓶颈立刻缓解**——这是当前 Sharpe 为负的最直接原因之一。
- 适合：想先验证"扩截面是否真的能挖出正 IC 因子"，再决定是否花钱换源。

---

## 4. 必须注意的项目纪律影响

1. **新 provider = 新 config 段 = 评分不可跨段比较**。项目 v6.0 规定 provider + 服务端版本进指纹、按角色切只走冻结路由表、禁止静默 fallback。接入 Tushare/CNEquity 后，历史评分与新评分不在同一段，基线要重跑，不能混着算 IC。
2. **契约层冻结**：加字段（复活 `ev_ebitda` / `dividend_yield`）必须人工改 `contract.py` 的 `FieldSpec` + `library.py` 的 `FeatureSpec`，Agent/LLM 不得自行改。同时 `DEPRECATED_FEATURES` 要相应移除，并同步 `README.md` / 设计文档。
3. **数据源溯源责任在用户**（2026-11-29 决策）：项目不负责外部数据合规性，Tushare 积分账号、CNEquity 上游许可都由使用者自行承担。
4. **只认 fused 单表**：无论接哪个源，最终仍要归一到 `fused` 的 21 列契约，不得让下游直接读多张 L1 表。
5. **幸存者偏差**：扩池时股票池要按**历史时点**取（如 Tushare `stock_basic(list_status='L','D')` + `list_date`），不能用今天还在交易的名单代替过去，否则回测虚高。

---

## 5. 落地顺序建议

1. **先做方案 C 的实测**：扩到 100 只，跑一次 `run_min_kernel`，看 OOS IC/Sharpe 是否从 -0.677 改善。这是最便宜的验证，能判断"截面宽度"到底是不是主因。
2. **如果 IC 改善但财报/资金流因子仍空** → 上方案 A，先补 PIT 财报和估值，资金流做重叠期标定后再接。
3. **如果打算长期做** → 并行评估方案 B，用 CNEquity 把落盘/溯源/PIT 一次性做对，避免继续堆补丁。
4. 任何方案落地后：更新 `docs/factor_mining_implementation_plan.md`、根目录 `README.md`、`.workbuddy/memory/YYYY-MM-DD.md`（项目既定同步纪律）。

---

## 6. 参考来源

- Tushare 权限表：`https://tushare.pro/document/2?doc_id=290`、`https://tushare.pro/document/1?doc_id=108`
- Tushare 财务指标字段：`https://tushare.pro/document/2?doc_id=79`
- Tushare 资金流：`moneyflow` 2010 起 / `moneyflow_dc` 2023-09-11 起，2000 / 5000 积分
- CNEquity：`https://github.com/rootSunc/CNEquity`（86 数据集、行级溯源、严格 PIT、保留退市股、MCP）
- AkShare `stock_zh_a_hist`：东财日线，含成交额/换手率，支持 hfq/qfq
- Baostock：日线 1990 起、复权因子直给、不含北交所
- CSMAR / RESSET：高校订阅，学术级 PIT 与退市/更名历史
- 腾讯云《A股数据源和 API 怎么选？(2026 全景选型指南)》、同花顺《金融数据终端"四强"逐鹿 AI 新战场》(2026-01-29)
