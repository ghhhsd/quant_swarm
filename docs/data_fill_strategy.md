# 数据补全策略：免费额度能否覆盖「历史回补 + 每日增量」

> 版本：v6.24 方案稿（未实施）
> 日期：2026-12-04
> 结论：**能满足，但原设想的工具选错了。补全市场历史不该用 Wind/iFinD，应用同花顺 Market Dumps。**

---

## 0. 一句话结论

| 问题 | 回答 |
|---|---|
| 用免费额度补历史 + 免费方法每日增量，可行吗？ | **可行**，且成本比预想低一个数量级（3 次请求 vs 数千次） |
| 该用 Wind/iFinD 补历史吗？ | **不该**。它们是单只接口，补全市场需 5,623 次调用 |
| FTShare 被放弃了吗？ | **没有**。它是 fused 主链路的活跃源，供 `market_cap` + `main_net_inflow` |
| 同花顺免费档能拿到 dump 吗？ | **能，而且不存在"免费档"概念**——fuyao 不限累计调用次数，dump 就在免费服务里。**要区分 fuyao 与 iFinD MCP 两套不同产品（§2.5）** |

---

## 1. 关键纠正：补历史不是「额度问题」，是「接口形态问题」

原设想假定 Wind/iFinD 的免费额度是瓶颈。实测后发现真正的瓶颈是**调用粒度**：

| 接口 | 粒度 | 补全市场 5,623 只 10 年 |
|---|---|---|
| Wind `get_stock_kline` | **单只**/次，返回 ~3,141 行 | **5,623 次调用** |
| iFinD `security_highfreq_quotes` | 明确「**不支持历史数据查询**」 | **不可用** |
| 同花顺 `/api/dump/market-dumps/daily-k` | **全市场**/次，返回 ~945 万行 | **1 次调用** |

**这就是全部差距：O(N) 与 O(1)。**

### 1.1 Wind 实测（600519，2014-01-01 ~ 2026-12-03，日K，后复权）

```
行数: 3141        起始: 2014-01-02   结束: 2026-12-03
字段: TIME OPEN MATCH HIGH LOW TURNOVER VOLUME CHANGEHANDRATE AVPRICE
单位: 价格=元, TURNOVER=元, VOLUME=股
volume 空值: 0    （issusp=1 含停牌）
返回体积: 394,034 字符 ≈ 9.8 万 tokens
```

数据质量**很好**（含成交额、换手率、可含停牌、三种复权态），但：

- `windcode` 契约明确为单只，**不支持逗号分隔**
- 单次返回 9.8 万 tokens，走 Agent 上下文时 100 只即 980 万 tokens
- 官方 CLI `node scripts/cli.mjs call stock_data get_stock_kline '<json>'` 可绕开上下文程序化调用，但调用次数仍是 O(N)
- 日额度 1,000 积分（约 15 积分/次 → 实际约 60~130 次/日），100 只需 1~2 天，5,623 只需 **一个多月**

### 1.2 iFinD 实测

`security_highfreq_quotes` 契约原文：「**仅支持交易日日内数据查询，不支持历史数据查询**」。

即 iFinD MCP 无法回补历史日线。它真正的价值在**属性时点查询**（已验证：`所属申万行业(2014)` + 截止日 `20050601` → 正确返回"钢铁"，2005 年起可查，批量 10 只/次成功）。

---

## 2. 新发现：同花顺 Market Dumps（决定性）

`fuyao.aicubes.cn` 是**独立开放平台**（区别于需终端授权的 `api-mcp.51ifind.com`），提供 REST API + CLI + Python SDK + 本地 DuckDB。

三个 dump 端点（实测 HTTP 200，无 key 返回 `code=2003 Missing X-api-key`）：

| 端点 | 内容 | 规模 | 用途 |
|---|---|---|---|
| `GET /api/dump/market-dumps/daily-k/download-url` | 全市场 **10 年**日K（未复权） | **1,031 万行 / 172.85 MB / 5,571 只** | **首次全量** |
| `GET /api/dump/market-dumps/daily-k-10d/download-url` | 全市场最近 **10 交易日** | ~25 万行 / 1.03 MB | **日常增量** |
| `GET /api/dump/market-dumps/adjustment-factors/download-url` | 全市场复权事件（分红/送股/配股） | 0.28 MB | **复权因子** |

> 规模为第三方实测值（2026-10-06，下载耗时 20.7 秒 / 1.2 秒 / 0.6 秒），非文档估算。

### 2.1 Parquet Schema（日K）

```
thscode            string   600519.SH
currency           string   CNY
interval           string   1d
adjusted           string   none（未复权）
date_ms            long     毫秒，Asia/Shanghai 零点
open/high/low/close number  原始货币
volume             number   股
turnover           number   元
```

字段与项目契约高度吻合：`volume` 单位是**股**（不用 ×100）、`turnover` 是**元**（不用换算）、`date_ms` 需转 Date。

### 2.2 复权因子 Schema

```
thscode, ticker, ex_date_ms,
dividend_per_share   每股现金分红(税前)
per_share_bonus      每股送股比例
allotment_ratio      配股比例
allotment_price      配股价格
```

**这意味着复权可以自己算**，且是「原始事件」而非「厂商黑箱因子」—— 比直接取复权价更可审计，能对上 v6.23 的复权审计级缺口。

### 2.3 官方警告（值得照做）

> 「不要用逐只 `prices-historical` 拉全市场——全市场约 5000+ 只票，逐只调需数千次 HTTP 请求，用本端点 3 次请求即可完成。」

这句话直接否定了原设想的技术路线，出自官方文档。

### 2.4 额度真相：不存在「免费档」，因为它本来就免费

官方文档 `llms-full.txt` 原文（两处重复表述）：

> 「**本服务当前不限制累计调用次数。** 为保障服务稳定性，请根据业务场景合理控制请求频率，避免短时间内集中或高并发调用。服务可能依据实时负载动态调整限流策略；HTTP 429 响应或 `code=4001` 均表示触发限流。」

关键结论：

- 文档通篇**没有**「收费 / 免费 / 价格 / 套餐 / 计费」任何字样 → **fuyao 不是按档位卖的**
- 获取方式：同花顺账号登录 `fuyao.aicubes.cn` → `/admin` 创建 API Key（**只显示一次**）
- 限流是**动态的**，无公开 QPS 数值，超限返回 `code=4001`；第三方实测 97 个端点、200+ 次请求**全程无限流**
- ⚠️ 仍需确认的一点：`code=2003` = 「API Key 无权访问该 capability，请联系管理员开通对应权限」。
  dump 端点是否默认开通、还是需单独申请，文档未明示 → **唯一待实测项**

### 2.5 必须区分：同花顺的两套服务不是一回事

这是「免费档拿不到 dump」这个疑问的根源——dump 根本不在付费墙后面，因为它在**另一个产品**里。

| | **fuyao.aicubes.cn**（扶摇 / 金融数据服务） | **iFinD MCP**（WorkBuddy 连接器） |
|---|---|---|
| 端点 | `fuyao.aicubes.cn/api/**` | `api-mcp.51ifind.com:8643` |
| 鉴权 | `X-api-key`（自签） | OAuth 授权 |
| 计费 | **不限累计调用次数** | 注册赠 **2,000 积分**（总量，用完充值） |
| 档位 | 无档位概念 | 基础版 ¥40/3,000 次、专业版 ¥99/8,000 次、旗舰版 ¥199/20,000 次 |
| **dump** | ✅ **在此** | ❌ 不在 |
| 强项 | 全市场价量底座 + 财报三表 | 题材/概念分类、时点行业查询 |

**结论：要 dump 不需要升级任何档位，需要的是把 Key 签在 fuyao 而不是 iFinD。**

### 2.6 三个必须提前知道的坑（第三方实测，非文档披露）

| 坑 | 证据 | 后果 |
|---|---|---|
| **`report_date_ms` 系统性晚一年** | 茅台 2023 年报真实披露 2024-04-03，接口返回 **2025-04-03**；2022 年报 2023-04-01 → 返回 2024-04-03；2021 年报 2022-03-31 → 返回 2023-03-31。平安银行、五粮液同规律 | ⚠️ **绝不能用它做 PIT**，等于让模型提前一年看到财报。项目继续用智兔 `plrq` |
| **不覆盖已退市股票** | 抽样 60 只，13 只 `code=1002 Unknown thscode`，均为已退市（300186 / 000673 / 600762） | 幸存者偏差仍在，须巨潮 + TDX 补 |
| **财务指标只回溯到 2012** | 2012 及以后正常，2010 及更早返回 `code=5003` | 财报只能「并存拼接」，不能替换（项目现有 baostock/智兔 到 2001/1989） |

### 2.7 已知边界

- 历史深度 **约 10 年，滚动窗口**（实测 2016-10-09 ~ 2026-09-29）。项目现有 2014-12 起 → **前约 2 年仍需智兔**
- 预签名 URL 有效期约 **5 分钟**（拿到立即下载，不可缓存复用）
- `daily-k-10d` 内日期与本地重叠，入库须按 `(thscode, date_ms)` UPSERT
- 本地落后 >7 交易日时应改用全量 `daily-k` 刷新
- 数据为**不复权**，须配 `adjustment-factors` 自算；单看原始价会有 0.058% 行涨跌幅超 ±21%（除权所致，非脏数据）
- 结构质量实测：缺失率 0.000%、零值率 0.000%、OHLC 勾稽 1,031 万行 **0 违例**、主键重复 **0 行**

---

## 3. FTShare 现状：未被放弃

代码与运行证据：

- `src/quant_ingest/ftshare_source.py`（活跃，v5.11 接入）
- `scripts/fetch_incremental.py:139-143` 每次增量都实例化 `FTShareDataSource`，拉 `valuation` + `flow`
- 融合字典键：`ftshare_valuation` / `ftshare_capital_flow`

职责（不可替代）：

| 表 | 提供字段 | 说明 |
|---|---|---|
| `ftshare_valuation` | `market_cap` | **唯一补到 2014-12 的估值源**；PE/PB/PS 因「先到先得」让位 baostock，故实际只贡献市值 |
| `ftshare_capital_flow` | `main_net_inflow` | 主力净流入，项目唯一资金流来源 |

纪律约束（已写入 `ftshare_source.py` 头部与 `docs/factor_mining_implementation_plan.md §24`）：

> 「FTShare 是"随用随查"代理，只能用于一次性导入落 L1，不得在 Orchestrator 运行时直连。」

它的问题不是「被放弃」，而是「深度不足」：估值只到 2018（后经 `build_market_cap.py` 用股本×价格构造扩到 2014-12），资金流只到 2024。

---

## 4. 数据现状基线（实测）

| 表 | 分区数 | 覆盖区间 | 末分区行数 | 标的数 |
|---|---|---|---|---|
| `fused` | 2,919 | 2014-12-01 ~ 2026-12-03 | 30 | **30** |
| `fused_hfq` | 2,915 | 2014-12-01 ~ 2026-11-27 | 30 | 30 |
| `fused_zhitu` | 2,915 | 2014-12-01 ~ 2026-11-27 | 1 | 30 |
| `fused_100_exp` | 2,917 | 2014-12-01 ~ 2026-12-01 | **2** | 100（未跑完） |

`fused` 21 列：`date asset open close high low volume returns pre_close amount turnover pe_ratio pb_ratio ps_ratio market_cap announce_date report_date roe gross_margin yoy_revenue_growth main_net_inflow`

**核心矛盾：主线只有 30 只，而 `universe_100.txt` 是 100 只、全市场 5,623 只。`fused_100_exp` 末分区只剩 2 行，说明 100 只扩池实验跑到一半就断了。**

这才是���补全」真正要解决的问题——不是历史长度（已有 12 年），是**截面宽度（30 → 5,623）**。

---

## 5. 推荐架构：三层分工

### 层 1：运行时可直连（可写 provider，进每日流水线）

| 源 | 职责 | 调用成本 | 额度 |
|---|---|---|---|
| **同花顺 dump** | **全市场日线基底 + 复权事件** | 全量 3 次 / 增量 1 次/日 | 待验证 |
| 智兔 | PIT 财报（`plrq` 披露日）+ 深度前推至 2014 | 100 只 × 3 次/日 | 免费 200/日 ⚠️ |
| 巨潮 | ST/退市状态机、分红法定依据 | 1 次/只（一次性） | 免费无限 |
| FTShare | `market_cap` + `main_net_inflow` | 已在跑 | 现有额度 |
| TDX 盘后包 | 交叉校验（免费无限，5.3 年） | 1 包/日 16 秒 | 免费无限 |

### 层 2：一次性导出（MCP/CLI，不进流水线）

| 源 | 导出内容 | 调用量 |
|---|---|---|
| **Wind (AIFin)** | 行业分类历史、指数成分、一致预期 | 100~300 次（分批多日） |
| **iFinD** | 行业时点归属（申万 2014 版回填） | 10 只/次 → 100 只仅 10 次 |
| 选股魔方 | 股本变动（带原因）、分红明细、一致预期 | 分页 |
| NeoData | 宏观（须用 `publish_date` 做 PIT） | 几十次 |

导出后**固化为静态 parquet**，流水线只读本地文件。

### 层 3：明确不做

指数成分历史（无源）、分钟/tick（智兔扩能包需询价）、Level-2、行业真实历史分类体系（只有 2014 版回填）。

---

## 6. 关键数字：为什么这个方案能成

### 6.1 历史补全

| 方案 | 请求数 | 耗时 | 覆盖 | 复权 |
|---|---|---|---|---|
| 智兔免费版（100 只） | 400 | 2 天 | 100 只 / 12 年 | ✅ 等比 |
| 智兔免费版（全市场） | 22,000 | **110 天** | 5,623 只 | ✅ |
| TDX 盘后包 | 1,270 包 | 3.2 小时 | 5,623 只 / 5.3 年 | ❌ 需外部 |
| **同花顺 daily-k** | **1** | **数分钟** | **5,623 只 / 10 年** | 需自算（有事件表） |

### 6.2 每日增量

| 方案 | 每日请求数 | 是否超免费额度 |
|---|---|---|
| 智兔免费版（100 只 × 3 次） | **300** | **❌ 超 200/日上限** |
| 智兔免费版（30 只 × 3 次） | 90 | ✅ 勉强 |
| TDX 盘后包 | 1 | ✅ 无限 |
| **同花顺 daily-k-10d** | **1** | ✅ 与标的数无关 |

**这是原设想最大的隐患**：智兔免费版 200 次/日，扩到 100 只后每天需 300 次，**逐日增量必然失败**。而同花顺 dump 把增量成本压到常数 1 次——**这是唯一能支撑 5,623 只每日更新的免费路径**。

---

## 7. 结论与剩余待验证项

**「免费档能否拿到 dump」这个问题本身基于一个错误前提**——它假定 dump 在付费墙后面。

实际情况：fuyao 不设档位、不限累计调用次数、dump 就在免费服务里。**不需要"想办法"，需要的是把 Key 签在 fuyao 而不是 iFinD。**

已验证（官方原文 + 第三方实测双重确认）：

- ✅ 官方文档明写「本服务当前不限制累计调用次数」
- ✅ 三个 dump 端点真实存在且可用（`daily-k` 172.85 MB / 1,031 万行 / 5,571 只）
- ✅ 数据质量：缺失 0.000%、OHLC 勾稽 0 违例、主键 0 重复
- ✅ 与独立源逐值对拍：四价 **99.96% 完全相等**

剩余待实测（唯一一项，5 分钟）：

`code=2003` 表示「API Key 无权访问该 capability，请联系管理员开通对应权限」。dump 是否默认开通、还是需在管理页单独勾选，文档未明示。

验证脚本：

```bash
# 1. 同花顺账号登录 https://fuyao.aicubes.cn/admin 创建 API Key（只显示一次）
export THS_KEY="<your-key>"

# 2. 探测 dump 权限
for k in daily-k daily-k-10d adjustment-factors; do
  echo "--- $k ---"
  curl -s --max-time 30 \
    "https://fuyao.aicubes.cn/api/dump/market-dumps/$k/download-url" \
    -H "X-api-key: $THS_KEY" | head -c 300; echo
done
```

判定：

| 返回 | 含义 | 下一步 |
|---|---|---|
| `code=0` + `presigned_url` | **方案成立，零成本** | 直接跑 P0-2 |
| `code=2003` | capability 未开通 | 管理页找开通入口，或联系站方 |
| `code=2001` | Key 无效/未传 | 检查 header |

---

## 8. 实施顺序

| 阶段 | 内容 | 前置 | 验收 |
|---|---|---|---|
| **P0-0** | 取同花顺 key，实测 3 个 dump 端点 | 无 | `code=0` 拿到 presigned_url |
| **P0-1** | 巨潮 ST/退市状态机 → 修 `filter_universe` | 无 | 000898 在 2013-03-28~2014-04-09 为 ST |
| **P0-2** | 同花顺 dump → 全市场 10 年基底落盘 | P0-0 | 5,623 只 × 10 年，`(thscode,date_ms)` 唯一 |
| **P0-3** | 用 `adjustment-factors` 算后复权，与 `fused_hfq` 对拍 | P0-2 | 600519 后复权价误差 <0.1% |
| **P1** | 智兔补 2014-2015 两年 + PIT 财报 | P0-2 | `announce_date` 非空率 |
| **P2** | 扩池回测，看 OOS IC/Sharpe 是否从 -0.677 改善 | P0-1/2/3 | 对比实验 |

**顺序不可颠倒**：P0-1 必须先于任何扩池回测，否则 ST 股按 ±10% 撮合，结果不可信。

---

## 9. 实施结果（2026-12-04，已完成）

用户提供 key 后，P0-0 与 P0-2 已落地。**截面宽度 30 → 5,583 打通。**

### 9.1 dump 落盘

`scripts/fetch_ths_dump.py`（新增）→ `D:\quant_data\raw\ths_dump\2026-12-04\`

| 文件 | 大小 | 耗时 | 内容 |
|---|---|---|---|
| `daily-k.parquet` | **174.87 MB** | 143.9 s | **10,435,500 行 / 5,583 标的 / 2,428 天 / 2016-12-05~2026-12-03** |
| `daily-k-10d.parquet` | 1.00 MB | 8.4 s | 近 10 交易日 |
| `adjustment-factors.parquet` | 0.29 MB | 0.4 s | 57,934 条复权事件 / 5,444 标的 |

质量校验（实测复现第三方结论）：

- 主键 `(thscode, date_ms)` 重复 **0 行**
- OHLCV+amount 六字段 缺失 **0** / 零值 **0** / 负值 **0**
- OHLC 勾稽 7 项（high≥low/open/close、low≤open/close、价格>0）违例 **0**
- 均价物理约束 `turnover/volume ∈ [low, high]` 越界率 **0.0106%**（1,103/1,043 万，容差 1%）
- 每日标的数：中位 4,438 / 最少 2,574（2016 牛市后）/ 最新 5,576

### 9.2 全市场基底 market_daily

`scripts/build_market_daily.py`（新增）→ `D:\quant_data\parquet\market_daily\`

```
2,428 个 date=* 分区 | 10,435,500 行 | 5,583 标的 | 2016-12-05 ~ 2026-12-03
列: date asset open high low close raw_close volume amount pre_close returns
构建耗时: 25 秒
```

与 fused 的 30 只对拍：

| 字段 | 一致率 |
|---|---|
| volume 同日 == | **99.98%** |
| amount 同日 == | **100.00%** |
| returns 绝对差中位 | 5.1e-4（p95 8.2e-3） |

**极端收益率（|r|>70% 或 >5.0）行数 = 0** —— 这是复权正确性的强证据：
若复权错，每个除权日都会出现假暴跌。

### 9.3 复权模块

`src/quant_ingest/adjust.py`（新增，向量化）

项目此前**没有自己的复权实现**，依赖智兔 `fr` 与腾讯 `qfq`（后者有负价坑）。
现在用「原始价 + 除权事件」自行推导，口径可审计。

**关键约束（写进模块 docstring）**：10 年滚动窗口下**只能用后复权**。
同花顺 dump 只给约 10 年，窗口起点之前的事件算不出前收盘价，前复权无法自洽重建；
后复权只依赖窗口内已发生事件。两者对**收益率**等价，对价格绝对水平不等价。

事件使用 35,611 / 跳过 22,323（跳过 = 窗口起点前 或 比率越界，不静默猜测）。

配套测试 `test_adjust.py` 14 项 + `test_parquet_date_filter.py` 5 项。

### 9.4 三个必须知道的问题

**① `date_ms` 时区陷阱（已澄清，非数据问题）**

`date_ms` 是 Asia/Shanghai 零点的 epoch 毫秒，即 UTC 前一日 16:00。
用 `date_ms // 86400000` 转日期会**整体早一天**，从而把正确的数据误判成
「成交量错位一日」（首轮排查一度得出 100% 错位的错误结论）。
正确做法：`(date_ms + 8*3600*1000) // 86400000`。已写进两个脚本的注释。

**② fused 主表 4 只标的在 2026-11-30 发生复权基准切换（真 bug，未修）**

单日价格「腰斩」但 `returns` 正常，属价格列与收益率列不同源：

| 标的 | 2026-11-29 close | 2026-11-30 close | 比值 |
|---|---|---|---|
| 600519.SH | 10,089.415 | 1,465.5 | 0.145 |
| 600183.SH | — | 74.84 | 0.137 |
| 600036.SH | — | 41.99 | 0.185 |
| 300394.SZ | — | 163.27 | 0.081 |

即这 4 只此前是**后复权**价，2026-11-30 起切回**原始价**；其余 26 只是前复权。
推测成因：`unify_fused_hfq.py --promote` 只覆盖了部分标的。
影响：这 4 只任何基于 close 的因子（动量/均线/波动）在跨越该日时会假暴跌 85%。
`fused_hfq` 表另有 5 只末期比值偏离 1（300394/600183/600519/600036/300750），同源。

**未擅自修改主表**——会改变 `data_version_hash` 并影响历史回测可比性。
两条路径：① 用 `market_daily` 作为新基底绕过；② 单独跑修复脚本后重算指纹。

**已按路径①解决（2026-12-05 验证）**：扩池主表 `fused_full` / `market_daily_full`
用自研 `adjust.py` 基于全历史事件从头重建后复权，这 4 只在 2026-11-30 前后
`close / raw_close` 比值稳定（600519 约 1.88 / 600183 约 3.02 / 600036 约 2.08 /
300394 约 13.94），无价格台阶，最大单日收益均在涨跌停范围内。
旧 `fused` 表保持原样以维持既有 `data_version_hash` 可比性；
新回测一律用 `fused_full`，避免触碰该 bug。

**③ `load_panel_from_parquet` 字符串日期过滤失效（已修）**

`parquet_source.py:66` 原用 `pl.lit("2026-12-01")` 直接与 Date 类型分区列比较，
抛 `InvalidOperationError`。**fused 与 market_daily 都受影响**，即既有 bug。
已改为按列实际 dtype 归一后再比较，并补 5 项回归测试。

### 9.5 当前可用状态

```python
from quant_swarm.orchestration.data_loading import load_panel_from_parquet
lp = load_panel_from_parquet('market_daily', start_date='2026-11-01', end_date='2026-11-30')
# → 21 天 x 5,578 标的
```

历史验收（v6.24 当时）：962 → **981 passed / 2 skipped**。本文件不声明现行测试基线，以 `docs/test_baseline.json` 为单一真相源。

### 9.6 每日增量：一条命令

`scripts/run_ths_daily.py` → 下载最新 dump 并重建 `market_daily`。

```bash
export THS_KEY=<your-key>
python scripts/run_ths_daily.py            # 下载 + 重建
python scripts/run_ths_daily.py --skip-fetch   # 只用已有 dump 重建
python scripts/run_ths_daily.py --check        # 只看近 5 日新鲜度
```

**为什么每天全量重建，而不是跑增量**：后复权因子是"从窗口起点到当日全部事件累乘"，
增量需要持久化因子状态；一旦状态漂移，整段历史价格会静默错位且极难发现。
全量重建实测量级 = 下载 144 s（174 MB）+ 构建 25 s ≈ **3 分钟**，
换来「无状态、可重跑、结果只取决于输入」。分区写入幂等（已存在则跳过），
单次重跑实测 12 秒。

若日后带宽成为瓶颈，可改 `daily-k-10d`（1 MB / 8 秒）只刷最近分区，
但必须保留全量重建兜底——官方也建议本地落后 > 7 交易日时回全量。

建议挂每日收盘后（约 17:30 之后，官方 T+1 更新）。

### 9.7 巨潮 ST 状态机（已完成，扩池回测前置）

`quant_ingest/cninfo_source.py` + `scripts/fetch_st_intervals.py`

解决 v6.23 M3 的静默失效：`is_st` 取的是 baostock `code_name` 的**今日快照**，
今天不叫 ST 的股票全历史都被判为 False。实测 100 只池里 10 只曾 ST，
这些区间内涨跌幅限制为 ±5%，按 ±10% 撮合会污染回测。

**必须三路查询，只用 category 会漏事件**：

| 查询方式 | 000898 | 600871 | 说明 |
|---|---|---|---|
| `category=category_tbclts_szsh` | 2 条 | **1 条** | 分类覆盖不全，600871 的 2019 年撤销公告不在其中 |
| `searchkey=退市风险警示` | — | 12 条 | 覆盖更全，但混入过程性公告 |
| 三路合并去重 | 3 条 | 12 条 | 本实现 |

**三个实测踩到的坑**（都已写成测试用例）：

| 坑 | 实例 | 处理 |
|---|---|---|
| 异体字 | 000967 用「**撤**消」而非「撤销」 | 退出词表含 撤销/撤消/摘帽 |
| 过程性公告 | 000898 有 2014-03-31「**申请**撤销」+ 2014-04-09「撤销」 | 「申请」「将被」列入噪音，只认正式公告 |
| 复合事件 | 002157「撤销 A 暨**继续被实施** B」 | 净效果仍 ST，不产生退出 |

实测 100 只池结果：**10 只曾 ST / 13 个区间**，无 open-ended 区间。

关键对拍：

| 标的 | 本实现区间 | 真值 |
|---|---|---|
| 000898 鞍钢 | 2013-03-28 ~ 2014-04-09 | ✓（只认 04-09 正式撤销，不认 03-31 申请） |
| 002157 正邦 | 2023-04-29 ~ 2024-06-08 | ✓（年报后即 ST，重整叠加不重置起点） |
| 600871 石化油服 | 2014-03-28~2015-03-30 + 2018-03-28~2019-04-01 | ✓ 两段完整 |
| 600519 茅台 | 无 | ✓ 无假阳性 |

落盘：`raw/st_cninfo/{date}/announcements.parquet`（原始公告，可审计）
+ `parquet/st_intervals/data.parquet`（区间表 asset/start_date/end_date/flag）。

成本：单只 3 次请求 × 约 0.3 s ≈ 0.9 s。100 只约 2 分钟；**全市场 5,583 只约 84 分钟**，建议低峰期跑，失败不重试（failed 写进 manifest 供补跑）。

### 9.8 尚未完成

| 项 | 状态 | 说明 |
|---|---|---|
| ST 接入 filter_universe | **已完成** | `filter_universe(st_intervals=...)` 逐日判定；单源/多源加载器自动加载（FTShare 表优先，巨潮表兜底）。静态 `is_st` 降级为兜底；指纹覆盖过滤后数据。真实数据验证：2024 年剔除 22,892 行 / 1.79%。全量 1,026 passed |
| 全市场 ST 拉取 | **已完成** | FTShare `ft_v1_stock_st_history` 替代巨潮公告解析：112 批 / 1,765 段 / 827 只（1998-04-29~2026-12-02），落盘 `parquet/st_intervals_ftshare/data.parquet`。比巨潮版（716 只 / 1,013 段）更完整，000670 多出 2 段正是巨潮分页漏抓。详见 §9.11 |
| 深度字段扩池 | 进行中 | 估值 2018 起 / 资金流 2024 起经 FTShare 免费通道全市场拉取中；资金流 5,583 只 / 3,614,556 行已落盘，估值重拉中（裸码 bug 已修） |
| 2014-12~2016-12 两年 | **已补齐** | 经历史批量接口回补到 2010-01-04（见 §9.10），全历史面板 `market_daily_full` 已落盘 |
| fused 4 只基准断裂 | **已绕过** | 旧 `fused` 表保留原样维持指纹可比性；扩池回测用 `fused_full`，自研复权从头重建，4 只在 2026-11-30 无台阶（见 9.4②） |
| 自动调度 | **已挂** | automation `787eba47`：工作日 18:30 跑 `run_ths_daily.py`，自动从 .env 读 THS_KEY（已 gitignore），下载 dump + 重建 market_daily + 新鲜度自检。深度字段为静态回补产物，不纳入日更 |

### 9.9 同花顺完整文档带来的两条新通道（2026-12-04）

来源：<https://fuyao.aicubes.cn/llms-full.txt>（用户提供的官方聚合文档）。
核对后确认的信息：

1. **限流政策**：「本服务当前不限制累计调用次数」，仅约束瞬时并发；
   HTTP 429 或 `code=4001` 表示触发限流，应降频而非立即重试。
2. **Market Dumps 仅三种**（与现有 `fetch_ths_dump.py` 完全一致）：
   `daily-k`（10 年）、`daily-k-10d`（近 10 交易日）、
   `adjustment-factors`（全历史复权因子）。**没有估值/财务 dump**。
3. **原生批量查询**（此前未掌握）：
   - `/api/a-share/prices/historical-batch`：单次 10 个代码，任意 10 自然年窗口，
     `adjust=none/forward/backward`；
   - `/api/a-share/financials/{income-statements,balance-sheets,cash-flow-statements}-batch`：
     单次 10 个代码，多期报表；另有 `/api/a-share/financials/indicators`
     覆盖成长/盈利/偿债/营运/现金流五类指标。
   以上均为零成本，可作为深度字段补池路径。

实测（新 key，2026-12-04）：一次批量请求取 600519.SH + 000001.SZ 的
2010-01-01~2019-12-31 不复权日线，分别返回 2,425 / 2,361 根，
最早 `date_ms=1262534400000`（2010-01-04），证实滚动 dump 之外的历史可取。

据此新增：

- `scripts/fetch_ths_early_history.py`：5,583 只 × 2010-01-01~2016-12-31
  不复权日线，10 只/批、每 50 批 checkpoint，失败批次写 manifest。
  取 `adjust=none` 而非 `backward`——本项目后复权由自研
  `quant_ingest/adjust.py` 基于同花顺全历史复权因子事件生成
  （因子最早 1991-02-25），用上游 backward 会引入第二套口径。
- `scripts/build_fused_all.py`：以 `market_daily` 为基底，
  `fused` 的 11 个深度字段按 (date, asset) 稀疏左连接，
  按年分块落盘 `parquet/fused_all`：10,435,500 行 / 5,583 只 / 11 年。
  **深度字段覆盖率仍是 30/5,583，不可宣称估值数据已补齐。**
  质量抽检：5,583 只 / 2016-12-05~2026-12-03，`|returns|>50%` 共 22 行
  （占 0.0002%），多为 IPO 首日与重组；少数复权异常
  （如 600734.SH 2022-02-15 close=4.515 / raw_close=1.29），
  未擅自改写，留待逐案核对。
- `orchestration/run_min_kernel.py` 新增 `base_source_id` 参数，
  可切到 `fused_all` 做扩池对照；默认仍为 `fused`（30 只），
  避免默认值变化影响既有回测指纹。

关键取舍：`docs/factor_mining_implementation_plan.md` 记录过 100 只扩池
Sharpe 从 0.760 降到 0.686，根因是新增 70 只市值/资金流覆盖为 0。
因此 `fused_all` 只解决「样本量」，不解决「因子覆盖」；
扩池回测若仍用价值类因子，预期不会改善，需先走上面的财报批量通道补字段。

### 9.10 全历史回补完成与宽度效应实测（2026-12-04）

- `scripts/fetch_ths_early_history.py` 跑完：558 批 / 0 失败 /
  **3,507,018 根 2010-01-01~2016-12-31 不复权日线**。
  后 100 余批返回空组，是清单中的已退市/未上市代码，属预期。
- `scripts/build_market_daily_full.py`：早期回补 + `market_daily` 重叠去重，
  **13,905,816 行 / 5,583 只 / 4,108 天 / 2010-01-04~2026-12-03**；
  用全窗口事件一次性重建 bqfq（事件用 47,416 / 跳过 10,518）。
  跨 2016-12-05 拼接点最大单日收益 10.1%，无价格台阶。
  质量：`close<=0` 0 行；`|returns|>50%` 34 行（IPO/重组为主）。
- `scripts/build_fused_all.py` 增加 `--base/--out`，以 `market_daily_full`
  为基底生成 `fused_full`（13,905,816 行 / 5,583 只 / 22 列）。
- `scripts/eval_breadth_ic.py`：20 日动量 vs 次日收益的横截面 Rank IC 对照。
  全市场 IC 均值 **-0.0402**、标准差 **0.1593**（4,087 天）；
  原 30 只 IC 均值 -0.0158、标准差 0.3241 → **IC 波动下降 50.9%**。
  注意：动量均值仍为负（A 股短期反转），本对照只证明「截面拓宽显著降低噪声」，
  不等于"扩池必然提高收益"；价值类因子仍受深度字段覆盖率约束。

---

### 9.11 FTShare 结构化 ST 历史替代巨潮公告解析（2026-12-04）

用户提供的 FTShare 接口文档（腾讯文档 `DVXRXRE1JeVVzUHhj`）中
`ft_v1_stock_st_history` 可直接返回结构化 ST 区间，50 只/批，覆盖 1998 起。

**为什么替换巨潮方案**：巨潮解析需要 category + 两个 searchkey 三路查询、
逐只拉取 5,583 只耗时 2.4 小时；且实测 `pageSize>30` 被静默截断成 30、
`pageNum` 失效（000670 传 100 时 0/1/2/3 页返回完全相同的 30 条），
必须专门写翻页修复。FTShare 直接给出 `publish_date / start_date /
end_date / st_type / delist_end / reason`，语义更准确。

**对拍结果**（FTShare vs 巨潮公告解析）：

| 标的 | FTShare | 巨潮 | 结论 |
|---|---|---|---|
| 000898 | 2013-03-29~2014-04-09 | 2013-03-28~2014-04-09 | FTShare 的 start 是交易所生效日，巨潮用公告日 |
| 002157 | 2023-05-05~2024-06-11 | 2023-04-29~2024-06-08 | 同上，FTShare 语义更准确 |
| 600871 | 两段精确对拍 | 两段 | 一致 |
| 000670 | 5 段 | 3 段 | 多出 2 段正是巨潮分页漏抓 |

FTShare 的 `delist_end=True` 表示区间延续至今（含退市标的，退市后本无价格），
用 `end_date=null` 表示，与下游 `build_st_mask` 语义一致。
002485 的「撤销退市风险警示」实为从 `*ST` 降为 `ST`，仍属 ST 状态，非数据错误。

**落盘**：`parquet/st_intervals_ftshare/data.parquet`
**规模**：1,765 段 / 827 只 / 1998-04-29~2026-12-02 / open-ended 196 段。
`load_st_intervals` 优先读该表，巨潮表 `parquet/st_intervals/data.parquet`
降级为兜底；两表独立路径，避免仍在运行的巨潮 v2 重拉任务覆盖。

**真实数据验证**：2024 年 `fused_full` 1,275,868 行 → 1,252,976 行，
剔除 22,892 行（1.79%），42 只标的当年处于 ST。证明逐日掩码生效。

---

### 9.12 智兔接口文档核对（用户提供 hsdataapi / hsstockapi / hsindexapi 三页）

三页路径：`https://zhituapi.com/hsdataapi.html`、`hsstockapi.html`、`hsindexapi.html`。
核对结论：**有增益，但不改变免费优先的路线，只作校验源**。

关键接口与取舍：

| 接口 | 能力 | 是否采用 |
|---|---|---|
| `hs/fin/capital` 公司股本表 | 全历史股本 + 公告日，可 PIT 市值 | ❌ 不替换 |
| `hs/history/transaction` 资金流向 | 365 天/次主力资金流 | ❌ 不替换 |
| 财报三表 | 10 只/批，带披露日 | ⚠️ 仅 2010–2017 补充候选 |

不替换原因：两者都是**单只逐标的 + 付费 token**；FTShare 免费代理已提供
`pe_ttm/pb_mrq/ps_ttm/total_market_cap/main_net`，口径与现有 30 只完全一致，
且资金流已全市场落盘 5,225 只。智兔及其 PIT 股本仅用于交叉校验，
不进主链路（与 §9.7 的"运行时层 vs 准备层"分层原则一致）。

`hsindexapi.html` 的指数成分接口仍只给当前截面，无法补历史成分（与 NeoData 结论一致），
放弃。

---

### 9.17 AKShare 估值全量拉取与估值统一表（2026-12-07，执行中）

**关键澄清（修正 §9.16 对缺口的理解）**：实测发现 `fused_full` 主表的估值覆盖率
远低于预期——pe_ratio 在 2010–2019 全年为 0，2020+ 也仅 0.5%（2024-01-05 只有 29 只
有市值）。原因：`fused_full` 当初用默认 `--deep-source fused`（30 只）生成，FTShare
全市场估值（9.7M 行）从未被 join 进来。而 FTShare 估值表本身是完整的 5,230 只 / 2018 起。

所以真实缺口比 §9.16 判断更严重，且分两段：
1. **2010–2017 估值**：FTShare 完全没有（2018 起点），AKShare 百度可补（1991 起）。
2. **2018+ 估值**：数据已在盘（FTShare 9.7M 行），但没 join 进 fused_full，属构建遗漏。

**落地（两步）**：
- `scripts/fetch_akshare_valuation.py`：逐只拉百度「市盈率TTM + 总市值」（5,583 只 ×
  2 指标，1.5 QPS ≈ 2 小时），落盘 `raw/akshare_valuation/`。**已启动后台任务**。
- `scripts/build_valuation_full.py`：合并 FTShare(2018+) 为主表 + AKShare(1991起) 左连
  补 pe_ratio/market_cap，输出统一估值源 `parquet/valuation_full/`。PB 仅 FTShare 2018+，
  2010–2017 留空（AKShare 除权日口径缺陷，§9.16）。

后续：`valuation_full` 生成后，重跑 `build_fused_all.py --base market_daily_full
--out fused_full --deep-source ftshare_all`（已有 v6.25 修复逻辑，但需确认它指向
`valuation_full` 而非旧的 `ftshare_valuation_all`），让估值真正进主表。

---

### 9.19 全量回顾：NeoData 资金流推翻「2018-23 无解」结论（2026-12-07 晚）

用户要求全量回顾数据源，三条指令：①漏掉的补上 ②已恢复的继续拉（限流则次日）
③无解缺口用连接器对话一点点补。回顾中**重大发现**：

**NeoData 连接器 `fund_flow` 支持历史时序 + 日期区间（start_date/end_date）**，
实测资金流历史起点约 **2019-07**（2019-09-30 有数据，2019-06-30 空，2018 空）。
字段含 `main_net_inflow/main_inflow/main_outflow/retail_net_inflow/super_large_net_inflow/
large_net_inflow`，口径与 FTShare `main_net_inflow` 一致（主力净流入）。

**推翻 §9.18 的「2018-23 资金流无解」结论**：
- 之前判定无解，是因为当时只测了 FTShare（2024 起）+ efinance（近 100 日），
  **从未系统测过已连接的 NeoData 连接器**。
- 实际只剩「2018 ~ 2019-06」约 18 个月真无解；**2019-07 起可用 NeoData 补**。
- 粒度：`limit` 控制每代码返回天数（≤100），一次可拉 ~100 交易日；`codes` 最多 10 个，
  `output_fields` 可裁剪。批量策略：10 代码 × 100 天/次，5,583 只 × 6 段（2019H2~2024）
  ≈ 3,350 次。

**选股魔方 `company_f10` 新增因子维度**（一次可取）：
- `SW_INDUSTRY`：申万 2/3 级行业 + 板块代码（当前截面，非历史）
- `EARNINGEST`：未来 3 年一致预测 EPS/净利润（forward 估值因子）
- `STOCK_RATING_CONSUS`：机构评级（买入/增持/中性家数）
- `VAL_IND`/`VAL_BAND`：估值趋势/通道（近 1/3/5/10 年）

**通达信 `tdx_api_data` 补充**：资金流向(zjlx)、两融(rzrq)、北向(bszj)、
研报一致预期(yzyq)、估值历史(gzfx)、行业排名(hypm) 等 30 接口。

**已执行**：巨潮 2016 前披露日全量重拉（`fetch_ann_dates_cninfo.py` 改造为低并发 2
+ 0.5s + RateLimited 检测优雅停止，`--pre2016-only` 聚焦 efinance 未覆盖段），
后台任务运行中。

**待办**：① 巨潮跑完后接 build_financials_full；② NeoData 资金流 2019-07~2024
全市场补拉脚本；③ 选股魔方一致预期 + 申万行业全市场快照脚本。

#### 9.19.1 NeoData 资金流补拉落地（2026-12-07 深夜）

用户确认「先易后难、时间非考虑项」。已落地：

- **编排器** `scripts/fetch_neodata_flow.py`：`--gen/--next/--feed/--mark/--finalize`
  五命令，断点续传用 `state.json`。因 NeoData 是 streamable-http MCP（会话鉴权，
  无独立 token，脚本不能直连），脚本只做编排+落盘，实际数据由 agent 逐批调
  `mcp__neodata__fund_flow` 喂回。
- **缺口精确化**：FTShare 资金流实测 2024-01-02 起（707 交易日）；NeoData 补
  **2019-07-01~2023-12-31**（约 4.5 年 ≈ 1,100 交易日），剩「2018~2019-06」约
  18 个月真无解。
- **规模**：5,225 只沪深（排除 358 只北交所 .BJ，NeoData 不支持）× 10 窗口 /
  10 只每批 = **5,220 批 MCP 调用**。
- **成本坑（重要）**：NeoData MCP 每次返回同时含 `result`（结构化 JSON）+
  `output`（冗长 markdown 表格），后者占大头；`output_fields` 参数实测被忽略无法
  裁剪；单次 10 只 × 100 天返回 ~643KB。故 5,220 批必须自动化逐批跑，不能手动。
- **口径对齐**：NeoData `main_net_inflow` 单位为元，与 FTShare 一致；finalize 时
  FTShare 优先（重叠日 keep=last 且 FTShare 排后）。
- **已验证**：`--feed` 解析 result 数组落盘正确（1,000 行/10 只）、`--mark` 标记、
  `--finalize` 合并 FTShare+NeoData（3,615,556 行/5,225 只，2019-08-02~2026-12-03）。
  修了 finalize 的列宽（FTShare 4 列 vs NeoData 7 列）、列序、date 类型三处对齐。
- **自动化**：`409b7226` 每日 02:00 逐批补拉（携带 neodata 连接器），断点续传，
  全部完成后自动 `--finalize`。

#### 9.19.2 新因子维度判断（2026-12-07 深夜）

用户问「还需要新因子维度吗」。结论：**需要，但首要不是加因子，而是修行业偏差**。

现有 `FEATURE_LIBRARY` 已有 7 族约 15 因子（高阶矩/微观结构/流动性/趋势/估值/财报/
资金流），但都停在「全市场横截面 rank」。按先易后难排序：

1. **申万行业中性化（易，数据已就绪）**：`pb_rank/pe_rank/roe_rank` 等全市场分位
   系统性偏向低估值行业（银行 vs 科技），行业中性化是数据补齐后暴露的最大隐性缺陷。
   数据源选股魔方 `SW_INDUSTRY`（MCP 对话式）。
2. **NeoData 资金流补拉自动化（中，已挂）**：见 9.19.1。
3. **一致预期 forward PE/PEG + 盈利修正（难）**：选股魔方 `EARNINGEST`，当前快照需
   每日累积成历史时序。
4. **资金流分档背离因子（难，依赖前置）**：`super_large - retail`，依赖 NeoData 补完。

#### 9.19.3 申万行业历史分类免费落库（2026-12-07 深夜，重要突破）

**行业分类从「MCP 逐只拉」降级为「akshare 一次直连」**，且从「当前截面」升级为
「历史时点（PIT）」：

- **发现**：akshare `stock_industry_clf_hist_sw`（申万宏源研究-行业分类-全部行业分类）
  返回**全市场历史行业归属**，免费、脚本可直连、无需 MCP。
- **数据形态**（实测）：12,942 行 / 5,944 只（含历史退市股），字段 `symbol/start_date/
  industry_code`。`industry_code` 为申万**旧版 6 位代码**（如 340301 白酒），前 2 位
  （34=食品饮料、64=电子等，共 38 个）唯一标识申万一级行业。`start_date` 为生效日 →
  可做时点行业归属（PIT）。
- **落库**：`scripts/fetch_sw_industry.py` → `D:/quant_data/parquet/sw_industry_history/
  data.parquet`，映射后 11,990 行 / 5,583 只全市场覆盖（剔除 952 行历史退市股），
  字段 `asset/start_date/sw_code/sw_l1`。
- **对比**：选股魔方 `SW_INDUSTRY` 是逐只调用（`company_f10` 的 secId 多代码实测只
  返回第一个）+ 当前截面；akshare 是免费一次全量 + 历史时序，**完胜**。
- **遗留**：① 申万旧版前 2 位 → 中文名映射表未建（`index_first_info_sw` 是 801xxx
  新版代码，与旧版 34/64 不对应）；② 行业中性化**尚未接进主链路**（`neutralize.py`
  函数 + `IndustryDataSource` 类是 M2 遗留半成品，主链路 data_loading.py/run_min_kernel.py
  从未调用，`IndustryDataSource.load_industry` 还依赖已废弃的 baostock）。
- **待办（难）**：用 sw_industry_history 替换 baostock 依赖，把行业标签真正接进
  factor 生成链路做中性化。

#### 9.19.4 NeoData 资金流补拉收尾与 date 口径统一（2026-12-17）

- **补拉完成**：自动任务 `9244f9bd` 经多轮断点续拉（含 2026-12-17 最后一轮 14 批），
  `state.json` 达 **6,276/6,276、pending=0**，`--next` 返回 `ALL_DONE`。口径以 state 为准：
  9.19.1 记录的「5,220 批」是 STEP_DAYS=180 旧口径；STEP_DAYS=140 重建后实际
  **6,276 批**（12 窗口 × 每窗 ≤100 交易日），勿混用。
- **finalize 输出**：`D:/quant_data/parquet/flow_full/data.parquet` =
  **8,171,948 行 / 5,225 只 / 2019-07-31~2026-12-03**，
  分年覆盖率全 1.0；source 分布 neodata 4,557,392 + ftshare 3,614,556。
  起点 2019-07-31 是 NeoData 数据源自身限制（7 月上半月补不到，预期内）。
- **残留缺口（数据实测，另案）**：FTShare 段（2024+）的
  `retail_net_inflow` / `super_large_net_inflow` / `large_net_inflow` 三字段 100% 空
  （全表各 3,614,556 空 = 44.23%），需另找 2024+ 细分资金流源；
  358 只北交所 .BJ 不在 universe（NeoData/FTShare 均不支持），属设计排除。
- **date 口径修复**：finalize 原把 NeoData 的 `YYYYMMDD` 与 FTShare 的 `YYYY-MM-DD`
  混存。现 `fetch_neodata_flow.py` 抽 `normalize_flow_date()` + `merge_flow_frames()`，
  合并前统一归一化为 `YYYY-MM-DD`，再 unique(asset,date, keep=last)，
  重叠日 FTShare 优先语义不变。重跑后全表 date 长度均为 10、(asset,date) 重复 0、
  行数/标的/时间范围不变。守卫 `src/tests/integration/test_flow_date_normalization.py`
  7 例（含负向对照），全量 pytest 1,528 passed / 5 skipped。详见台账 Q121/Q122。

---

### 9.18 efinance 评估：资金流补不了，但业绩报表可补财务披露日（2026-12-07）

用户问「efinance 对我们字段有帮助吗？」。装 efinance 0.5.9 实测（底层东财数据源），
结论：**资金流补不了，但 `get_all_company_performance` 的「公告日期」字段是巨潮封禁后
唯一免费的财务披露日来源，价值明确。**

**逐缺口判定（实测）**：

| 缺口 | efinance 接口 | 实测 | 判定 |
|---|---|---|---|
| 2018–2023 资金流 | `get_history_bill` | 底层 URL `lmt=100`，只返回**近 100 交易日** | ❌ 补不了 |
| 财务 PIT 披露日 | `get_all_company_performance` | 含「公告日期」字段，覆盖 **2016 起 / 40 个报告期 / 全市场 4,611 只** | ✅ 可补披露日 |
| 2010–2017 估值 | `get_base_info` | 仅**当前快照**（PE/PB/市值单时点） | ❌ 无历史 |
| 分钟/tick | `get_quote_history(klt=...)` | 有分钟线，但 P2 已放弃 | ⚠️ 不采用 |

**两个关键细节**：

1. **`get_history_bill` 底层是东财 `fflow/daykline/get?lmt=100`**——固定返回最近 100 个
   交易日资金流，无法指定历史区间。我们 2018–2023 资金流缺口需要 2018 起（1400+ 交易日），
   efinance 无法覆盖。资金流缺口仍需等 FTShare 的 2024 起点之外另想办法（当前无免费源）。

2. **`get_all_company_performance` 的「公告日期」= 真实披露日**，但要注意坑：
   以 `2016-12-31` 年报为例，返回的公告日期范围是 2017-01-14 到 **2020-04-03**——
   混入了后来才上市、补发历史财报的公司（如三峡能源 2020 年上市）。使用时必须按
   公告日期过滤掉超过法定截止日（+缓冲）的行，否则会把补发财报误当 PIT 披露日。

**环境注意**：efinance 走 `HTTP_PROXY`（127.0.0.1:64285）时，资金流接口被代理拒绝
（`lmt=100` 的 fflow 域名不通），但业绩报表接口（另一域名）正常。真正落地时需确认
代理对东财 `push2his.eastmoney.com` 的放行，或用 `proxies={'http':None,'https':None}`
直连（当前直连也被远程关闭，可能是网络环境限制）。

**价值定位**：`get_all_company_performance` 可作为 `build_financials_full.py` 的披露日
补充源——巨潮被封禁、同花顺财务无披露日、理杏仁 token 耗尽之后，这是唯一能免费拿到
2016+ 全市场真实披露日的通道。优先级：先用它补 2016+ 披露日（替换法定截止日兜底），
2016 之前仍用法定截止日 + 2 月缓冲。

**落地结果（2026-12-07 完成）**：
- `scripts/fetch_efinance_report_dates.py` 已拉全 40 个报告期（2016-12-31 ~ 2026-09-30），
  落盘 `raw/efinance_report_dates/data.parquet`：186,856 行 / 5,582 只 / 40 期。
  近期报告期覆盖 5,532–5,582 只（近全市场），2016–2017 早期约 3,000–3,900 只（上市少，合理）。
- 关键处理：6 位数字代码→asset 映射（唯一，含 BJ 358 只）；过滤公告日期∈
  [报告期末, 法定截止日+2月缓冲]，剔除补发历史财报的后来上市公司（§9.18 坑 2）。
- `build_financials_full.py` 已改造：披露日源优先级 efinance > 巨潮 > 法定兜底，
  `ann_source` 标记相应来源。dry-run 验证：efinance 匹配 68,568/96,308 行（71%），
  剩余走法定兜底（含 2016 前报告期，efinance 覆盖不到，属预期）。
- 注意：同花顺数值表当时仅 1,873 只（仍在每日续拉），财务三字段非空率 73.5–79.9%。

---

### 9.16 AKShare 估值对拍结果：百度股市通与 fused 完全同口径（2026-12-07）

装 akshare 1.20.74 实测，纠正 §9.15 一个关键错误：

**`stock_a_indicator_lg`（乐咕乐股个股估值）在当前版本已移除**，`ak.search` 找不到。
实际可用的 A 股个股历史估值接口是 **`stock_zh_valuation_baidu`（百度股市通）**。

`stock_zh_valuation_baidu(symbol, indicator, period='全部')` 实测：

| indicator | 历史深度（000001） | 说明 |
|---|---|---|
| 市盈率(TTM) | 1992-03-16 起 | 605 行 |
| 市盈率(静) | 1992-03-16 起 | 605 行 |
| 市净率 | 1991-04-11 起 | 593 行 |
| 市现率 | 1999-05-02 起 | 594 行 |
| 总市值 | 1991-04-11 起 | 593 行（单位亿元） |

**对拍结果（7 只 fused 股票，与 fused `pe_ratio/pb_ratio/market_cap` 逐日比对）**：

| 标的 | 重叠行 | PE中位差 | PE>0.1占比 | PB中位差 | PB>0.1占比 | 市值比值中位 |
|---|---|---|---|---|---|---|
| 600519.SH | 111 | 0.002 | 0.0% | 0.005 | 39.6% | 1.0000 |
| 000725.SZ | 111 | 0.003 | 5.4% | 0.005 | 2.7% | 1.0000 |
| 600036.SH | 111 | 0.002 | 0.0% | 0.004 | 0.0% | 1.0000 |
| 300750.SZ | 417 | 0.002 | 0.7% | 0.004 | 42.2% | 1.0000 |
| 601899.SH | 158 | 0.003 | 0.6% | 0.005 | 43.0% | 1.0000 |
| 002475.SZ | 185 | 0.003 | 7.6% | 0.043 | 49.7% | 1.0000 |
| 300059.SZ | 185 | 0.003 | 0.5% | 0.005 | 34.1% | 1.0000 |

**结论**：
1. **市值完全一致**：`fused.market_cap = bd_mv × 1e8`，7 只比值中位全部 1.0000，零偏差。
   即 fused 市值与百度同源同口径，百度 `总市值`（亿元）可直接 ×1e8 补 2010–2017。
2. **PE 完全一致**：中位差 ≤0.003，绝大部分日偏差 <0.1。可放心用于补 pe_ttm。
3. **PB 有除权日口径偏差**：PB>0.1 占比高达 34–50%，但**中位差仅 0.005**——
   偏差集中在除权除息日附近（如 300750 在 2022-07-01/08-26 转增除权日，
   百度用未复权滞后每股净资产，PB 虚高 1.6~1.7 倍，除权后自动对齐）。
   即：百度 PB 在除权日有 1–数日的短暂口径错位，非系统性偏差。

**采用策略**：
- **市值 + PE_TTM 直接采信**（与 fused 零偏差），补 2010–2017 及全历史估值段。
- **PB 需处理除权日**：百度 PB 用未复权净资产；本项目 PB 应基于自研复权后的
  每股净资产计算，或对百度 PB 在除权日前后做区间校正。最稳妥是**不用百度 PB 补值，
  改由「百度总市值 ÷ 复权后股本」自算，或接受除权日短暂偏差并加掩码**。
- 股息率/市现率/市销率可作新增字段（fused 原本没有）。

**落地（待执行）**：写 `scripts/fetch_akshare_valuation.py` 逐只拉
`市盈率(TTM)` + `总市值`（5,583 只 × 2 指标），按 (date,asset) 落盘
`parquet/valuation_akshare`，与 fused 主表左连补齐 2010–2017 估值段。
百度接口单指标单只、需限速（第三方站点），建议 1–2 QPS。

---

### 9.15 AKShare 评估：乐咕乐股估值接口可补 2010–2017 估值缺口（2026-12-07）

用户问「AKShare 对我们的字段有帮助吗？」。查 AKShare 官方文档（akshare.akfamily.xyz 1.20.74）
与源码后结论：**帮助极大，且恰好命中当前最大的未解缺口——2010–2017 估值。**

核心接口 `stock_a_indicator_lg`（乐咕乐股，AKShare 1.20.74，原名 `stock_a_lg_indicator`）：

| 字段 | 含义 | 我们的用途 |
|---|---|---|
| `trade_date` | 交易日 | date |
| `pe` / `pe_ttm` | 市盈率 / PE-TTM | 补齐 `pe_ttm` |
| `pb` | 市净率 | 补齐 `pb` |
| `ps` / `ps_ttm` | 市销率 / PS-TTM | 补齐 `ps_ttm` |
| `dv_ratio` / `dv_ttm` | 股息率 / 股息率TTM | 新增（原无） |
| `total_mv` | 总市值 | 补齐 `market_cap` |

**历史深度**：示例数据 trade_date 从 **1999-08-29** 起（000001 平安银行，5,599 行到 2023-04）。
即单只股票可拉全历史逐日估值，**直接覆盖我们 2010–2017 估值覆盖 0.3% 的缺口**，且比
FTShare（2018 起）更早。

**判定（逐缺口）**：

| 缺口 | AKShare 能力 | 判定 |
|---|---|---|
| 2010–2017 估值 pe/pb/市值 | `stock_a_indicator_lg` 逐日历史到 1999 起，含 pe/pe_ttm/pb/ps/ps_ttm/股息率/总市值 | ✅ **可补，首优先** |
| 2018–2023 资金流 | `stock_individual_fund_flow`（东财）仅近 100 日左右；`stock_fund_flow_individual_ths` 是排行非历史序列 | ❌ 仍无历史 |
| 财务 PIT 披露日 | 无披露日接口 | ❌ 仍走法定兜底 |
| 指数成分历史 | `index_stock_cons` 等仅当前截面 | ❌ 仍无解 |
| 分钟/tick | `stock_zh_a_hist_min_em` 有分钟线但历史浅 | ⚠️ P2 已放弃 |

**口径风险（必须对拍）**：乐咕乐股 PE/PB 是第三方爬虫口径，与 FTShare `pe_ttm/pb_mrq`
及现有 30 只 fused 未必一致。接入前必须小样本对拍（与 FTShare 2018+ 重叠区、与 fused 30 只
重叠区），确认口径后再决定「替换 vs 仅补 2010–2017 空白段」。总市值 `total_mv` 单位是万元
（示例 3.735296e6 = 373.5 亿），需换算；且乐咕总市值是当日口径，与 FTShare 全市场市值需
对齐货币/单位。

**免费性**：免注册、免 token、`pip install akshare` 即用，符合「免费优先」。
**风险**：依赖第三方站点（乐咕乐股），上游改版时接口可能失效，需抓取后立即落盘静态表，
不进运行时流水线（与分层原则一致）。

**待办**：装 akshare → 小样本对拍（FTShare 重叠区 + fused 30 只）→ 确认口径 → 全市场拉取
补 2010–2017 估值段。注意乐咕逐只单请求，5,583 只需逐只调用（约 5,583 次），建议限速。

---

### 9.14 同花顺财务全量拉取：首轮限流污染与修复（2026-12-04）

`fetch_ths_financials.py --workers 12` 首轮跑完报 `DONE assets=5564 failed=0`，
但实为**大面积假成功**：接口在 HTTP 200 下返回业务信封 `code=4001 daily_limited`，
旧脚本只检查 HTTP 状态、不检查 `code`，把限流响应当成功写成全 null 行。
污染统计：5,567 个分片中 4,511 个全空，仅 1,007 只有效（36,000 行 ROE 非空）。

**修复**（`scripts/fetch_ths_financials.py`）：
1. 检查响应信封 `code`，`4001`/含 limit|quota 抛 `RateLimited`；主循环捕获后
   取消剩余 future、优雅停止（已落盘分片保留）；
2. 只写至少一个财务字段非空的行，杜绝空壳；
3. 断点续传与合并都跳过全 null 分片；
4. `X-RateLimit-Limit=15`（QPS 上限），并发由 12 降到 4。

**补救**：已删除 4,511 个空壳，`data.parquet` 重建为 54,973 行 / 1,007 只；
`build_financials_full.py --dry-run` 验证下游正常（53,966 行，三字段非空率 58–65%，
巨潮披露日未抓全部走法定兜底）。剩余 4,576 只由自动化 `c5226b17`
每日 07:30 断点续拉（限流停止则次日重试），全部补齐后自动跑 finalize。
教训：**任何 HTTP 200 的数据源都必须检查业务信封 `code`，否则限流会被静默写成缺失值**。

---

### 9.13 TickDB 评估：不接入（2026-12-04）

用户问「tickdb 可以补足数据吗？」。查官方文档 `docs.tickdb.ai`（pricing / kline /
fundamentals / capital-flow）后结论：**补不了当前任何关键缺口，维持不接入**。

| 我们的剩余缺口 | 现状 | TickDB 能力 | 判定 |
|---|---|---|---|
| 2010–2017 估值 pe/pb/市值 | 覆盖 0.3% | 估值时序 `valuation/ts` **只有 PE 一个 metric**；PB/PS/市值/股息率无历史接口；日频默认近 1 年、月频 5 年，且基础版禁用 | ❌ |
| 2018–2023 资金流 | 覆盖 0% | `capital-flow` **只接受 symbol 一个参数**，无日期/区间/分页；返回当日 `intraday_flow` + 大中小单分布快照 | ❌ 历史无解 |
| 财务 PIT 披露日 | 法定截止日 + 2 月缓冲兜底 | 财务行只有 `period_end`（报告期末），**无 announce_date**；`n` 上限 20 期 | ❌ 仍需自建映射 |
| 指数成分历史 | 无解（§9.12） | 无此接口 | ❌ |
| 分钟/tick | P2 放弃 | 有 1m K 线，但 **A 股不支持 trades 逐笔**；盘口仅 5 档 | ⚠️ 付费且非当前需求 |

**免费档等于无法验证**：7 天试用、A 股仅 10 只精选标的（600519/601318/600036/
000858/000333/600900/601012/000002/600276/002594）、财务/历史估值/资金流全部禁用、
K 线不支持 `start_time/end_time`——连小样本对拍都跑不了。能同时拿到财务+PE时序+资金流的
最低档是**专业版 $299/月**（年付 -20% ≈ $239/月），A 股全量 $599/月，与「免费优先」冲突。

**方向相反**：它的强项是实时 WebSocket、跨市场（港美股/期货/外汇/加密）、当日五档盘口——
我们是 A 股日频选股，P2 已明确放弃分钟/tick；我们已有的 16 年全市场价量
（13,905,816 行）+ FTShare 免费估值/资金流/ST + 同花顺免费财务，成本为零，历史更深。

**额外风险**：官方 K 线文档写明「复权历史价格可能随公司行动或数据更新调整」，
与第三方评测所称「固定复权基准不漂移」口径不一致；若引入会成为第二套复权口径，
冲撞 `quant_ingest/adjust.py` 的审计链。

**触发条件**：仅当将来做日内策略或跨市场时，再评估 A 股全量档；当前不接入。

---

### 9.21 Alpha Vantage 评估：不接入（2026-12-08）

用户问「Alpha Vantage 这个对我们有用吗？」。查官方文档（documentation / support）
与第三方横评后结论：**补不了当前任何关键缺口，维持不接入**。出处列在段末。

| 我们的剩余缺口 | 现状 | Alpha Vantage 能力 | 判定 |
|---|---|---|---|
| 2018–2019-06 资金流 | 真无解（§9.19） | 九大类 API 中**无 capital/money flow 端点**；文档全篇未出现资金流向指标 | ❌ 无接口 |
| 指数成分历史 | 无解（§9.12） | 无成分股接口（指数端点仅 OHLCV 指数行情） | ❌ |
| 2010–2017 估值 pe/pb/市值 | 已由 AKShare 百度股市通解决（§9.16） | `OVERVIEW` 有 PE/PB/市值，但**实测仅覆盖美股 SEC 标的**，A 股无基本面；且为当前截面非时序 | ❌ 已被免费源替代 |
| 财务 PIT 披露日 | efinance 解决 2016+（§9.18） | 财报端点仅美股；无 announce_date 语义 | ❌ |
| A 股日线价量 | 16 年全市场已落盘 | 支持 `.SHH`/`.SHZ` 后缀（如 `600104.SHH`、`000002.SHZ`），日/周/月 25+ 年；但 `outputsize=full` 需 Premium | ❌ 无增量价值 |

**额度是硬伤**：官方 support 页明确「free stock API service ... for **25 API requests per day**」
（verified 开源/教育项目可申请无限）。全市场 5,583 只，仅拉一遍日线就要 223 天，
更别说估值/财务/新闻。我们已落盘的零成本全量源（同花顺 dump / FTShare / AKShare /
efinance / NeoData）在覆盖和历史上全面胜出。

**基本面不支持 A 股**：官方 `OVERVIEW`（PE/PB/市值/财报）在主流 MCP 封装文档中被明确标注
「Only US equities with SEC filings」；第三方横评亦指出 AV「优势在于美股市场，A股、港股
标的覆盖不全，部分标的存在数据缺失、粒度粗糙」。因此它补不了我们的估值/财务缺口。

**方向相反 + 口径冲突**：它的强项是美股、外汇、加密、期权、内置 50+ 技术指标、实时行情；
我们是 A 股日频选股，P2 已放弃分钟/tick。若引入其内置指标或复权价，会形成第二套指标/复权
口径，冲撞自研 DSL 因子与 `quant_ingest/adjust.py` 审计链（与 §9.13 TickDB 同一风险）。

**付费端点**：intraday、复权日线、实时/批量报价、指数、期权均需 Premium，起步约
$49.99/月（75 req/min）；与「免费优先」冲突。

**触发条件**：仅当将来做美股/跨市场策略时再评估；当前不接入。

**出处**：
- Alpha Vantage 官方文档：https://www.alphavantage.co/documentation/ （9 大类 130+ 端点、
  A 股后缀 `.SHH`/`.SHZ`、25+ 年历史、Premium 门槛）
- Alpha Vantage 官方 support：https://www.alphavantage.co/support/ （免费 25 次/天）
- 同花顺量化《跨市场量化行情：迁移对照与五项核验》2026-12-01：
  https://quant.10jqka.com.cn/view/article/C5Z4LEPRXL160570GWENGM17CM （AV 偏内置技术指标、
  港/A 实时深度有限）
- 火山引擎开发者社区《2026 年 A股/港股/美股免费实时行情 API 横向对比评测》：
  https://developer.volcengine.com/articles/7686379482513342483 （AV 优势在美股，A股覆盖不全）
- Sablier MCP `get_fundamentals` 文档（Alpha Vantage OVERVIEW 数据源）：
  https://glama.ai/mcp/servers/sablier-ai/sablier-mcp/tools/get_fundamentals （仅美股 SEC 标的）

---

### 9.22 AlphaFeed 评估：不接入（2026-12-08）

用户问「AlphaFeed 呢」。查官方文档（docs.alphafeed.org）+ 官网/定价页 + 多篇第三方
实测后结论：**只做行情，补不了任何关键缺口，维持不接入**。与 §9.21 Alpha Vantage 不同，
AlphaFeed 是国产量化行情 API（A股沪深京/美股/港股），覆盖质量比 AV 好，但方向仍是行情。

| 我们的剩余缺口 | 现状 | AlphaFeed 能力 | 判定 |
|---|---|---|---|
| 2018–2019-06 资金流 | 真无解（§9.19） | 官方核心功能仅 K线/实时/盘口/分时/标的信息，**无资金流接口**；第三方明确「AlphaFeed 只做行情，财务/资金流/板块仍需其它」 | ❌ 无接口 |
| 指数成分历史 | 无解（§9.12） | 无指数成分接口 | ❌ |
| 估值/财务 PIT | 已由 AKShare+efinance 解决 | 官方功能列表无估值/财报；多篇第三方「财务/基本面不覆盖，要另配 Tushare/AkShare」 | ❌ 无接口 |
| 2010–2017 价量 | 已全量落盘 16 年 | 日/周/月线可到上市首日（茅台约 6032 根回到 2001） | ⚠️ 覆盖但无增量价值 |
| 分钟/tick | P2 放弃 | 分钟线远端无数据（1m 约近 2 个月、5m 约去年底） | ❌ 深度不够且不需求 |

**方向错配**：它的卖点是实时快照（约 3 秒）、五档盘口、日内分时、跨市场统一 SDK、
5 种复权口径——都是日内/实盘/跨市场场景；我们是 A 股日频选股，价量已 16 年全市场
（13,905,816 行）零成本落盘，P2 已放弃分钟/tick。

**口径冲突**：它提供 none/forward/backward/forward_additive/backward_additive 五种复权，
而我们有自研 `quant_ingest/adjust.py` 审计链（§9.3）；跨源拼接复权价必错（第三方亦强调
「同一序列固定一种复权口径」）。引入它会形成第二套复权口径。

**需 API Key + 付费**：全市场快照（`universes=["CN_Stock"]`）需 A 股 Starter 及以上权限，
长历史/高频/大批量建议 Starter 以上；与「免费优先」冲突。

**结论**：作为行情 API 它质量好、比 Alpha Vantage 更适合 A 股，但我们的行情缺口已全部
由免费源覆盖；它缺的正是我们唯一真无解的资金流和指数成分。**触发条件**：将来做日内/
跨市场/实盘且愿付费时再评估；当前不接入。

**出处**：
- AlphaFeed 官方文档：https://docs.alphafeed.org/zh-Hans （核心功能：K线/实时/盘口/分时/标的信息）
- AlphaFeed 官网：https://alphafeed.org/ （A股/美股/港股行情，全市场快照需 Starter 权限）
- REST API 说明：https://docs.alphafeed.org/zh-Hans/api-reference/introduction （代码后缀体系）
- 官方博客《A股历史数据能取多久》：https://blog.alphafeed.org/blog/history-length-count-limit-explained
  （日线到上市首日、分钟线近段、单次约 1 万根上限）
- 腾讯云《A股数据源和 API 怎么选(2026 全景选型指南)》：
  https://cloud.tencent.com.cn/developer/article/2747516 （AlphaFeed 不提供财务/龙虎榜/北向）
- 腾讯云《新浪财经/东方财富接口不稳替代方案》：
  https://cloud.tencent.com/developer/article/2785420 （财务/资金流/板块仍需其它源）

---

### 9.23 TickPlus 评估：不接入（2026-12-08）

用户问「TickPlus 呢」。注意与 §9.13 TickDB **不是同一家**（域名 tickplus.org，
独立 SDK `pip install tickplus`）。查官方 API 文档（apidoc.md，16 个接口）+ 官网后结论：
**补不了当前任何关键缺口，维持不接入**。

容易误判的两个点，先澄清（官方文档逐字核实）：
- `capital` **不是资金流**，是「股本数据」（总股本/流通A股/限售股），只是恰好支持
  `startDate`/`endDate`。**全接口清单里没有资金流接口**，也无主力净流入类字段。
- `financecore` 有 `publicDate`（公告日），但**只有当期截面财务**、且需逐只查询
  （明确「不支持批量/ALL」）；披露日我们已用 efinance 拿到 2016+ 全市场 18.6 万行（§9.18），
  它无增量。

| 我们的剩余缺口 | 现状 | TickPlus 能力 | 判定 |
|---|---|---|---|
| 2018–2019-06 资金流 | 真无解（§9.19） | 16 个接口**无资金流**；`capital` 是股本数据 | ❌ 无接口 |
| 指数成分历史 | 无解（§9.12） | `gncgf` 行业/概念成分**仅当前截面**，无日期参数（只有 symbol+token） | ❌ 无历史 |
| 估值 pe/pb/市值 历史 | 已由 AKShare 解决（§9.16） | `fullmetric` 有 PE(静/动/TTM)/PB/总市值，但**实时截面**、无历史日期参数 | ❌ 仅截面 |
| 财务 PIT 披露日 | efinance 已解决 2016+ | `financecore.publicDate` 有公告日但逐只查、无批量 | ❌ 无增量 |
| 价量历史 | 16 年全量已落盘 | `daykline` 支持 startDate/endDate，但文档未给最早日期/深度；仅行情 | ❌ 无增量 |

**方向相反 + 需付费**：它的强项是实时全推、逐笔、五档、集合竞价、涨停板池、WebSocket
秒级推送（Pro/Expert 分级，WebSocket 仅专业版）——全是日内打板/实盘场景；我们是 A 股
日频选股，P2 已放弃分钟/tick。复权有 dividend=1/2/3（不复权/前复权/后复权），
引入会与自研 `quant_ingest/adjust.py` 审计链形成第二套口径（同 §9.13/9.22 风险）。

**结论**：作为实时行情 API 它覆盖比 AlphaFeed 更广（含逐笔/五档/竞价/异动）且 A 股原生，
但我们的行情缺口已全由免费源覆盖；它唯一看着像答案的 `capital` 其实是股本、不是资金流。
**触发条件**：将来做日内打板/实盘且愿付费时再评估；当前不接入。

**出处**：
- TickPlus 官网：http://www.tickplus.org/ （A股/ETF/指数/可转债行情，99.99% 可用性，
  <200ms 延迟，36,000+ 品种）
- 官方 API 文档（GitHub `tickplusx/TickPlusSkill`）：
  https://raw.githubusercontent.com/tickplusx/TickPlusSkill/main/tickplus/references/apidoc.md
  （16 接口清单；`capital`=股本数据、`gncgf` 无日期参数、`fullmetric` 实时截面、
  `financecore.publicDate` 公告日、`daykline` 支持日期区间但无深度说明）
- CSDN DevPress《速度快过东财，全推行情数据源 Skill 技能库开源啦》：
  https://devpress.csdn.net/v1/article/detail/160533503 （Basic/Pro/Expert 三级接口与权限）

---

### 9.24 QuantDash 评估：不接入（2026-12-08）

用户问「quantdash 呢」。查官方文档（简介页、Python 快速开始、定价页）后结论：
**与 §9.22 AlphaFeed 几乎是同一类产品，补不了任何关键缺口，不接入。**

官方「核心功能」只有五项：K 线数据、实时行情、五档盘口、日内分时、标的信息。
第三方实操文明确划线：「QuantDash 覆盖 A 股、美股、港股等市场的**交易型行情**，
**不提供财务和宏观数据**，这些仍需 Baostock、efinance 或 Tushare 等来源。」

| 我们的剩余缺口 | 现状 | QuantDash 能力 | 判定 |
|---|---|---|---|
| 2018–2019-06 资金流 | 真无解（§9.19） | 核心功能无资金流接口；SDK 对象仅 klines/quotes/depth/instruments | ❌ 无接口 |
| 指数成分历史 | 无解（§9.12） | 无指数/板块成分接口；标的池 `CN_Stock` 只是实时快照池 | ❌ 无接口 |
| 估值 pe/pb/市值 历史 | 已由 AKShare 解决（§9.16） | 官方明确「不提供财务和宏观数据」 | ❌ 无接口 |
| 财务 PIT 披露日 | efinance 已解决 2016+（§9.18） | 无财务接口 | ❌ 无接口 |
| 价量历史 | 16 年全量已落盘 | 日线**不限历史**且支持 `start_time`/`end_time` 区间 + `count`；但仅行情，无增量 | ❌ 无增量 |

**日线历史是它唯一比 AlphaFeed 强的地方**（官方定价页各档均注明日 K 线「不限历史」，
免费档即可用；分钟线才限近一年且需 Pro ¥98/月起）。但我们的价量已全量落盘 16 年，
这条优势对我们无效。

**需付费 + 口径冲突**：全市场快照 `universes=["CN_Stock"]`（5500+ 只一次拉完）从
Starter ¥58/月起，免费档实时快照仅 10/min、5 只/次；违反「免费优先」。复权提供
forward/backward/forward_additive/backward_additive/none 五种，引入会与自研
`quant_ingest/adjust.py` 审计链形成第二套口径（同 §9.13/9.22/9.23 风险）。

**规律性观察（第 6 个同类源）**：QuantDash 与 §9.22 AlphaFeed 在产品形态上高度雷同——
同样覆盖 A股/美股/港股、同样的五类核心功能、同样的 `CN_Stock` 标的池、同样的 5 种复权、
同样的 Starter/Pro/Expert 分级。这类「专业金融数据平台」交易型行情 API 可视作同一类产品：
**评估一个即可推及其余**。我们真正缺的两块（历史资金流、指数成分历史）都是历史时序问题，
筛选条件应直接卡死「支持历史区间 + 有该字段」，而非再看行情类平台。

**结论**：行情质量与工程体验好，但与我们 A 股日频选股的需求错配；当前不接入。
将来做日内/跨市场/实盘且愿付费时可重新评估。

**出处**：
- QuantDash 官方文档《简介》（核心功能五项清单）：https://docs.quantdash.net/
- 官方《Python SDK 快速开始》（`start_time`/`end_time` 区间、5 种复权、`CN_Stock` 标的池）：
  https://docs.quantdash.net/zh-Hans/sdk/python-quickstart
- 官方定价页（Free 10/min 5只/次、日K线不限历史；Starter ¥58/月、Pro ¥98/月、Expert ¥188/月）：
  https://quantdash.net/pricing/
- 腾讯云《A 股免费数据源选型：efinance 与 Baostock 的适用场景和局限》：
  https://cloud.tencent.com/developer/article/2798949 （原文「不提供财务和宏观数据」）
- 火山引擎《2026 年 Python 股票数据接口选型指南》：
  https://developer.volcengine.com/articles/7689024211028803647 （定位为跨市场/日内/批量场景）

---

### 9.25 全量市场调研：哪些数据源真正能补我们的缺口（2026-12-08）

用户要求「全量搜索市场上现有的数据源，看看哪些对我们数据有帮助」。
用 domain_search 做跨源深度检索，再对**每个候选的关键结论逐条实测/查官方文档**
（不照搬二手综述）。核心结论：**只有一个源能同时补我们两个真无解缺口——Tushare Pro；
但它需 2000 积分（付费专业群 5000 积分或赞助），是本项目首个需要真金白银的选项。**

#### 9.25.1 先明确「有帮助」的判定基准（当前真实缺口）

已解决的不算：价量 16 年全量、ST、估值（AKShare+FTShare）、财务三表+披露日
（同花顺+efinance+巨潮）、申万行业历史分类（akshare）。
**真缺口只剩两个**（§9.19/§9.12）：
1. **2018 ~ 2019-06 资金流**（约 18 个月）——NeoData 起点 2019-07，FTShare 起点 2024，
   AKShare/efinance/通达信均近 100 日。
2. **指数成分历史（PIT）**——所有已接入源都只有当期截面。

#### 9.25.2 逐源实测判定

| 数据源 | 历史资金流 | 指数成分历史 | 成本 | 判定 |
|---|---|---|---|---|
| **Tushare Pro** | ✅ `moneyflow` **数据开始于 2010 年**（官方原文），2000 积分，单次 6000 行、总量不限 | ✅ `index_weight` 2005 起月度成分+权重（2000 积分）；`index_member_all` 带 in_date/out_date PIT | 2000 积分门槛 | ✅ **唯一真能补两个缺口**；需决策是否付费 |
| 聚宽 JQData | ✅ `get_money_flow` **2015 至今**（日级）；分钟级需单独采购 | ✅ `get_index_stocks(date)` **2010 至今**，任意时点 | 试用 3 个月但历史限「距今 15~3 个月」；正式 ¥2000/年左右 | ⚠️ 能补但付费；试用窗口够不着 2018 |
| 米筐 RQData | ⚠️ 资金流入流出**仅企业版** | ✅ Indices 模块含成分与权重（2005 起股票） | 试用 15 天，正式约 ¥5000/年起 | ❌ 付费且资金流要企业版 |
| Wind / iFinD / Choice | ✅ 有（wsd 分类资金流） | ✅ `w.wset("sectorconstituent", date=...)` 任意时点 | Wind ~¥6.8 万/年、iFinD ~¥1 万/年、Choice ~¥1.2 万/年 | ❌ 机构级付费；iFinD MCP 2026-03 上线但 `capital-flow` REST 仅对自家客户端开放 |
| Baostock（免费） | ❌ 无资金流 | ⚠️ 仅三大宽基当期成分，无历史 | 免费 | ❌ 无增量 |
| AKShare（免费） | ❌ 近 100 交易日 | ⚠️ 见下方实测纠正 | 免费 | ❌ 无增量 |
| efinance（免费） | ❌ 近 100 交易日 | ❌ 无 | 免费 | ❌ 无增量 |

#### 9.25.3 两处必须纠正的二手错误（实测）

1. **AKShare `index_stock_hist` 已不存在**：多篇二手文章（含腾讯云 1671189）
   推荐 `ak.index_stock_hist(index="sh000300")` 拿 2005 年至今历史成分。
   **本机实测 akshare 1.20.74 报 `AttributeError: module 'akshare' has no attribute
   'index_stock_hist'`**，相近接口只有 `index_stock_info`/`index_stock_cons`（后者当期）。
   → 免费历史成分这条路**断了**，二手文章过期。
2. **`index_member_all` 不是指数成分 PIT**：二手综述称它能给指数 in_date/out_date，
   **官方文档（doc_id=335）实为「申万行业成分构成(分级)」**——给的是申万三级行业归属
   （l1/l2/l3_code + in_date/out_date），不是指数成分。真正的指数成分历史是
   `index_weight`（月度快照，需自行按相邻月差集推调入调出）或 `index_members`
   （带 in_date/out_date，但官方主站文档未列入公开接口清单，须核实权限）。

#### 9.25.4 已连接连接器实测（零新增成本优先）

- **通达信 `tdx_api_data` 资金流**（`entry=TdxSharePCCW.tdxf10_gg_jyds,
  fixedTag=zjlx, code=600519`）：实测返回 **20 行，2026-11-10~2026-12-07**，
  即近 20 个交易日；同响应另有 30 行复权因子（2002~2026）。→ **补不了 2018 资金流**。
- **Wind 连接器**：`get_index_fundamentals` 只给指数加权 PE/PB，非成分列表；
  `natural_language_get_edb_data` 限宏观 EDB。→ 无 PIT 成分接口。
- **iFinD 连接器**：`search_edb`/`fetch_edb` 限宏观及行业经济指标。→ 无 PIT 成分接口。
- **NeoData / 选股魔方**：见 §9.19，资金流起点 2019-07、行业仅截面。→ 无增量。

#### 9.25.5 Tushare 成本现实（官方积分规则原文）

官方积分规则（doc_id=13）：注册 100 分、改真实资料 20 分、推荐有效用户 50 分/人、
贡献代码 100~500 分、写文章 100~1000 分、提交 bug 5~50 分；
**付费微信专业群直接送 5000 积分**（doc_id=270）；赞助金额随意、不设限。
积分及权限**一年有效期**，「权限足够的话调取的数据总量不设限制」。
→ 达到 2000 积分的现实路径：①付费入群（最快，直接 5000）；②攒贡献/推荐
（慢，需至少 38 个推荐用户或若干篇高质量文章）；③赞助。
**这是本项目第一次出现「免费源无解、必须付费」的缺口**，需用户决策，
不擅自注册或付费。

#### 9.25.6 最终建议（按先易后难）

1. **零成本、立即做**：无需为新数据源付费就能推进的剩余工作——
   行业中性化接主链路（§9.19.3 遗留）、NeoData 资金流自动化续拉（已挂）、
   资金流「窗口截断」问题按 §9.24 日志诊断的 140 天窗口方案修正。
2. **需用户决策**：是否启用 Tushare Pro（2000 积分）补
   ①2018~2019-06 资金流 ②指数成分 PIT。若同意，先注册拿 token，
   写 `fetch_tushare_flow.py`（补 18 个月）+ `fetch_tushare_index_weight.py`（补 PIT），
   小样本对拍口径（Tushare 主力 = 大单+特大单，与 NeoData/FTShare 口径需核）后落库。
3. **备选（若不愿付费）**：JQData 正式账号 ¥2000/年左右也能补两块；
   指数成分历史可用「从今天起按月快照自建 PIT」——但**覆盖不了历史**，只能给将来用。

**出处**（本轮新增）：
- domain_search 跨源检索（Tushare/JQData/RQData/Wind/iFinD/Choice/AKShare/Baostock 全景 + 雪球实测）
- Tushare 官方文档 moneyflow（doc_id=170，「数据开始于 2010 年」、2000 积分）：
  https://tushare.pro/document/2?doc_id=170
- Tushare 官方文档 index_weight（doc_id=96，2005 起月度、2000 积分）：
  https://tushare.pro/document/2?doc_id=96
- Tushare 官方文档 index_member_all（doc_id=335，实为申万行业成分）：
  https://tushare.pro/document/2?doc_id=335
- Tushare 官方积分规则（doc_id=13，付费群送 5000 积分、一年有效）：
  https://tushare.pro/document/1?doc_id=13
- 聚宽 JQData 官方试用说明（doc_id=9830，历史限 15~3 个月、指数成分 2010 起）：
  https://www.joinquant.com/help/api/doc?id=9830
- 聚宽股票日分钟资金流向（doc_id=10665，2015 至今）：
  https://www.joinquant.com/help/api/doc?id=10665
- 实测：akshare 1.20.74 无 `index_stock_hist`；通达信 zjlx 近 20 日（本轮 agent 实调）

---

## 10. 原始待决策（已由用户答复）

1. ~~是否注册同花顺取 key~~ → **已提供，dump 权限 `code=0`，零成本成立**
2. ~~若需付费预算上限~~ → **不需要，不限累计调用次数**
3. ~~扩池目标 100 只还是全市场~~ → **全市场，已交付 5,583 只**

---

## 附：本次实测参数

- Wind: `get_stock_kline(600519.SH, 2014-01-01~2026-12-03, period=10, aftype=1, issusp=1, count=0)` → 3,141 行 / 394,034 字符
- 同花顺端点可达性：三个端点均 HTTP 200，无 key 返回 `{"code":2003,"message":"Missing X-api-key"}`
- fused 基线：2,919 分区 / 2014-12-01~2026-12-03 / 末分区 30 行 / 21 列
