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
)

__all__ = [name for name in dir() if name.isupper()]
