# 真机测试审计报告（2026-12-18）

> **定位**：对所有可运行入口逐一真机实跑，回答"现有功能哪里还没接入真实数据 / 流程断开 / 设计存在问题"。
> 本文只陈述代码事实与实跑证据，每条带出处；推断单独标注。不提出新设计、不改代码。
> 证据分级：`[实跑]` 本次真机输出；`[代码]` 源码核对；`[推断]` 基于前两者的判断。

> **2026-12-18 晚间整改（Q126）**：本报告初版的 7 项问题已于当晚逐项核查——
> **P1/P2/P3/P4 已真实修复**（附 cProfile 定位与真机前后对比），**P6/P7 经核查为审计口径错误**
> （混淆了 provider 级模型名与画像级覆盖、实例身份与逐调用路由），已澄清为非 bug。
> 初版对 P1 的根因判断（"rank IC 逐窗计算"）经 cProfile 证伪，真实根因是 ndarray 逐元素递归序列化。
> 整改详情见 §5；以下 §0–§4 保留初版发现原貌供追溯，结论以 §5 为准。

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

---

## 5. 整改结果（2026-12-18 晚间，Q126）

用户对初版 7 项问题授权"全部都做"。逐项核查后分三类处理：**真 bug 真修（P1–P4）**、
**审计口径错误已澄清（P6/P7）**、**已知边界保留（P5）**。每项均带定向测试与真机证据。

### 5.1 P2 · verify_chain 适配 SQLite —— 已修复 `[实跑]`+`[代码]`
- **根因**：`verify_chain.py` 固定走 `ChainVerifier.verify_from_file()` 按 JSONL 文本逐行读，
  但项目已切 SQLite 唯一事实源，且 `create_event_log` 无视后缀——默认 `events.jsonl`
  实际是 SQLite 二进制 → `UnicodeDecodeError`。
- **修复**：`ChainVerifier.verify_from_path()` 按**文件魔数** `SQLite format 3\x00` 分派：
  SQLite 走 `SqliteEventLog.verify_chain()`（只验 prev_hash/content_hash，不验 timestamp
  ——timestamp 不进哈希链，SQLite 用 prev_id 作位置引用，套 ChainVerifier 的 timestamp
  单调检查会误报倒序）；JSONL 走旧路径。`verify_chain.py` 改用统一入口。
- **证据**：SQLite 库验链 `[OK] exit=0`；测试 4 项（含 SQLite/JSONL 双向篡改负向对照、
  `.jsonl` 后缀实为 SQLite 的魔数分派）全过。

### 5.2 P3 · 样例库链断裂 —— 已修复 `[实跑]`（并澄清：该文件未入库）
- **根因**：`scripts/events.jsonl` 最后一行 `data_batch_committed` 的 prev_hash 被重置为
  `GENESIS`（JSONL 时代"新段起点"），追加到旧段末尾形成跨段断裂。取证：该行 content_hash
  按 `prev=GENESIS` 自洽，确认是拼接而非篡改。
- **重要澄清**：`git ls-files scripts/events.jsonl` 为空且 `git check-ignore` 命中
  `.gitignore:32 events.jsonl`——它是**本地历史残留、未入库**，初版"随仓库分发"的说法不准。
- **修复**：按当前单一 append-only 链设计，重算末行 prev_hash 接上前一行 content_hash
  并同步重算 content_hash（`8c851962…`→新值），**保留全部 282 行历史，信息零丢失**。
- **证据**：`verify_chain.py --path scripts/events.jsonl` → `[OK] 282 事件 exit=0`；
  守卫测试 `test_sample_event_log.py` 在文件存在时断言链完整、缺省时 skip（不强制干净
  clone 拥有未跟踪文件）。

### 5.3 P4 · L7 真实 LLM JSON 解析偶发失败 —— 已修复 `[实跑]`+`[代码]`
- **根因**：`DefensiveParser` 用 greedy `\{.*\}` 提取——前置裸文本里的 `{`（如「基于 {因子}」）
  成错误起点、尾随说明被吞进尾部；字符串内裸换行未转义（真实失败 `line 20 column 23`
  即此类）。探针复现 3 种失败形态（前置文本 / 裸换行 / 尾部说明）。
- **修复**：`_iter_json_candidates()` 用括号平衡扫描产出所有候选块（跳过字符串内转义），
  逐候选尝试解析；`_lenient_json_loads()` 增加"字符串内裸控制字符转义"（仅字符串内，不动
  结构空白）；所有失败统一抛 `ParseError` 让逐候选循环能继续。
- **证据**：探针 5 种形态全过；定向 8 项（含 3 项负向对照：无 JSON 块 / 类型错误 /
  语法错误仍拒绝）全过。**真机 L7 连跑 3 次：3 次均无 JSON 解析失败**（RUN1/2 各 3 提案
  通过全部校验；RUN3 触发"数字 0.16 无出处"被防编造护栏正确拦截——安全机制生效，非 bug）。

### 5.4 P1 · 主链真实数据性能 —— 已修复 `[实跑]`+`[代码]`（根因与初版判断不同）
- **初版判断被证伪**：初版归因"rank IC 逐窗计算"是错的。profile 实测 `rank_ic_series`
  单次仅 0.46s，不是瓶颈。
- **cProfile 真根因**：真实主链 653s，`_compute_metrics` 9 次占 611s（93%），其中
  `subprocess_executor._jsonable` 被调用 **4.25 亿次**（`isinstance` 17 亿次）占 433s——
  每个因子把 485×5415 面板字段逐元素递归转 JSON，9 因子放大。
- **修复**：`_jsonable` 对数值 ndarray 改用 `.tolist()` 一次性 C 层转换（快 ~100x），
  仅 datetime/object dtype 数组走递归 ISO 转换。runner 端 `np.asarray(dtype=float)` 还原，
  数值逐位一致。
- **证据**：定向 4 项（数值逐位一致 + ≥5x 加速守卫 + datetime 负向对照 + 混合环境）
  全过；**真机主链 653s → 217s（3x），且从"12min 超时"变为"完整跑完 exit=0，
  N=9/backtested=9"**。剩余 217s 主要是子进程冷启动（9 次 import + 面板 JSON 传输），
  属架构性成本；`evaluate_batch` 一次子进程求多因子的进一步优化因 features 注入缺失
  （batch 路径不传 features，扩展特征表达式会 NameError）暂不启用，另立专项。

### 5.5 P6 / P7 · 审计口径澄清（非 bug）`[代码]`
- **P6**：`smoke_connectivity.py` 探测的 provider 级 pinned_model（`deepseek-flash` /
  `qwen-plus`）与 `config.py:80,94` **完全一致**；`qwen3.7-plus` 是画像级 `REASONING_MODEL`
  覆盖（另一层次）。初版把两层模型名混为一谈。不改代码。
- **P7**：`AuditedLLMClient.complete()` 每次调用按冻结路由表校验 provider
  （`assert_route_honored`），与 client 实例身份无关；生产共享单实例是单 provider 场景的
  设计选择，拆实例不改路由结果。不改代码。

### 5.6 保留边界
- **P5**：STUB 模式不晋升、不写 skill_graded → L7/治理拿不到评分，是设计纪律（STUB 产物
  不计 N/不晋升），需 `--real` 多轮才端到端闭合，本次未测全链（成本高）。
- **`--real` 全主链 / gvisor / 数据构建脚本**：仍未跑（真实 provider 多轮 / 需容器 / 会改写
  生产数据），见 §3。

### 5.7 整改后测试基线
- 新增测试：P2 4 项 + P3 1 项 + P4 8 项 + P1 4 项 = 17 项。
- 最终全量：`1553 passed / 5 skipped / 0 failed`（基线 1536 + 17，零回归）。
- 测试临时产物已按纪律清理；代码改动为 `chain_verifier.py` / `verify_chain.py` /
  `defensive_parser.py` / `subprocess_executor.py` + 样例库末行 + 4 个测试文件。

---

## 6. Q127 追加：真实数据 × 真实 LLM 全入口复跑（2026-12-18）

### 6.1 闭合项
- **P5（--real 全主链）已闭合**：`.venv/Scripts/python scripts/run_agent_cycle.py --real --data-root D:/quant_data --source-id fused_all --start-date 2023-01-01 --end-date 2026-12-15 --rounds 1 --total-budget 9 --event-log D:/qs_realrun/real_main3.db`，exit=0 / 22m28s / 面板 957×5573；`N=9 / backtested=4 / promoted=0`。4 个真实表达式来自 LLM（`-ts_std(returns,60)`、`sign(1.0/amihud - (ts_mean(1.0/amihud,240) - ts_std(1.0/amihud,240)))`、`ts_rank(returns,250)`、`sign(-skewness_60)*(kurtosis_20-3)`）；2 次门控裁决分别因 statistical 与 layered_backtest 拒绝。`promoted=0` 是门控基于真实数据的裁决结果，不是链路断裂。
- **下游闭环**：同一事件库上 L6（`observations=0`，因无晋升因子）、L7 `--real`（4 条评分达门槛，`proposals=0`，锚点已写）、`verify_chain`（447 条事件，`[OK]`）与 `export_report`（exit=0）均跑通。**Q128 更正**：此处 L7 `proposals=0` 并非「无正向信号」，而是 `run_l7_reflect.py` 未加载 `.env`，provider 回落无密钥 openai 导致调用失败被 best-effort 吞掉；补 `_load_env` 后以 4 条真实评分复跑产出 3 条提案。
- **Effect 读回**：RESUME 首跑写 107 条 Effect；READ_ONLY 重建 exit=0、`N=0`、事件数 462→462 零 append；RESUME 幂等重放 exit=0、`N=0`、LLM 调用 74→74 无新增，Effect 读回 107 条（新增事件仅重算/审计类：`backtested` 3→6、`codegen_failed` 5→10）。普通（mode=off）首跑 Effect=0，READ_ONLY 在其上按设计 fail-closed（`StateWriteReplayStop`，零 append），不是 bug——读回重建须以带 Effect 的 run 为源。
- **STUB 世界纪律**：STUB + 真实面板重跑 exit=0，`N=0 / backtested=7 / promoted=0`；34 条 trial 全部 `counted_in_n=False`，其中 25 条显式 `mode=stub`。此前（修复前）STUB 曾出现 `promoted=1`，现已由运行模式注入 + 4 项守卫锁死。

### 6.2 本轮新发现并修复
- **隔离求值超时（P8）**：真机首跑把 fused_all 全字段（18 列 × 957×5573）逐次 JSON 传入子进程，单因子 payload 约 1.09GB、父进程序列化 20s + 子进程解析 40s，超过 30s 隔离超时。修复：`FactorEvaluator._fields_for_code()` 按 AST 引用名裁剪字段（单字段约 110MB，数值逐位一致），`SandboxLayer` 默认超时 30s→60s。定向 6 项守卫。
- **门控 payload 非 JSON 原生类型（P9）**：`NarrativeConsistencyChecker.check_decay()` 返回 `np.bool_`，numpy 2.x 下不可 `json.dumps`，候选通过全部门后写 `GATE_DECISION` 会 TypeError。修复：一致性检查返回 `bool`，`GateDecision.to_dict()` 增 `_json_safe()` 递归归一化（ndarray `.tolist()`）。定向 6 项守卫。
- **L2 输出解析（P10）**：真实 LLM 在合法 JSON 后夹带推理框架标记导致 `json.loads` 报 `Extra data`；辩论角色推理 token 吃掉大部分预算、`finish_reason=length` 截断。修复：`BaseAgent._parse_json_output()` 失败后复用 `DefensiveParser` 候选块提取兜底（仍走原 schema 严格校验），`DebateAgent.max_tokens` 2048→4096。定向 5 项守卫。修复后 9 候选中 4 个成功编码并回测（修复前仅 1 个）。
- **export_report 不可达（P11）**：审计原判"超时连锁、非独立 bug"被完整跑证伪——主链只写 `ablation_done` 摘要（`summary_only=true`），从不跑消融编排器，故主链库恒无 `cross_cutting_report`，导出脚本恒 exit=1。修复：消费者侧按真实事件（ablation/gate/backtest/grade/trial）降级出报告，明确标注"事件流降级、未推断补全"；空库仍显式失败；原事件存在时原路径零行为变更。定向 3 项守卫。

### 6.3 未闭合边界（如实保留）
- 5 个候选编码失败：1 个 schema 缺 `strength`（推理输出截断残留）、4 个 `budget_exceeded`（请求 3401/4200/756/699，剩余 421~1778）——属平台 token 配额与推理预算，不是代码 bug；2 个候选被裁判短路。
- 3 个真机数值警告：`skew/kurtosis` 小样本 NaN 与 `Precision loss` 警告，均来自 `features/library.py` 的滚动统计，未导致失败；是否抑制另案。
- R6 batch_id 常量、Q120 ②③④（窗口策略/universe/日频增量）仍待拍板；`evaluate_batch` features 缺失仍另立专项。

### 6.4 测试基线
- 本轮新增 24 项（纪律 4 + 隔离 6 + 门控 6 + 解析 5 + 导出 3），全量 `1577 passed / 5 skipped / 0 failed`。
