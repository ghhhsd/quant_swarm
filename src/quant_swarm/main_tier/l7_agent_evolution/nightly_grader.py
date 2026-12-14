"""L7.2 NightlyGrader：每日评分，realized_sharpe 先 regime-adjusted。

v5.3 P0-3：skill_graded 事件写入 skill_score 字段（供 within-skill 复核消费）。
v6.25 续（任务 2）：评分同时落派生投影表 scores / decisions（锚点与决策接入
真实评分链）。`anchor` 可选——传入 `ExperimentAnchor` 时经 `record_anchored_score`
落 `scores` 表（experiment_id 只能从锚点派生，无锚点分数写不进），并写一条
`decisions` 判定行；不传则保持纯事件流（向后兼容 JSONL/FakeLog）。
"""
from __future__ import annotations

from typing import Optional

from quant_swarm.core.research.research_policy import ResearchPolicy

from .frozen_params import GRADING_PARAMS
from .schema import NightlyGrade

from quant_swarm.core.events import SKILL_GRADED

def compute_debate_quality(divergence: float) -> float:
    """辩论质量：分歧度 0.15-0.5 之间为最佳（参数冻结）。"""
    p = GRADING_PARAMS
    if (p.debate_quality_divergence_optimal_low
            <= divergence
            <= p.debate_quality_divergence_optimal_high):
        return p.debate_quality_score_optimal
    elif divergence < p.debate_quality_divergence_optimal_low:
        return p.debate_quality_score_too_low
    else:
        return p.debate_quality_score_too_high


def compute_skill_score(grade: NightlyGrade) -> float:
    """合成 Skill 级评分（合成权重是消融维度）。"""
    p = GRADING_PARAMS
    return (p.skill_score_weight_debate * grade.debate_quality
            + p.skill_score_weight_codegen * grade.codegen_quality
            + p.skill_score_weight_sharpe * grade.realized_sharpe_adjusted)


def adjust_sharpe(realized_sharpe: float, regime: str) -> float:
    """regime-adjusted Sharpe = 原始 Sharpe - 同 regime 基准 Sharpe。

    复用 v5.1 ResearchPolicy.get_regime_benchmark。
    """
    benchmark = ResearchPolicy.get_regime_benchmark(regime)
    return realized_sharpe - benchmark


class NightlyGrader:
    """夜间评分器。"""

    def __init__(self, event_log, research_policy: ResearchPolicy):
        self._event_log = event_log
        self._policy = research_policy

    def grade(
            self,
            date: str,
            fid: str,
            target_skill: str,
            debate_divergence: float,
            codegen_admitted: bool,
            realized_sharpe_raw: float,
            regime: str,
            root_cause: Optional[str] = None,
            eval_anchor: str = "",
            anchor=None,
            referee_verdicts=None,
    ) -> NightlyGrade:
        """执行单次评分并写入事件流。

        v5.3 P0-3：写入 skill_score 字段（供 within-skill 复核消费）。
        target_skill：该评分归属的 Skill（用于 within-skill 分组）。
        eval_anchor（v6.19）：本次评分所用 provider 模型段锚点。非空时写入
        skill_graded 事件，供 within-skill 复核做跨 provider 段断点检验——
        新旧模型的评分不得混在同一段内比较。缺省空串（向后兼容）。
        anchor（v6.25 续）：实验锚点 `ExperimentAnchor`。非空时，评分除写
        skill_graded 事件外，还落派生投影表——`record_anchored_score` 写
        scores（experiment_id 只能从锚点派生）+ `record_decision` 写一条
        grading 判定行。仅当 event_log 是 SqliteEventLog（有这些方法）时
        生效，FakeLog/JSONL 下静默跳过（保持向后兼容）。
        referee_verdicts（Q59 接线）：裁判子进程的判定 dict 列表，只写
        decisions（referee/verdict/score_id），**不参与分数合成**——裁判
        不产分数是结构红线（白纸 v2 §2.4）。
        """
        debate_quality = compute_debate_quality(debate_divergence)
        codegen_quality = 1.0 if codegen_admitted else 0.0
        adjusted = adjust_sharpe(realized_sharpe_raw, regime)

        grade = NightlyGrade(
            date=date, fid=fid,
            debate_quality=debate_quality,
            codegen_quality=codegen_quality,
            realized_sharpe_raw=realized_sharpe_raw,
            realized_sharpe_adjusted=adjusted,
            regime=regime, root_cause=root_cause,
            event_log_ref="",
        )
        # 【v5.3 P0-3】写入 skill_score
        payload = grade.to_dict()
        payload["target_skill"] = target_skill
        skill_score = compute_skill_score(grade)
        payload["skill_score"] = skill_score
        # 【v6.19】评分分段落点：provider 模型段锚点进事件，供跨段断点检验
        payload["eval_anchor"] = eval_anchor
        event = self._event_log.append(SKILL_GRADED, payload)

        # 【v6.25 续·任务 2】锚点与决策接入真实评分链：落 scores / decisions。
        if anchor is not None:
            self._project_score(event, anchor, target_skill, skill_score,
                                referee_verdicts)

        return NightlyGrade(
            date=grade.date, fid=grade.fid,
            debate_quality=grade.debate_quality,
            codegen_quality=grade.codegen_quality,
            realized_sharpe_raw=grade.realized_sharpe_raw,
            realized_sharpe_adjusted=grade.realized_sharpe_adjusted,
            regime=grade.regime, root_cause=grade.root_cause,
            event_log_ref=getattr(event, "content_hash", ""),
        )

    def _project_score(self, event, anchor, target_skill: str,
                       skill_score: float, referee_verdicts=None) -> None:
        """把评分投影到 scores / decisions（派生表，非事实源）。

        防御式：event_log 必须是 SqliteEventLog（有 record_anchored_score /
        record_decision / last_insert_id），否则静默跳过——FakeLog / JSONL
        EventLog 只承载事件流，无派生投影表。锚点缺位时用裸 record_score
        兜底（experiment_id 仍由锚点派生，只是不强制 AnchoredScore 构造）。
        """
        record_anchored = getattr(self._event_log, "record_anchored_score", None)
        record_decision = getattr(self._event_log, "record_decision", None)
        if record_anchored is None and record_decision is None:
            return
        last_id = getattr(self._event_log, "last_insert_id", None)
        event_ref = last_id() if last_id is not None else 0
        producer = "nightly_grader"

        score_id = None
        if record_anchored is not None:
            record_anchored(
                event_ref=event_ref, anchor=anchor,
                producer=producer, value=skill_score,
            )
            # 回读刚落的 score_id 供 decision 建立 FK（可选，失败不阻断）。
            try:
                score_id = self._event_log._conn.execute(
                    "SELECT score_id FROM scores ORDER BY score_id DESC LIMIT 1"
                ).fetchone()[0]
            except Exception:  # noqa: BLE001 - 投影 FK 是尽力而为，非事实源
                score_id = None
        if record_decision is not None:
            record_decision(
                event_ref=event_ref, agent=producer, action="grade",
                input_snapshot={
                    "target_skill": target_skill,
                    "experiment_id": anchor.experiment_id,
                },
                score_id=score_id, verdict="graded",
            )
            # Q59 接线：裁判判定写 decisions，带 score_id 外键与 referee 角色。
            # 这里只读裁判 verdict 的布尔/文本，不读任何分数字段（类型上也没有）。
            for verdict in referee_verdicts or []:
                record_decision(
                    event_ref=event_ref, agent=producer, action="referee",
                    input_snapshot={
                        "target_skill": target_skill,
                        "experiment_id": anchor.experiment_id,
                        "evidence_hash": verdict.get("evidence_hash", ""),
                        "reason": verdict.get("reason", ""),
                    },
                    score_id=score_id,
                    referee=verdict.get("role", ""),
                    verdict=("admitted" if verdict.get("admitted")
                             else "rejected"),
                )

# TODO(v5.4): skill_graded 的 target_skill 目前由调用方传入；
#   若 NightlyGrade 需长期携带 target_skill，应加进 dataclass 而非仅事件 payload。
#   为什么：NightlyGrade 是评分值对象，target_skill 是归属标签，两者语义不同。
#   预期阶段：v5.4
#   关联组件：schema.NightlyGrade