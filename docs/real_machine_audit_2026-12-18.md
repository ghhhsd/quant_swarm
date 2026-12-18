# 真机测试审计报告（2026-12-18）

> **定位**：对所有可运行入口逐一真机实跑，回答"现有功能哪里还没接入真实数据 / 流程断开 / 设计存在问题"。
> 本文只陈述代码事实与实跑证据，每条带出处；推断单独标注。不提出新设计、不改代码。
> 证据分级：`[实跑]` 本次真机输出；`[代码]` 源码核对；`[推断]` 基于前两者的判断。

## 0. 结论摘要

真机跑通的部分：真实 provider 连通、LLM 主链路、L7 进化闭环（真实后端）、合成数据主链 12 步 Saga、L6 治理旁路（命令可用）、全历史多窗 OOS（见 Q124）。

发现的问题按严重度：

| 级别 | 问题 | 性质 |
|---|---|---|
| 高 | P1 主链真实 fused_all 数据下 12 步 Saga 极慢（>12min 未完，CPU 满载、非死锁） | `[实跑]`+`[代码]` 性能瓶颈 |
| 高 | P2 `verify_chain.py` 不认 SQLite 事件库，对 `.db` 按 JSONL 文本读 → UnicodeDecodeError | `[实跑]`+`[代码]` 工具未同步事实源切换 |
| 中 | P3 随仓库分发的 `scripts/events.jsonl` 事件链不完整（事件 281 prev_hash 不匹配） | `[实跑]` 样例库损坏 |
| 中 | P4 L7 真实 LLM 反思偶发 JSON 解析失败（2 次跑：1 次失败 0 提案、1 次成功 3 提案） | `[实跑]` 真实 LLM 输出非确定性 |
| 低 | P5 主链 STUB 模式不晋升 → 不写 skill_graded → L7/治理拿不到评分（设计如此，非 bug） | `[代码]`+`[实跑]` 需真机 LLM 才闭合 |
| 低 | P6 `smoke_connectivity.py` 探测模型名 `deepseek-flash` 与生产路由 `qwen3.7-plus`/服务端 `qwen-plus` 不一致（脚本注释已声明边界） | `[代码]` 已知边界 |
| 低 | P7 `codegen` 与 `analyst` 共用同一 LLM 实例（L1 弱独立性，主链每轮 WARN） | `[实跑]`+`[代码]` 已知设计债 |

## 1. 逐入口实跑结果

### 1.1 真实 provider 连通 —— PASS `[实跑]`
`scripts/smoke_connectivity.py`：deepseek 200 / qwen 200，连通 2/2。
细节：deepseek 返回 `model=deepseek-flash`，qwen 返回 `model=qwen-plus`。

### 1.2 LLM 主链路 —— PASS `[实跑]`
`scripts/smoke_llm_main.py`：role=narrator 路由到 `qwen3.7-plus`（服务端 `qwen-plus`），真实 HTTP 1.8s，`eval_anchor=qwen@qwen3.7-plus@qwen-plus@seg1`，exit=0。

### 1.3 L7 进化闭环（真实后端）—— 偶发失败 `[实跑]`
`scripts/smoke_l7_real_llm.py` 连跑两次：
- 第 1 次：exit=1，proposals=0，`llm failed: JSON 解析失败: Expecting value: line 20 column 23 (char 747)`。
- 第 2 次：exit=0，合法提案 3 条，全部通过 schema+白名单+作用域+数字出处校验。
结论：真实 LLM 输出格式非确定性导致偶发失败，非确定性代码 bug。解析器 `DefensiveParser._lenient_json_loads`（`qllm/defensive_parser.py:145-159`）只容错尾逗号，长 reasoning 文本含换行/非 JSON 字符时无法解析。

### 1.4 主链 Saga（STUB + 真实 fused_all）—— 超时 `[实跑]`
`scripts/run_agent_cycle.py --start-date 2024-01-01 --end-date 2025-12-31 --source-id fused_all --rounds 1`：
- 5min 超时版：exit=124，510 事件，6 步 started / 5 步 completed，3 个 backtested，卡在第 6 步。
- 12min 长版：CPU 累计 461s 满载、事件数停在 504（非死锁，是真计算），手动停止。
瓶颈 `[代码]`：`orchestrator.py:1284-1301` 每个因子在 `_compute_metrics` 调 `compute_main_chain_metrics`，其中 `main_chain_metrics.py:100-116` 的 `_oos_rank_ic` 对 485×5415 面板逐 27 窗算截面 rank IC（scipy rankdata），单因子 O(27×485×5415 log A)。一轮 9 候选 × codegen 重试放大。
性质：Q123 修复 R1 引入的性能代价，功能正确、需优化（非功能断裂）。

### 1.5 主链 Saga（STUB + 合成数据）—— PASS `[实跑]`
`--synthetic --n-days 300 --n-assets 30`：exit=0，N=9 / backtested=9 / promoted=0 / l7_finalized=0，快速完成。
注：`promoted=0` 是 STUB 纪律"不计 N/不晋升"（日志显式声明），非 bug。

### 1.6 L6 治理旁路 —— 命令可用，空库 0 观察 `[实跑]`
`scripts/run_l6_lifecycle_review.py --start-date 2020-01-01 --end-date 2025-12-31 --source-id fused_all`：exit=0，`observations=0 advanced=0 duplicates=0`。
原因 `[代码]`：`lifecycle_review.py:156` 从 `FACTOR_STATE_TRANSITION` 事件重建在池因子，本次是全新空库、无因子被种子化 → 必然 0 观察。这是"数据依赖、执行解耦"的设计：L6 需主链先产生 promoted 因子才能观察。
另：出现 `POLARS_MAX_BLOCKING_THREAD_COUNT reached (512)` UserWarning（性能/并发提示，非错误）。

### 1.7 事件链校验 —— FAIL `[实跑]`+`[代码]`
`scripts/verify_chain.py --path <SQLite .db>`：exit=1，`UnicodeDecodeError: 'utf-8' codec can't decode byte 0x8a`（`chain_verifier.py:63` 按文本行读 `.db`）。
`--path scripts/events.jsonl`：exit=1，`事件 281 (data_batch_committed): prev_hash 不匹配（期望 8c85196249f2，实际 GENESIS）`——随仓库分发的样例库链不完整。
代码事实：项目已切 SQLite 事实源（`create_event_log` 只返回 `SqliteEventLog`，`bootstrap.py:14-16`），但 `verify_chain.py` 仍假设 JSONL 文本输入，未同步。

### 1.8 L7 reflect dry-run —— PASS（门槛逻辑）`[实跑]`
`scripts/run_l7_reflect.py --event-log <主链库> --dry-run`：exit=0，`首次反思：评分 0 < 门槛 90`。
原因：主链库无 `skill_graded` 事件（STUB 不晋升），门槛判定逻辑本身正确。

### 1.9 报告导出 —— 缺事件 `[实跑]`
`scripts/export_report.py --path <主链库>`：exit=1，`事件流中没有 cross_cutting_report`。
代码事实：`cross_cutting_report` 由消融编排器写（`qagents/ablation/orchestrator.py:165`），主链 5min 超时版未跑到消融阶段 → 缺该事件。属超时连锁，非独立 bug。

## 2. 未接入真实数据 / 流程断开 / 设计问题清单

### 未接入真实数据
- **U1** `[代码]` 主链默认 STUB（`composition_root.py:202` --real opt-in），STUB 产物不晋升、不写 skill_graded。真实数据回测已接（Q123），但"晋升→L7 评分→reflect"闭环只有 `--real` 才能端到端跑通；本次未测 `--real` 全链（需真实 codegen + 多轮，成本高风险大）。
- **U2** `[代码]` `smoke_connectivity.py` 探测模型名与生产路由不一致（`deepseek-flash` vs `qwen3.7-plus`），探测通过 ≠ 生产配置可用（脚本注释已声明，Q96 接受）。

### 流程断开
- **F1** `[实跑]`+`[代码]` `verify_chain.py` 未适配 SQLite 事实源——这是事实源切换（`quant_swarm`→SQLite）后遗留的工具断层，当前无法用它校验任何生产事件库。
- **F2** `[实跑]` 样例库 `scripts/events.jsonl` 链断裂，作为分发样例会误导使用者。

### 设计问题
- **D1** `[实跑]`+`[代码]` 主链真实数据性能：Q123 的真实 OOS 判据（rank IC 全面板逐窗）让单因子求值成本剧增，主链一轮多候选在 fused_all 全量面板下 >12min。功能正确但不可用于快速迭代。
- **D2** `[实跑]`+`[代码]` L1 弱独立性：codegen 与 analyst 共用同一 LLM 实例，主链每轮 WARN，同源自证风险（v3.1 已标注的设计债）。
- **D3** `[实跑]` L7 真实 LLM 反思偶发失败（JSON 解析），解析器只容错尾逗号，真实长文本输出不稳定。

## 3. 边界与未测
- 未测 `--real` 全主链（真实 codegen + 晋升 + grade + reflect 端到端）：需真实 provider 多轮调用，本次仅验证各段独立冒烟。
- 未测 gvisor 沙箱主链（`verify_gvisor_*.py`）：需容器环境，README 标 v6.17 已验证，本次未复跑。
- 数据构建类脚本（build_*/fetch_*/fuse_*）：会改写 `D:\quant_data` 生产数据，本次不跑（只读审计原则）。

## 4. 出处
- 本次实跑命令与输出：2026-12-18 会话记录（工作日志 `2026-12-18.md` Q125）。
- 主链装配：`src/qops/composition_root.py:186-219`；`src/qorchestrator/orchestrator.py:1284-1301,1715-1890`。
- 性能瓶颈：`src/qagents/l6_skillstore/main_chain_metrics.py:100-116`。
- 事件库工厂：`src/qledger/event_log/bootstrap.py:14-16`。
- 校验脚本：`scripts/verify_chain.py:22-45`；`src/qledger/event_log/chain_verifier.py:63`。
- L7 写路径与门槛：`src/qorchestrator/orchestrator.py:1715-1890`；`src/qagents/l7_agent_evolution/reflect_gate.py`。
- 解析器：`src/qllm/defensive_parser.py:126-159`。
