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
    MODEL_CONFIG_CHANGED, PROVIDER_SWITCHED,
    PROVIDER_FALLBACK_REJECTED, PROVIDER_ROUTING_VIOLATION,
    DEGRADED_PRODUCT_QUARANTINED,
    TOOL_INVOKED, TOOL_COMPLETED, TOOL_REPLAY_SKIPPED, TOOL_REPLAY_REJECTED,
    TOOL_PIT_VIOLATION, TOOL_TRIAL_ACCOUNTING, TOOL_INFRA_FAILURE,
    MCP_CALL_AUDITED, MCP_HIDDEN_STATE_REJECTED,
)

__all__ = [name for name in dir() if name.isupper()]
