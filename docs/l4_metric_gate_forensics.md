# L4 指标与 VaG 门控口径偏差：代码取证报告

> 状态：**取证结论已达成代码共识（台账 Q119 / CONCLUDED）**；修复方案待拍板（台账 Q120 / TODO）。
> 日期：2026-12-16。触发：用户提供三方代码取证分析，问"你觉得怎么样"；复核后确认核心论断成立。
> 本文为**纯取证留档**：不改主链口径、不重跑基线。带行号引用，区分【代码事实】/【本次实跑】/【设计推断】/【待拍板】。

---

## 0. 一句话结论

当前主链的门控在**用一个恒等零的假指标做真决策**：L4 的 `sharpe = ic*3 ≈ 0`，被当作 `net_sharpe` 记进 trial 并喂给 BH-FDR 批次检验；统计门的 "OOS Sharpe" 实际是"因子值的 mean/std×√252"而非收益 Sharpe。这不是新发现的缺陷，而是 Q110 已记录的 `oos_ic` 伪值问题的更基础一层——旁路（`oos_metrics.py`）早已存在，却始终没有接回主门。

由此三问的答案被重新定性：所谓"全量 vs 精选""特定窗口 vs 全部""增量一天的差异"都排在后面；**门控口径不修，前两者的改善不会改变"门控在判假指标"这一事实**。

---

## 1. L4 指标恒等零，且被当作真指标使用

**【代码事实】** `src/qorchestrator/orchestrator.py:1275-1280`：

```python
if arr.ndim == 2 and arr.shape[1] > 0:
    centered = arr - arr.mean(axis=1, keepdims=True)
    ic = float(np.nanmean(centered)) if centered.size else 0.0
else:
    ic = 0.0
return _M(ic, ic * 3.0, arr.shape[0] if arr.ndim else 0, arr)
```

先做行内去均值再取全局 `nanmean`——每行减去自身均值后求和必然 ≈ 0（浮点残差数量级）。`sharpe=ic*3 ≈ 0`。

**【代码事实】** 这个值被记为 trial 的 `net_sharpe`（`orchestrator.py:1216-1223`）：

```python
ctx["gov"].record_trial(
    ctx["batch_id"], item["hid"],
    net_sharpe=metrics.sharpe,
    n_obs=metrics.n_obs,
    ...
)
```

而 `net_sharpe` 是 BH-FDR 批次 p 值的输入（`src/qagents/l5_vag/statistical.py:72-84`，对每条 `batch_record.net_sharpe` 走 `sharpe_to_pvalue`）。

**【本次实跑】** 按 `orchestrator.py:1275-1280` 同一公式，三种形状：

| 形状 | ic | sharpe = ic×3 |
|---|---|---|
| (118, 30) | 3.889e-18 | 1.167e-17 |
| (2428, 5576) | -7.043e-19 | -2.113e-18 |
| (50, 1) | 0.000e+00 | 0.000e+00 |

恒零成立，与用户提供的实测（1e-16~1e-18）量级一致。

---

## 2. 统计门吃的是"因子值",不是"收益"

**【代码事实】** `orchestrator.py:1325-1337` 调用门控时：

```python
decision = self.gate.evaluate(
    fid=item["hid"],
    net_returns=metrics.values,       # 因子值矩阵，不是收益
    factor_returns=metrics.values,    # 同上
    forward_returns=None,
    factor_values=metrics.values,
    fwd_returns=None,
    ...
)
```

`net_returns` 和 `factor_returns` 都是 `metrics.values`（因子值矩阵），`forward_returns` / `fwd_returns` 均置 `None`。

门控侧 `src/qagents/l5_vag/gate.py:126-136`：

```python
windows = walk_forward_split(len(net_returns), self.oos_train_window,
                             self.oos_window, self.oos_step)
oos_sharpes = rolling_oos_sharpes(net_returns, windows)
n_obs = n_obs_per_window or self.oos_window
```

`rolling_oos_sharpes`（`src/qagents/l5_vag/oos.py:49-63`）对二维输入逐窗算 `mean/std*√252`。因此门控判的是"因子值自身的均值/标准差比"——**价格类水平因子天然偏大、中心化因子天然偏小**。

**【设计推断 — 非实测，待验证】** "价格类水平因子天然通过、中心化因子天然失败"是从上述 mean/std 口径推出的方向性判断，**不是实测结论**，必须接真实回测后验证，不得当结论传播。

**【代码事实】** `n_obs` 走 `n_obs_per_window or self.oos_window`，调用方未传 `n_obs_per_window`，故恒为 252（`gate.py:132`）；DSR/p 值不随真实样本长度变化。

**【代码事实】** 两个下游门因缺参被整体跳过：
- 经济性硬门：`gate.py:179-181` 要求 `gross_returns` + `positions` + `turnover` 三者齐备才运行，主链未传。
- 分层回测：`gate.py:209` 要求 `factor_values is not None and fwd_returns is not None`，主链 `fwd_returns=None`，故跳过。
- 消融同样用假指标：`orchestrator.py:1444-1449` 的 `baseline_sharpe=item.get("metrics").sharpe`（即恒零值）。

**【代码事实】** 冻结阈值 `src/qledger/config.py:65-84`：`fdr_alpha=0.10`、`dsr_threshold=0.95`、`marginal_gain_threshold=0.02`、`min_oos_sharpe=0.3`。硬切阈值叠加恒零输入，使批次判定对真实数据几乎不敏感。

---

## 3. OOS 短窗口静默退化

**【代码事实】** `src/qagents/l5_vag/oos.py:24-46`：`walk_forward_split(n_obs, train_window=500, oos_window=252, step=63)` 当 `n_obs < 500+252` 时不产生任何窗口，走 `if not windows` 分支退化为单个窗口——`train_end=max(1, n_obs-252)`、`oos_start=max(1, n_obs-252)`、`oos_end=n_obs`，即 train≈1 天、OOS≈全样本，**不是真正的样本外判定**。

主链构造 VaGGate 时未传 oos 参数（`orchestrator.py:1414-1416`），用默认 500/252/63。

**【本次实跑】** `walk_forward_split(T, 500, 252, 63)`：

| 窗口 | T | OOS 窗口数 | 首个窗口 |
|---|---|---|---|
| 半年级（Q95 真实跑量级） | 118 | **1（退化）** | train 0-1, OOS 1-118 |
| fused_all 全历史 | 2428 | 27 | train 0-500, OOS 500-752 |
| fused 全历史 | 2928 | 35 | train 0-500, OOS 500-752 |

与用户提供的表格完全一致。结论：半年级窗口在当前参数下做不了样本外判定；要成立需窗口 ≥ 752 交易日（约 3 年）或显式改 train/oos。

---

## 4. 真正让跨日结果不可比的不是"多一天数据"

**【代码事实】** 数据窗口只进 L4 指标与边际增益的组合构建（`orchestrator.py:1211`、`1394-1412`）。LLM 侧不依赖窗口：
- narrator prompt 仅 family/policy_hash/hid（`src/qagents/l1_favor/narrator.py:115-125`）；
- codegen prompt 是叙事+辩论+DSL 符号表（`src/qagents/l2_agents/codegen.py:56-63`）；
- 缓存仅 `temperature==0 and not tools` 命中（`src/qllm/cache.py:23-25`），而 narrator 0.7 / analyst 0.5 / debate 0.8 / codegen 0.3 全 >0 → **真机每次重采样、无缓存**。

**【代码事实】** 其他结构性来源：
- 窗口变 → 指纹变（`fused_panel.py:82-111`）→ `data_version` 变（`composition_root.py:175-183`）→ 跨日 run 不可互认重放；
- `N` 是进程内内存态、`batch_id` 默认常量 `batch_001`，跨天不累积；
- FactorMemory 池随天数增长改变去重与防冗余判定（`orchestrator.py:1032-1042` 去重参照、`1351-1388` 防冗余池）。

**【设计推断】** 单看"多一天"对统计量的影响是 O(1/T)：T=118 约 0.85%、T=2428 约 0.04%，均值/标准差类统计量不会因一天翻转。**但在当前恒零口径下"多一天"没有经济含义**；真正让结果不可比的是：LLM 采样、窗口结构变化（OOS 窗数 1→27）、FactorMemory 池增长。

---

## 5. 与 Q110 的关系：不是从零发现

台账 Q110（`docs/discussion_ledger.md:1106-1130`）已记录：
- `_compute_metrics` 的 `ic*3` 是"伪 sharpe"；
- 真实 OOS 旁路 `src/qagents/l6_skillstore/oos_metrics.py:121-183`（`oos_metrics_from_arrays`：因子矩阵 + 前瞻收益矩阵 → 多空组合收益 → 逐窗真实 Sharpe + rank IC），经 `lifecycle_review.py:136/167/304`（`build_observations_from_panel` → `evaluate_factor_oos`）调用，CLI 入口 `scripts/run_l6_lifecycle_review.py:55`；
- 该旁路**严格隔离 VAG**：不写 VAG_DECISION、不改 trial verdict、不碰 effect_key。

本取证报告的新意在两点：
1. 旁路已存在并验证过，却**始终没有接回主门**——缺的是接线与决策，不是从零造轮子；
2. L4 的 `ic*3≈0` 比 `oos_ic` 更基础——**BH-FDR 批次 p 值就建立在这个恒零 `net_sharpe` 之上**（`statistical.py:72-84`），即整条统计门的显著性判定根基是常数。

因此修复难度低于"全新缺陷"：旁路可复用，接线 + 口径替换 + 评审即可。

---

## 6. 待拍板（台账 Q120 / TODO，单独立项）

按优先级排序：

1. **L4 指标换真实回测** —— 当前 `sharpe=ic*3≈0`、门控判因子值而非收益。此项决定"增量一天是否有意义"的前提是否成立；不修则其余改动都不改变门控判假指标这一事实。
2. **窗口策略** —— 固定滚动 vs 扩展；是否把 `train/oos` 显式传进 VaGGate（现用默认 500/252/63，`orchestrator.py:1414-1416`）。
3. **universe 是否接真实筛选** —— 通路存在（`universe_source.py:407-421` 的 IPO/退市过滤需 universe 非空），但组合根不传 `universe_df`（`composition_root.py:117-126`），实际不生效；`--universe` 只作指纹标签。
4. **是否仍需要"日频增量重跑"动作本身** —— 按当前口径，其边际信息量远低于把门控接到真实回测。

**卡点**：以上改动会触及 trial verdict、replay 指纹与全量基线（Q110 已标注此后果），属必须先评审再动手的变更。本批不做，仅留档。

---

## 7. 出处清单

- `src/qorchestrator/orchestrator.py`：`1211`、`1216-1223`、`1275-1280`、`1320-1337`、`1351-1388`、`1390-1449`
- `src/qagents/l5_vag/gate.py`：`126-136`、`179-181`、`209-213`
- `src/qagents/l5_vag/oos.py`：`24-46`、`49-63`
- `src/qagents/l5_vag/statistical.py`：`66-89`
- `src/qllm/cache.py`：`23-25`
- `src/qledger/config.py`：`65-84`
- `src/qagents/l1_favor/narrator.py`：`115-125`；`src/qagents/l2_agents/codegen.py`：`56-63`
- `src/qagents/l6_skillstore/oos_metrics.py`：`121-183`；`src/qagents/l6_skillstore/lifecycle_review.py:136/167/304`；`scripts/run_l6_lifecycle_review.py:55`
- `docs/discussion_ledger.md`：Q110、Q119、Q120
- 本次内联实跑（2026-12-16）：L4 ic 三种形状 1e-18 量级；`walk_forward_split` 窗口数 T=118→1 / 2428→27 / 2928→35
