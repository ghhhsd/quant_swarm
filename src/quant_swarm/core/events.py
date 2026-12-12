"""流程事件名常量表（冷启动因子挖掘链路）。

为什么需要：
- 设计文档里的阶段事件名过去只散落在 trial_counter 的枚举值和各处字符串里，
  导致"流程说的事件"与"代码写的事件"对不上，血统链无法按阶段回放。
- 本模块是流程事件名的唯一权威来源。新增阶段事件必须先在此登记。

注意：
- 本表只覆盖流程阶段事件（阶段 0-10）。内部审计事件（trial_recorded /
  vag_decision / factor_state_transition / saga_step_failed 等）仍由各自模块
  定义，二者并存——前者是"对外承诺的阶段语义"，后者是"对内审计细节"。
"""

# 阶段 1：确定性选方向
DIRECTION_SELECTED = "direction_selected"

# 阶段 2：Narrator 叙事
NARRATIVE_PROPOSED = "narrative_proposed"

# 阶段 3：代理粗筛（成本闸门）
PROXY_SCREENED = "proxy_screened"

# 阶段 4：L2 编码
L2_ENCODED = "l2_encoded"
CODEGEN_FAILED = "codegen_failed"

# 阶段 5：回测沙箱
BACKTESTED = "backtested"
STAGE_UPGRADED = "stage_upgraded"

# 阶段 6：统计门
GATE_DECISION = "gate_decision"
GATE_NO_TRIALS = "gate_no_trials"
# v6.21：过拟合防线（PBO / 矩阵去噪）
PBO_COMPUTED = "pbo_computed"
PBO_INSUFFICIENT_SAMPLE = "pbo_insufficient_sample"
DENOISE_APPLIED = "denoise_applied"
DENOISE_ORTHOGONALIZED = "denoise_orthogonalized"

# 阶段 7：消融与归因
ABLATION_DONE = "ablation_done"

# 阶段 8：Shadow 观察期
SHADOW_STARTED = "shadow_started"
SHADOW_ENDED = "shadow_ended"

# 阶段 9：Promotion 转正
PROMOTED = "promoted"
RETRACTED = "retracted"

# 阶段 10：L7 反馈进化
PROMPT_LEARNING_VERIFICATION_RESULT = "prompt_learning_verification_result"

# 阶段 0：冻结前置
INVARIANTS_VERIFIED = "invariants_verified"
PARAMS_COMMITTED = "params_committed"

# v5.4：用户叙事 + 自主探索双入口
POLICY_INPUTS_SNAPSHOT = "policy_inputs_snapshot"
BUDGET_ALLOCATED = "budget_allocated"
NARRATIVE_INTAKE_ACCEPTED = "narrative_intake_accepted"
NARRATIVE_INTAKE_REJECTED = "narrative_intake_rejected"
FAMILY_PROPOSAL = "family_proposal"
FAMILY_PROPOSAL_DECIDED = "family_proposal_decided"
TAXONOMY_VERSION_COMMITTED = "taxonomy_version_committed"
DRIFT_ALERT = "drift_alert"
SHADOW_FINALIZED = "shadow_finalized"

# v5.5：上下文工程与记忆系统
CONTEXT_COMPACTED = "context_compacted"
MEMORY_RECORDED = "memory_recorded"
PROJECTION_CHECKSUM_MISMATCH = "projection_checksum_mismatch"
LEARNING_INJECTED = "learning_injected"
MEMORY_MISSING_ROLE = "memory_missing_role"  # working memory 缺 agent_role 的告警（不静默兜底）

# 内部审计事件（供各模块引用，保持单一来源）
TRIAL_RECORDED = "trial_recorded"
VAG_DECISION = "vag_decision"
FACTOR_STATE_TRANSITION = "factor_state_transition"
FACTOR_WEIGHT_UPDATED = "factor_weight_updated"
# v5.6 批次 A：FSM 非法迁移拒绝留痕（断言"非法迁移拒绝"的生产证据）
FACTOR_TRANSITION_REJECTED = "factor_transition_rejected"

# v5.7 E1：Skill 契约红线。任何自动机制试图写契约层 → 拒绝并留痕。
CONTRACT_WRITE_REJECTED = "contract_write_rejected"
CONTRACT_HASH_MISMATCH = "contract_hash_mismatch"
# Skill 技能图无环 / 工具白名单装载失败（E1 断言 10）
SKILL_GRAPH_CYCLE_REJECTED = "skill_graph_cycle_rejected"
SKILL_TOOL_UNREGISTERED = "skill_tool_unregistered"

# v5.7 E2：经验层运行时治理（容量老化 / scope / 冲突清算）
LEARNINGS_ARCHIVED = "learnings_archived"        # 容量超限或老化淘汰（可复活）
LEARNINGS_REVIVED = "learnings_revived"          # 归档项复活
LEARNING_CONFLICT_DETECTED = "learning_conflict_detected"  # 互斥经验入人工清算队列
LEARNING_CONFLICT_CLEARED = "learning_conflict_cleared"    # 人工清算放行
# v5.7 E3：评估锚点准入与基线回滚
EVOLUTION_ANCHOR_REJECTED = "evolution_anchor_rejected"    # 无 eval_anchor 拒绝进化
BASELINE_REGRESSION_RETRACTED = "baseline_regression_retracted"  # 黄金用例指标下降自动撤回

# v5.8 P0：Session 跨轮延续 + 记忆读回
SESSION_RESUMED = "session_resumed"                 # 显式 session_id 跨轮复用
SESSION_ID_MISMATCH = "session_id_mismatch"         # 外部 id 与投影 id 冲突，确定性拒绝
SESSION_MEMORY_INJECTED = "session_memory_injected"  # 会话记忆进入 agent prompt 的留痕

# v5.9 G1：协作图通行记录（每节点三态 + 每条边的通行/跳过）
SAGA_STEP_STARTED = "saga_step_started"
SAGA_STEP_COMPLETED = "saga_step_completed"
SAGA_STEP_SKIPPED = "saga_step_skipped"
SAGA_STEP_FAILED = "saga_step_failed"
SAGA_STEP_COMPENSATED = "saga_step_compensated"
SAGA_EDGE_TRAVERSED = "saga_edge_traversed"
SAGA_EDGE_SKIPPED = "saga_edge_skipped"          # 带 skip_reason，证明非漏执行
SAGA_COMPENSATION_N_PRESERVED = "saga_compensation_n_preserved"
SAGA_COMPENSATION_N_VIOLATION = "saga_compensation_n_violation"

# v5.9 G4：裁判三票串行短路（未执行的票也留痕，不伪造判定）
REFEREE_VOTE_CAST = "referee_vote_cast"
REFEREE_SHORT_CIRCUIT = "referee_short_circuit"
FACTOR_REFEREE_REJECTED = "factor_referee_rejected"

# v5.9 G5：agent-hop trace（权威数据在事件流，span 只挂 event_ref）
AGENT_HOP_STARTED = "agent_hop_started"
AGENT_HOP_COMPLETED = "agent_hop_completed"

# v5.8 P1：EventLog 检查点与增量投影
CHECKPOINT_CREATED = "checkpoint_created"
CHECKPOINT_RESTORED = "checkpoint_restored"
CHECKPOINT_REJECTED = "checkpoint_rejected"         # 位点/哈希对账失败，拒绝恢复

# v6.0：provider 血统治理（冻结路由 + 服务端版本 + 降级隔离）
MODEL_CONFIG_CHANGED = "model_config_changed"       # 服务端实际版本变化 → 新评分段
CHECKPOINT_DRIFT_SUSPECTED = "checkpoint_drift_suspected"  # 同段内评分漂移且无版本变更解释（检查点级漂移疑似，仅告警不切段）
PROVIDER_SWITCHED = "provider_switched"             # 仅显式带审批的路由变更
PROVIDER_FALLBACK_REJECTED = "provider_fallback_rejected"  # 熔断时拒绝静默切换
PROVIDER_ROUTING_VIOLATION = "provider_routing_violation"  # 显式 provider 覆盖冻结表
DEGRADED_PRODUCT_QUARANTINED = "degraded_product_quarantined"

# v6.1：工具层血统（purity 二分 / 重放语义 / 参数级 PIT / MCP 边界）
TOOL_INVOKED = "tool_invoked"
TOOL_COMPLETED = "tool_completed"
TOOL_REPLAY_SKIPPED = "tool_replay_skipped"
TOOL_REPLAY_REJECTED = "tool_replay_rejected"
TOOL_PIT_VIOLATION = "tool_pit_violation"
TOOL_TRIAL_ACCOUNTING = "tool_trial_accounting"
TOOL_INFRA_FAILURE = "tool_infra_failure"
MCP_CALL_AUDITED = "mcp_call_audited"
MCP_HIDDEN_STATE_REJECTED = "mcp_hidden_state_rejected"

# v6.20：内部审计事件补登（此前散落为字符串字面量，现收敛为单一真相源）
# 数据层 / 存储层
DATA_LOADED = "data_loaded"
DATA_APPENDED = "data_appended"
DATA_BATCH_COMMITTED = "data_batch_committed"
DATA_EXTRA_FIELDS = "data_extra_fields"
DATA_RETIRED = "data_retired"
FACTS_ARCHIVED = "facts_archived"  # L0 事实段归档（移动+留痕，永不删除）
DATA_SOURCE_REGISTERED = "data_source_registered"
APPEND_NOOP = "append_noop"
INGEST_COMPLETED = "ingest_completed"
INDEX_STANDARDIZED = "index_standardized"
MULTI_SOURCE_ALIGNED = "multi_source_aligned"
MULTI_SOURCE_PANEL_LOADED = "multi_source_panel_loaded"
REAL_PANEL_LOADED = "real_panel_loaded"
HOLDOUT_ACCESS = "holdout_access"
# 各数据源抓取留痕
BAOSTOCK_DAILY_FETCHED = "baostock_daily_fetched"
BAOSTOCK_FUNDAMENTAL_FETCHED = "baostock_fundamental_fetched"
# v6.23 M2/M3/M4：股票池/行业/股息 静态低频数据源
UNIVERSE_FETCHED = "universe_fetched"
INDUSTRY_FETCHED = "industry_fetched"
DIVIDEND_FETCHED = "dividend_fetched"
EASTMONEY_FLOW_FETCHED = "eastmoney_flow_fetched"
FTSHARE_FETCHED = "ftshare_fetched"
TENCENT_HISTORY_FETCHED = "tencent_history_fetched"
ZHITU_HISTORY_FETCHED = "zhitu_history_fetched"
WUDAO_PARTIAL_FETCH = "wudao_partial_fetch"
WUDAO_QUOTA_EXHAUSTED = "wudao_quota_exhausted"
# 运行模式 / 运维门面（v2 §7 阶段 3/5）
RUN_MODE_ENTERED = "run_mode_entered"          # 桩世界/真机世界显式进入（含模式指纹）
RUN_CONTEXT_CLOSED = "run_context_closed"      # 一次运行的调度/成本/trace 摘要落地
# LLM 调用 / provider 运维
LLM_CALL_INITIATED = "llm_call_initiated"
LLM_CALL_COMPLETED = "llm_call_completed"
LLM_CALL_FAILED = "llm_call_failed"
LLM_CALL_RETRIED = "llm_call_retried"
COST_BUDGET_EXCEEDED = "cost_budget_exceeded"
PROVIDER_PAUSED = "provider_paused"
PROVIDER_RESUMED = "provider_resumed"
PROVIDER_CALL_BLOCKED_PAUSED = "provider_call_blocked_paused"
JUDGE_CONFIG_CHANGED = "judge_config_changed"
# 特征 / 配置 / 阈值
FEATURE_REGISTERED = "feature_registered"
FEATURE_CACHE_HIT = "feature_cache_hit"
FEATURE_CACHE_MISS = "feature_cache_miss"
FEATURE_CACHE_SAVED = "feature_cache_saved"
CONFIG_VERSION_REGISTERED = "config_version_registered"
CONFIG_VERSION_UPDATED = "config_version_updated"
CONFIG_VERSION_REGISTER_FAILED = "config_version_register_failed"
FAMILY_REGISTERED = "family_registered"
THRESHOLD_COMMITTED = "threshold_committed"
TOOL_REGISTERED = "tool_registered"
INVARIANT_ACCESSED = "invariant_accessed"
INVARIANT_VIOLATION = "invariant_violation"
# L0 治理 / 失败分流
FAILURE_RECORDED = "failure_recorded"
DIFFICULTY_SIGNAL = "difficulty_signal"
DIFFICULTY_ESCALATION = "difficulty_escalation"
AGENT_TRACE = "agent_trace"
# L1/L2 叙事与假设
NARRATIVE_COMMITTED = "narrative_committed"
NARRATIVE_GATE_PASSED = "narrative_gate_passed"
NARRATIVE_GATE_FAILED = "narrative_gate_failed"
NEAR_DUPLICATE_NARRATIVE = "near_duplicate_narrative"
NOVEL_MECHANISM_DECLARED = "novel_mechanism_declared"
NARROW_DIRECTION_VARIANT_EXPLOSION = "narrow_direction_variant_explosion"
SAME_NARRATIVE_HASH = "same_narrative_hash"
SAME_FAMILY_ADMITTED_BEFORE_USER_NARRATIVE = "same_family_admitted_before_user_narrative"
FACTOR_GATE_PASSED = "factor_gate_passed"
FACTOR_GATE_FAILED = "factor_gate_failed"
PROXY_CLASSIFIER_TRAINED = "proxy_classifier_trained"
# L3 进化
ELITE_ADMITTED = "elite_admitted"
ELITE_EVICTED = "elite_evicted"
EXPLORATION_UPDATED = "exploration_updated"
ADMIT_REJECTED = "admit_rejected"
ML_SYNTHESIS_COMPLETED = "ml_synthesis_completed"
TREE_NODE_ADDED = "tree_node_added"
# L5 门控
ECONOMIC_GATE_EVALUATED = "economic_gate_evaluated"
DIVERSITY_REJECTED = "diversity_rejected"
SUCCESS_CRITERIA_FAILED = "success_criteria_failed"
# L6 Skill
SKILL_DRAFT = "skill_draft"
SKILL_COMMITTED = "skill_committed"
SKILL_ACCEPTED = "skill_accepted"
SKILL_REJECTED = "skill_rejected"
SKILL_REGISTERED = "skill_registered"
SKILL_GRADED = "skill_graded"
HYPOTHESIS_POOL_ADDED = "hypothesis_pool_added"
HYPOTHESIS_POOL_TAKEN = "hypothesis_pool_taken"
HYPOTHESIS_POOL_EVICTED = "hypothesis_pool_evicted"
# L7 进化
BASELINE_EVALUATED = "baseline_evaluated"
BASELINE_EVAL_FAILED = "baseline_eval_failed"
PROMPT_LEARNING_QUEUED = "prompt_learning_queued"
PROMPT_LEARNING_VERIFIED = "prompt_learning_verified"
PROMPT_LEARNING_REJECTED = "prompt_learning_rejected"
PROMPT_LEARNING_RETRACTED = "prompt_learning_retracted"
PROMPT_LEARNING_APPLIED = "prompt_learning_applied"
PROMPT_LEARNING_PROMOTED = "prompt_learning_promoted"
PROMPT_LEARNING_IMMEDIATE_SMOKE = "prompt_learning_immediate_smoke"
WITHIN_SKILL_CROSS_SEGMENT_REJECTED = "within_skill_cross_segment_rejected"
# L7 编排失败留痕
L7_APPLY_FAILED = "l7_apply_failed"
L7_EVOLUTION_TICK_FAILED = "l7_evolution_tick_failed"
L7_FINALIZE_FAILED = "l7_finalize_failed"
L7_GRADE_FAILED = "l7_grade_failed"
L7_PROMPT_GATE_BUILD_FAILED = "l7_prompt_gate_build_failed"
L7_REFLECT_FAILED = "l7_reflect_failed"
L7_SKILL_REGISTRY_LOADED = "l7_skill_registry_loaded"
L7_SKILL_REGISTRY_LOAD_FAILED = "l7_skill_registry_load_failed"
L7_TRACKER_REBUILD_FAILED = "l7_tracker_rebuild_failed"
L7_WRITE_CYCLE_COMPLETED = "l7_write_cycle_completed"
L7_WRITE_CYCLE_FAILED = "l7_write_cycle_failed"
# Prompt 治理
PROMPT_UPDATED = "prompt_updated"
PROMPT_RETRACTED = "prompt_retracted"
PROMPT_APPENDED = "prompt_appended"
# Session
SESSION_CREATED = "session_created"
SESSION_CLOSED = "session_closed"
# 候选层（C1.5/C3+/C5.5/C7）
NOVELTY_SHADOW_DECISION = "novelty_shadow_decision"
NOVELTY_SHADOW_SUMMARY = "novelty_shadow_summary"
NOVELTY_THRESHOLDS_COMMITTED = "novelty_thresholds_committed"
CROWDING_SHADOW_DECISION = "crowding_shadow_decision"
CROWDING_SHADOW_SUMMARY = "crowding_shadow_summary"
ECONOMIC_SHADOW_DECISION = "economic_shadow_decision"
ECONOMIC_SHADOW_SUMMARY = "economic_shadow_summary"
ML_SYNTHESIS_SHADOW_DECISION = "ml_synthesis_shadow_decision"
CAPACITY_DECAY_EVENT = "capacity_decay_event"
DECAY_EVENT = "decay_event"
QUOTA_RECLAIMED = "quota_reclaimed"
PAPER_TRADING_COMPLETED = "paper_trading_completed"
SLOW_LOOP_SHADOW_ROUND = "slow_loop_shadow_round"
# 消融层
LAYER_REGISTERED = "layer_registered"
LAYER_STATE_TRANSITION = "layer_state_transition"
EFFICACY_BUDGET_DECLARED = "efficacy_budget_declared"
FALSIFIABLE_BASELINE_BUILT = "falsifiable_baseline_built"
MINIMAL_KERNEL_ROUND = "minimal_kernel_round"
POLICY_ABLATION_RUN = "policy_ablation_run"
CROSS_CUTTING_REPORT = "cross_cutting_report"
# Saga 补偿 / 两阶段 commit / 运行时
SAGA_COMPENSATION_APPLIED = "saga_compensation_applied"
SAGA_COMPENSATION_FAILED = "saga_compensation_failed"
SAGA_DEGRADATION_APPLIED = "saga_degradation_applied"
TWO_PHASE_COMMIT_COMPLETED = "two_phase_commit_completed"
TWO_PHASE_COMMIT_FAILED = "two_phase_commit_failed"
TRIAL_COUNTER_DERIVE_FAILED = "trial_counter_derive_failed"
# 编排 / 运行闭环
ROUND_STARTED = "round_started"
ROUND_ENDED = "round_ended"
RUNTIME_LOOP_COMPLETED = "runtime_loop_completed"
LIFECYCLE_CYCLE_DETECTED = "lifecycle_cycle_detected"
DRIFT_CHECK_FAILED = "drift_check_failed"
SANDBOX_CHECK_FAILED = "sandbox_check_failed"
PROMOTION_DECISION_NO_CHANGE = "promotion_decision_no_change"
PROPOSAL_PIPELINE_STALLED = "proposal_pipeline_stalled"
USER_SHARE_TOO_HIGH = "user_share_too_high"
SUBSET_SELECTED = "subset_selected"
YIELD_PIPELINE_COMPLETED = "yield_pipeline_completed"
YIELD_PIPELINE_REJECTED = "yield_pipeline_rejected"
FAMILY_COLLAPSE = "family_collapse"
ZOMBIE_LAYER_ARCHIVED = "zombie_layer_archived"
PARAMS_COMMIT_SKIPPED = "params_commit_skipped"
SEMANTIC_PROBE_VERDICT = "semantic_probe_verdict"
SEMANTIC_PROBE_ERROR = "semantic_probe_error"

# 数据产物边界：生产侧写入 / 研究侧打开（解耦边界可审计）
ARTIFACT_WRITTEN = "artifact_written"
ARTIFACT_OPENED = "artifact_opened"

FLOW_EVENTS = (
    DIRECTION_SELECTED, NARRATIVE_PROPOSED, PROXY_SCREENED,
    L2_ENCODED, CODEGEN_FAILED, BACKTESTED, STAGE_UPGRADED,
    GATE_DECISION, GATE_NO_TRIALS, ABLATION_DONE,
    SHADOW_STARTED, SHADOW_ENDED, PROMOTED, RETRACTED,
    PROMPT_LEARNING_VERIFICATION_RESULT,
    INVARIANTS_VERIFIED, PARAMS_COMMITTED,
    POLICY_INPUTS_SNAPSHOT, BUDGET_ALLOCATED,
    NARRATIVE_INTAKE_ACCEPTED, NARRATIVE_INTAKE_REJECTED,
    FAMILY_PROPOSAL, FAMILY_PROPOSAL_DECIDED,
    TAXONOMY_VERSION_COMMITTED, DRIFT_ALERT, SHADOW_FINALIZED,
    CONTEXT_COMPACTED, MEMORY_RECORDED, PROJECTION_CHECKSUM_MISMATCH,
    LEARNING_INJECTED, FACTOR_STATE_TRANSITION, FACTOR_WEIGHT_UPDATED,
    FACTOR_TRANSITION_REJECTED,
    CONTRACT_WRITE_REJECTED, CONTRACT_HASH_MISMATCH,
    SKILL_GRAPH_CYCLE_REJECTED, SKILL_TOOL_UNREGISTERED,
    LEARNINGS_ARCHIVED, LEARNINGS_REVIVED,
    LEARNING_CONFLICT_DETECTED, LEARNING_CONFLICT_CLEARED,
    EVOLUTION_ANCHOR_REJECTED, BASELINE_REGRESSION_RETRACTED,
    SESSION_RESUMED, SESSION_ID_MISMATCH, SESSION_MEMORY_INJECTED,
    CHECKPOINT_CREATED, CHECKPOINT_RESTORED, CHECKPOINT_REJECTED,
    SAGA_STEP_STARTED, SAGA_STEP_COMPLETED, SAGA_STEP_SKIPPED,
    SAGA_STEP_FAILED, SAGA_STEP_COMPENSATED,
    SAGA_EDGE_TRAVERSED, SAGA_EDGE_SKIPPED,
    SAGA_COMPENSATION_N_PRESERVED, SAGA_COMPENSATION_N_VIOLATION,
    REFEREE_VOTE_CAST, REFEREE_SHORT_CIRCUIT, FACTOR_REFEREE_REJECTED,
    AGENT_HOP_STARTED, AGENT_HOP_COMPLETED,
    MODEL_CONFIG_CHANGED, CHECKPOINT_DRIFT_SUSPECTED, PROVIDER_SWITCHED,
    PROVIDER_FALLBACK_REJECTED, PROVIDER_ROUTING_VIOLATION,
    DEGRADED_PRODUCT_QUARANTINED,
    TOOL_INVOKED, TOOL_COMPLETED, TOOL_REPLAY_SKIPPED, TOOL_REPLAY_REJECTED,
    TOOL_PIT_VIOLATION, TOOL_TRIAL_ACCOUNTING, TOOL_INFRA_FAILURE,
    MCP_CALL_AUDITED, MCP_HIDDEN_STATE_REJECTED,
)

# 全量事件名集合（流程阶段事件 + 内部审计事件），单一真相源。
# ALL_EVENTS 收集模块内所有大写字符串常量（即事件名本身），去重后排序。
# 新增事件常量后自动纳入；用于"事件名是否已登记"的守护测试。
ALL_EVENTS = tuple(sorted({
    globals()[name]
    for name in dir()
    if name.isupper()
    and name not in ("FLOW_EVENTS", "ALL_EVENTS")
    and isinstance(globals()[name], str)
}))

__all__ = [name for name in dir() if name.isupper()]
