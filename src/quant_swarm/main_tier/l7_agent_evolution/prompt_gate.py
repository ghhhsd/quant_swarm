"""L7.4 PromptGate：Schema + 串行化 + smoke + shadow-apply + within-skill 复核。

v5.3 修正：
- P0-1：本层实现 within_skill_intercept_shift（不再依赖不存在的 ablation 函数）。
- P2-2：mde 从 MdeProvider（EfficacyBudgetRegistry）读。
- EventLog.query 不支持 filter，改客户端过滤。
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple

from quant_swarm.core import events as flow_events
from quant_swarm.core.skill.registry import SkillRegistry
from quant_swarm.core.skill.contract_guard import ContractGuard, ContractWriteRejected
from quant_swarm.core.skill.learnings_governance import (
    ScopedLearning, detect_conflict, normalize_scope,
)
from quant_swarm.core.skill.spec import (
    SkillSpec, SpecError, assert_evolution_allowed, load_spec,
)
from quant_swarm.core.skill.baseline import compare_to_baseline

from .frozen_params import VERIFICATION_PARAMS
from .schema import (
    PromptLearning, GateDecision, VerificationDecision, LearningAction,
    SerializationStatus, SecondLayerStatus,
)
from .serialization import SerializationManager
from .skill_state_tracker import (
    SkillStateTracker, _pending_applied, _query_with_filter,
)
from .within_skill_test import within_skill_intercept_shift
from .mde_provider import MdeProvider
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PromptGate:
    """确定性门控。"""

    def __init__(self, event_log, skill_registry: SkillRegistry,
                 tracker: SkillStateTracker, serialization: SerializationManager,
                 mde_provider: MdeProvider, *,
                 spec_by_skill: Optional[Dict[str, "SkillSpec"]] = None,
                 baseline_evaluator=None,
                 trial_counter=None,
                 enforce_evolution_anchor: bool = False):
        self._event_log = event_log
        self._skill_registry = skill_registry
        self._tracker = tracker
        self._serialization = serialization
        self._mde_provider = mde_provider
        self._contract_guard = ContractGuard(event_log)
        # v5.7 E2/E3 可选治理依赖（默认关闭，兼容既有测试/调用方）
        self._spec_by_skill = dict(spec_by_skill or {})
        self._baseline_evaluator = baseline_evaluator  # (skill_id)->Dict[str,float]
        self._trial_counter = trial_counter            # SearchBatchCounter
        self._enforce_evolution_anchor = enforce_evolution_anchor

    # ---- 第一层：Schema（含数字回查）-------------------------------------
    def _check_schema(self, learning: PromptLearning,
                      performance_facts: Dict[str, float]) -> Tuple[bool, Optional[str]]:
        # v5.7 E1 断言 1：契约红线先于一切。任何提案试图写 SKILL.md /
        # spec.yaml / golden_cases.yaml → ContractGuard 写拒绝事件并抛错，
        # 这里转成 schema 拒绝原因，保持 GateDecision 的既有契约。
        try:
            self._contract_guard.assert_contract_writable(
                learning.target_artifact, actor="reflector",
                reason=f"proposal {learning.proposal_id} 试图改契约层",
            )
        except ContractWriteRejected as exc:
            return False, f"契约红线: {exc}"

        skill = self._skill_registry.get(learning.target_skill)
        if skill is None:
            return False, f"Skill {learning.target_skill} 不存在"
        if getattr(skill.metadata, "layer", None) != "evolvable":
            return False, f"Skill {learning.target_skill} 不是 evolvable 层"
        # v5.6 批次 C：角色真相源的代码级裁判守卫。
        # 即使某 Skill 被错标为 evolvable，invariant 裁判仍永久拒绝进化。
        try:
            from quant_swarm.core.role_taxonomy import is_referee
            if is_referee(learning.target_skill):
                return False, (
                    f"裁判角色 {learning.target_skill} 永久不可被 Learnings 修改"
                )
        except ImportError:  # pragma: no cover - taxonomy 为内置模块
            pass

        # v5.7 E2：scope 合法性（fail-closed）。非法作用域不得注入。
        if normalize_scope(learning.scope) is None:
            return False, f"非法 scope: {learning.scope}"
        if learning.scope != "skill_global" and not str(learning.scope_value).strip():
            return False, f"{learning.scope} 缺少 scope_value"

        # v5.7 E3：评估锚点准入门槛。可评估性是 Skill 开启进化的必要条件，
        # 无 eval_anchor 的 Skill 不允许通过 Learnings 进化（宁可不进化，不盲进化）。
        if self._enforce_evolution_anchor:
            spec = self._spec_by_skill.get(learning.target_skill)
            if spec is None:
                # 尝试从 skill_dir 同级 spec.yaml 兜底加载
                skill_obj = self._skill_registry.get(learning.target_skill)
                spec_path = getattr(skill_obj, "skill_dir", None)
                if spec_path:
                    from pathlib import Path
                    spec_file = Path(spec_path)
                    if spec_file.name != "spec.yaml":
                        spec_file = spec_file.parent / "spec.yaml"
                    try:
                        spec = load_spec(str(spec_file.parent))
                    except (SpecError, FileNotFoundError, OSError):
                        spec = None
            if spec is not None:
                try:
                    assert_evolution_allowed(spec)
                except SpecError as exc:
                    self._event_log.append(flow_events.EVOLUTION_ANCHOR_REJECTED, {
                        "proposal_id": learning.proposal_id,
                        "target_skill": learning.target_skill,
                        "reason": str(exc), "rejected_at": _now_iso(),
                    })
                    return False, f"进化准入失败: {exc}"

        if not (20 <= len(learning.content) <= 300):
            return False, f"content 长度 {len(learning.content)} 不在 [20, 300]"
        if len(learning.justification) < 40:
            return False, f"justification 长度 {len(learning.justification)} < 40"
        if learning.action not in (LearningAction.APPEND, LearningAction.RETRACT):
            return False, f"action 非法: {learning.action}"

        numbers = re.findall(r"-?\d+\.?\d*", learning.justification)
        if not numbers:
            return False, "justification 不含数字"
        for num_str in numbers:
            num = float(num_str)
            matched = False
            for key, val in learning.referenced_facts.items():
                if abs(num - float(val)) < 0.01:
                    if key not in performance_facts:
                        return False, f"referenced_fact {key} 不在 performance_facts 中"
                    if abs(float(performance_facts[key]) - float(val)) > 0.01:
                        return False, (f"justification 数字 {num} 与 "
                                       f"performance_facts[{key}]="
                                       f"{performance_facts[key]} 不一致")
                    matched = True
                    break
            if not matched:
                return False, f"justification 中的数字 {num} 无法在 performance_facts 中核实"
        return True, None

    # ---- immediate smoke -------------------------------------------------
    def _immediate_smoke(self, learning: PromptLearning) -> bool:
        """立即 smoke：调 SkillExecutor.execute（含 required_tools 校验）。

        TODO(v5.4)：这不是真正的 smoke test（不跑 scripts/）。
        详见 core/skill/executor.py 的 TODO。
        """
        try:
            from quant_swarm.core.skill.executor import SkillExecutor
            from quant_swarm.core.tool.registry import ToolRegistry
            # 用一个空的 ToolRegistry（只验证 required_tools 存在性会失败，
            # 因为真实 Tool 未注册；这里只验证 Skill 存在 + 能构造 prompt）
            executor = SkillExecutor(
                self._skill_registry,
                ToolRegistry(event_log=self._event_log),
            )
            result = executor.execute(
                learning.target_skill,
                learnings=learning.content,
                include_shadow=True,  # smoke 阶段允许 shadow
            )
            passed = result.ok
            error = result.error
        except Exception as e:
            passed, error = False, str(e)[:200]
        payload = {"proposal_id": learning.proposal_id,
                   "target_skill": learning.target_skill,
                   "passed": passed, "tested_at": _now_iso()}
        if error:
            payload["error"] = error
        self._event_log.append(flow_events.PROMPT_LEARNING_IMMEDIATE_SMOKE, payload)
        return passed

    # ---- 应用主流程 -------------------------------------------------------
    def apply(self, learning: PromptLearning,
              performance_facts: Dict[str, float]) -> GateDecision:
        # 1) Schema
        schema_ok, schema_reason = self._check_schema(learning, performance_facts)
        if not schema_ok:
            self._event_log.append(flow_events.PROMPT_LEARNING_REJECTED, {
                "proposal_id": learning.proposal_id,
                "target_skill": learning.target_skill,
                "schema_ok": False, "schema_reject_reason": schema_reason,
                "rejected_at": _now_iso(),
            })
            return GateDecision(
                proposal_id=learning.proposal_id, applied=False,
                reason=schema_reason or "schema failed", schema_ok=False,
                schema_reject_reason=schema_reason,
                serialization_status=SerializationStatus.SKIPPED.value,
            )

        # 1b) v5.7 E2：语义冲突检测。互斥经验不得自动转正，进人工清算队列。
        #     用现有 active learnings 比对；命中即写事件并返回 applied=False。
        try:
            existing = self._tracker.get_scoped_learnings(learning.target_skill)
        except AttributeError:  # 兼容旧 tracker（测试替身）
            existing = []
        candidate = ScopedLearning(
            proposal_id=learning.proposal_id, content=learning.content,
            scope=learning.scope, scope_value=learning.scope_value,
            content_hash=learning.content_hash,
        )
        conflict = detect_conflict(candidate, existing)
        if conflict is not None:
            self._event_log.append(flow_events.LEARNING_CONFLICT_DETECTED, {
                **conflict.to_dict(),
                "target_skill": learning.target_skill,
                "queue": "manual_clearance",
                "detected_at": _now_iso(),
            })
            return GateDecision(
                proposal_id=learning.proposal_id, applied=False,
                reason=(f"语义冲突({conflict.subject}: {conflict.new_direction}"
                        f"↔{conflict.existing_direction})，入人工清算队列"),
                schema_ok=True,
                serialization_status=SerializationStatus.SKIPPED.value,
            )

        # 2) 串行化
        status, pos = self._serialization.try_acquire(
            learning.target_skill, learning.proposal_id)
        if status == SerializationStatus.QUEUED:
            return GateDecision(
                proposal_id=learning.proposal_id, applied=False,
                reason=f"排队等待，位置 {pos}", schema_ok=True,
                serialization_status=SerializationStatus.QUEUED.value,
                queue_position=pos,
            )

        # 3) immediate smoke
        if not self._immediate_smoke(learning):
            self._serialization.release(learning.target_skill, learning.proposal_id)
            return GateDecision(
                proposal_id=learning.proposal_id, applied=False,
                reason="immediate smoke 失败", schema_ok=True,
                serialization_status=SerializationStatus.ACQUIRED.value,
            )

        # 4) shadow-apply
        base = self._skill_registry.get(learning.target_skill)
        shadow_skill = base.inject_learnings(learning.content, mode="shadow")
        shadow_id = shadow_skill.shadow_id

        self._event_log.append(flow_events.PROMPT_LEARNING_APPLIED, {
            "proposal_id": learning.proposal_id,
            "target_skill": learning.target_skill,
            "content": learning.content,
            "content_hash": learning.content_hash,
            "scope": learning.scope, "scope_value": learning.scope_value,
            "shadow_id": shadow_id, "mode": "shadow",
            "verified": False, "applied_at": _now_iso(),
            "applied_ts": time.time(),
        })
        return GateDecision(
            proposal_id=learning.proposal_id, applied=True,
            reason="shadow-applied, awaiting verification", schema_ok=True,
            second_layer=SecondLayerStatus.PENDING_VERIFICATION.value,
            serialization_status=SerializationStatus.ACQUIRED.value,
            shadow_applied=True, shadow_id=shadow_id,
        )

    # ---- 30 期后复核 -----------------------------------------------------
    def finalize(self, proposal_id: str) -> VerificationDecision:
        applied_events = _query_with_filter(
            self._event_log, "prompt_learning_applied",
            {"proposal_id": proposal_id})
        if not applied_events:
            raise ValueError(f"proposal {proposal_id} 未 applied")
        p = applied_events[0].payload
        skill = p["target_skill"]
        applied_at = p["applied_at"]
        try:
            applied_ts = float(p["applied_ts"])
        except (KeyError, TypeError, ValueError):
            applied_ts = datetime.fromisoformat(applied_at).timestamp()

        # 取该 skill 的最近评分（用 timestamp 过滤）
        all_grades = self._event_log.query("skill_graded")
        skill_grades = [g for g in all_grades
                        if g.payload.get("target_skill") == skill]
        # before：applied_at 之前的最近 N 条
        before = [g for g in skill_grades
                  if g.timestamp < applied_ts][-VERIFICATION_PARAMS.before_window:]
        # after：applied_at 之后的最近 N 条
        after = [g for g in skill_grades
                 if g.timestamp > applied_ts][:VERIFICATION_PARAMS.after_window]

        review_round = self._tracker.count_reviews(proposal_id) + 1
        # v5.7 E3：counted_in_n 由 trial_counter 派生，禁止生产者自报。
        counted = self._derive_counted_in_n(proposal_id, skill)
        if (len(before) < VERIFICATION_PARAMS.min_sample
                or len(after) < VERIFICATION_PARAMS.min_sample):
            decision = VerificationDecision(
                proposal_id=proposal_id, target_skill=skill,
                review_round=review_round, significant=False,
                shift=0.0, p_value=1.0, effect_size=0.0,
                sample_before=len(before), sample_after=len(after),
                reviewed_at=_now_iso(), counted_in_n=counted,
            )
            self._event_log.append(flow_events.PROMPT_LEARNING_VERIFICATION_RESULT,
                                   decision.to_dict())
            self._emit_shadow_finalized(
                proposal_id, p.get("shadow_id"), decision)
            self._mark_verified(proposal_id, skill)
            self._serialization.release(skill, proposal_id)
            return decision

        mde = self._mde_provider.get_mde(skill)

        # v6.19：跨 provider 段断点检验。before/after 各自必须落在同一个
        # eval_anchor 段内——若期间 provider 模型变了（eval_anchor 变化），
        # 新旧模型的评分混比较会污染结论，应硬拒绝而非静默截距检验。
        cross_segment = self._assert_same_provider_segment(
            before, after, skill, proposal_id)
        if cross_segment is not None:
            decision = VerificationDecision(
                proposal_id=proposal_id, target_skill=skill,
                review_round=review_round, significant=False,
                shift=0.0, p_value=1.0, effect_size=0.0,
                sample_before=len(before), sample_after=len(after),
                reviewed_at=_now_iso(), counted_in_n=counted,
            )
            self._event_log.append(flow_events.PROMPT_LEARNING_VERIFICATION_RESULT,
                                   decision.to_dict())
            self._event_log.append(flow_events.WITHIN_SKILL_CROSS_SEGMENT_REJECTED, {
                    "proposal_id": proposal_id, "target_skill": skill,
                    "reason": cross_segment, "reviewed_at": _now_iso(),
                })
            self._emit_shadow_finalized(
                proposal_id, p.get("shadow_id"), decision)
            self._mark_verified(proposal_id, skill)
            self._serialization.release(skill, proposal_id)
            return decision

        # v6.24：检查点级漂移事后检测。跨 provider 段断点检验已通过（上面
        # cross_segment is None），说明 before/after 落在同一个 eval_anchor 段
        # 内——若此时 skill_score 仍发生统计显著漂移且无 model_config_changed
        # 解释，则疑似厂商检查点级漂移（V4.1→V4.1-1017）。仅告警留痕，
        # 不切段、不阻断后续 within-skill 截距检验。
        self._detect_checkpoint_drift(before, after, skill)

        result = within_skill_intercept_shift(
            before_scores=[g.payload.get("skill_score", 0.0) for g in before],
            after_scores=[g.payload.get("skill_score", 0.0) for g in after],
            mde=mde,
        )
        decision = VerificationDecision(
            proposal_id=proposal_id, target_skill=skill,
            review_round=review_round,
            significant=bool(result.significant),
            shift=float(result.shift), p_value=float(result.p_value),
            effect_size=float(result.effect_size),
            sample_before=result.n_before, sample_after=result.n_after,
            reviewed_at=_now_iso(), counted_in_n=counted,
        )
        self._event_log.append(flow_events.PROMPT_LEARNING_VERIFICATION_RESULT,
                               decision.to_dict())
        self._emit_shadow_finalized(
            proposal_id, p.get("shadow_id"), decision)

        if decision.significant and decision.shift > 0:
            # v5.7 E3：转正前黄金用例基线回归闸门。指标下降 → 自动撤回。
            if self._baseline_regression_check(skill, proposal_id, p):
                self._retract_baseline(proposal_id, skill, p["content_hash"])
            else:
                self._promote(proposal_id, p.get("shadow_id"), decision)
        else:
            consecutive = self._count_consecutive_nonsignificant(proposal_id)
            if consecutive >= VERIFICATION_PARAMS.retract_after_consecutive_nonsignificant:
                self._retract(proposal_id, skill, p["content_hash"], decision)
        self._mark_verified(proposal_id, skill)
        self._serialization.release(skill, proposal_id)
        return decision

    # ---- v5.7 E3：基线回归 + N 派生 --------------------------------------
    def _assert_same_provider_segment(
        self, before, after, skill: str, proposal_id: str,
    ) -> Optional[str]:
        """跨 provider 段断点检验（v6.19）。

        从 before/after 的 skill_graded 事件里取 eval_anchor，构造
        ScorePoint 序列；若某一段内出现多个不同的非空 eval_anchor（期间
        provider 模型变了），返回失败原因字符串；否则返回 None 放行。

        纪律：eval_anchor 为空的历史事件（v6.19 之前落盘）不参与分段，
        避免旧数据把新逻辑卡死；只有「明确标注了不同 anchor」的评分才触发
        硬拒绝——新旧模型的评分不得混在同一段内做截距检验。
        """
        from quant_swarm.core.llm.model_lineage import ScorePoint, assert_series_same_segment

        def _points(grades):
            pts = []
            for i, g in enumerate(grades):
                anchor = (g.payload.get("eval_anchor") or "").strip()
                if anchor:  # 空锚点（历史事件）跳过，不参与分段
                    pts.append(ScorePoint(
                        seq=i, config_key=anchor, skill_id=skill,
                        score=g.payload.get("skill_score", 0.0),
                    ))
            return pts

        for label, grades in (("before", before), ("after", after)):
            pts = _points(grades)
            try:
                assert_series_same_segment(pts)
            except Exception as e:
                return (f"{label} 段跨 provider 模型段（含多个 eval_anchor），"
                        f"拒绝 within-skill 截距检验: {e}")
        return None

    def _detect_checkpoint_drift(self, before, after, skill: str) -> None:
        """检查点级漂移事后检测（v6.24，仅告警不切段）。

        调用前提：_assert_same_provider_segment 已返回 None（即 before/after
        落在同一 eval_anchor 段内）。此时若合并后的 skill_score 序列按时间
        排序后仍出现统计显著漂移，且没有 model_config_changed 事件解释，则
        疑似厂商检查点级漂移——写 checkpoint_drift_suspected 事件留痕。

        为什么是「事后」且「仅告警」：
        - 检查点级漂移（V4.1→V4.1-1017）无任何可观测版本信号，无法据此
          确定性地切段；切错了反而把 learnings 生效误判成换检查点。
        - 因此这里不改 segment、不派生新 eval_anchor、不影响后续截距检验
          的判定，只把「同段内有解释不了的漂移」落成可追查的告警。
        """
        from quant_swarm.core.llm.model_lineage import detect_checkpoint_drift

        # 合并前后段，按时间排序，取 eval_anchor 与 skill_score。
        merged = sorted(
            list(before) + list(after), key=lambda g: g.timestamp)
        scores: list = [g.payload.get("skill_score", 0.0) for g in merged]
        anchors = [g.payload.get("eval_anchor", "") for g in merged
                   if (g.payload.get("eval_anchor") or "").strip()]

        # 无任何非空 eval_anchor（全是 v6.19 之前的历史事件）或样本不足时，
        # 检测函数自身会因样本不足返回 suspected=False，无需在此提前拦截。
        provider = ""
        requested_model = ""
        eval_anchor = anchors[0] if anchors else ""
        # 从 anchor 字符串解析 provider / requested_model（形如
        # "provider@requested_model@served@segN"），仅用于事件留痕定位。
        if eval_anchor:
            parts = eval_anchor.split("@")
            if len(parts) >= 2:
                provider = parts[0]
                requested_model = parts[1]

        detect_checkpoint_drift(
            scores,
            provider=provider,
            requested_model=requested_model,
            eval_anchor=eval_anchor,
            event_log=self._event_log,
            trace_id="",
        )

    def _derive_counted_in_n(self, proposal_id: str, skill: str) -> bool:
        """由 SearchBatchCounter 派生 counted_in_n（禁止生产者自报）。

        - 未注入 trial_counter → 兼容旧行为返回 True（既有测试/调用方）；
        - 注入后：每次复核 record 一次，以 counter 派生的 counted_in_n 为准。
          即使提案自带 counted_in_n 字段也无法覆盖（生产者自报无效）。
        """
        if self._trial_counter is None:
            return True
        try:
            from quant_swarm.core.stats import ScreeningLevel
            rec = self._trial_counter.record(
                batch_id=f"l7:{skill}", hid=proposal_id,
                screening_level=ScreeningLevel.L2_ENCODED,
                provenance={"learning_review": True, "target_skill": skill},
            )
            return bool(rec.counted_in_n)
        except Exception as exc:  # pragma: no cover - 防御性
            self._event_log.append(flow_events.TRIAL_COUNTER_DERIVE_FAILED, {
                "proposal_id": proposal_id, "target_skill": skill,
                "error": str(exc)[:200],
            })
            return True

    def _baseline_regression_check(
        self, skill: str, proposal_id: str, applied_payload: Dict,
    ) -> bool:
        """转正前检查黄金用例指标是否回归。返回 True 表示发生回归应撤回。

        无 spec / 无 evaluator / 未开准入 → 保守放行（兼容历史调用方），
        因为无法评估时不应阻断已有链路；一旦配置了 evaluator 就严格执行。
        """
        spec = self._spec_by_skill.get(skill)
        if spec is None or self._baseline_evaluator is None:
            return False
        try:
            observed = self._baseline_evaluator(skill)
        except Exception as exc:  # evaluator 故障不误伤：视为未观测到回归
            self._event_log.append(flow_events.BASELINE_EVAL_FAILED, {
                "target_skill": skill, "proposal_id": proposal_id,
                "error": str(exc)[:200],
            })
            return False
        result = compare_to_baseline(spec, observed)
        self._event_log.append(flow_events.BASELINE_EVALUATED, {
            "target_skill": skill, "proposal_id": proposal_id,
            **result.to_dict(),
        })
        return not result.passed

    def _retract_baseline(
        self, proposal_id: str, skill: str, content_hash: str,
    ) -> None:
        """基线回归自动撤回（与 within_skill_shift_not_significant 分开留痕）。"""
        self._event_log.append(flow_events.BASELINE_REGRESSION_RETRACTED, {
            "proposal_id": proposal_id, "target_skill": skill,
            "content_hash": content_hash,
            "reason": "baseline_regression", "retracted_at": _now_iso(),
        })
        # 同步写标准撤回事件，供 SkillStateTracker 投影移除
        self._event_log.append(flow_events.PROMPT_LEARNING_RETRACTED, {
            "proposal_id": proposal_id, "target_skill": skill,
            "content_hash": content_hash,
            "reason": "baseline_regression", "retracted_at": _now_iso(),
        })

    def clear_conflict(self, proposal_id: str, *, target_skill: str,
                       decision: str, cleared_by: str) -> bool:
        """人工清算：放行一条被冲突拦截的提案（invariant 人工终审）。"""
        detected = _query_with_filter(
            self._event_log, flow_events.LEARNING_CONFLICT_DETECTED,
            {"new_proposal_id": proposal_id})
        if not detected:
            return False
        self._event_log.append(flow_events.LEARNING_CONFLICT_CLEARED, {
            "new_proposal_id": proposal_id, "target_skill": target_skill,
            "decision": decision, "cleared_by": cleared_by,
            "cleared_at": _now_iso(),
        })
        return True

    def finalize_due(self) -> list:
        """复核所有待验证的 shadow Learnings（v5.4 事件驱动入口）。

        返回 VerificationDecision 列表。调用方可在每轮 L7 tick 或收到
        due 事件时触发，避免只看轮末扫描导致不规则间隔漏触发。
        """
        decisions = []
        for event in _pending_applied(self._event_log):
            proposal_id = event.payload.get("proposal_id")
            if not proposal_id:
                continue
            try:
                decisions.append(self.finalize(proposal_id))
            except ValueError:
                # 事件流里存在旧 applied 但无对应 proposal，跳过不阻断。
                continue
        return decisions

    def _emit_shadow_finalized(self, proposal_id: str, shadow_id: str,
                               decision: VerificationDecision) -> None:
        """统一写 shadow-finalize 事件，供 L7 与审计同时消费。"""
        self._event_log.append(flow_events.SHADOW_FINALIZED, {
            "proposal_id": proposal_id,
            "shadow_id": shadow_id or "",
            "target_skill": decision.target_skill,
            "significant": bool(decision.significant),
            "shift": float(decision.shift),
            "p_value": float(decision.p_value),
            "review_round": int(decision.review_round),
            "finalized_at": _now_iso(),
        })

    def _mark_verified(self, proposal_id: str, skill: str) -> None:
        """append-only 状态覆盖：写 verified=true 事件，解除永久 busy。"""
        self._event_log.append(flow_events.PROMPT_LEARNING_VERIFIED, {
            "proposal_id": proposal_id,
            "target_skill": skill,
            "verified": True,
            "verified_at": _now_iso(),
        })

    def _promote(self, proposal_id: str, shadow_id: str,
                 decision: VerificationDecision) -> None:
        self._event_log.append(flow_events.PROMPT_LEARNING_PROMOTED, {
            "proposal_id": proposal_id, "shadow_id": shadow_id,
            "stat": decision.to_dict(), "promoted_at": _now_iso(),
        })

    def _retract(self, proposal_id: str, skill: str, content_hash: str,
                 decision: VerificationDecision) -> None:
        self._event_log.append(flow_events.PROMPT_LEARNING_RETRACTED, {
            "proposal_id": proposal_id, "target_skill": skill,
            "content_hash": content_hash,
            "reason": "within_skill_shift_not_significant",
            "stat": decision.to_dict(), "retracted_at": _now_iso(),
        })

    def _count_consecutive_nonsignificant(self, proposal_id: str) -> int:
        events = _query_with_filter(
            self._event_log, "prompt_learning_verification_result",
            {"proposal_id": proposal_id})
        count = 0
        for e in reversed(events):
            if e.payload["significant"]:
                break
            count += 1
        return count

# v5.4 完成：finalize_due() 提供事件驱动复核入口，Orchestrator 的 L7 tick 会调用。
#   为什么：轮末扫描在轮次间隔不规则时可能漏触发。
#   预期阶段：v5.4
#   关联组件：orchestration/run_single_round.py
# v5.4 完成：before/after 已改为直接比较 event.timestamp(float)。
#   需改为直接比较 float。当前代码用 str(g.timestamp) < applied_at 有误。
#   预期阶段：v5.4
#   关联组件：prompt_gate.finalize