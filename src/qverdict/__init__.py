"""qverdict：裁判与血统包（G3 目标拓扑，Q90）。

职责：独立裁判（进程隔离）、裁判团投票、裁判血统、漂移监测、跨层 lineage
——证据进、判定出，不产分数、不可被进化（设计稿 §3.2/§4.1）。

依赖：qledger（事件/事件流真相源）+ core.config（FrozenThresholds 冻结阈值，
裁判不可进化的真相源，属 qs_other 横切基础设施）。不依赖上层 q* 包。

strangler 过渡态：judge_lineage 顶层依赖 core.config，而 core/__init__ 急切
re-export 裁判符号——若本包顶层急切 import judge_lineage 会成 import 时循环
（实测 `import qverdict` 报 JudgeLineage ImportError，有据）。故用 PEP 562
惰性聚合，把每个子模块加载推迟到首次属性访问；配合 core 侧惰性 shim 破环。
"""
import importlib as _ql_imp

_LAZY = {
    "REFEREE_ROLES": "qverdict.referee_isolate",
    "RefereeEvidence": "qverdict.referee_isolate",
    "RefereeVerdict": "qverdict.referee_isolate",
    "IsolatedReferee": "qverdict.referee_isolate",
    "REFEREE_VOTE_CAST": "qverdict.referee_panel",
    "REFEREE_SHORT_CIRCUIT": "qverdict.referee_panel",
    "FACTOR_REFEREE_REJECTED": "qverdict.referee_panel",
    "RefereeVote": "qverdict.referee_panel",
    "conservative_vote": "qverdict.referee_panel",
    "InvariantRefereePanel": "qverdict.referee_panel",
    "JudgeLineage": "qverdict.judge_lineage",
    "JudgeScorePoint": "qverdict.judge_lineage",
    "judge_config_key": "qverdict.judge_lineage",
    "judge_segment_scores": "qverdict.judge_lineage",
    "assert_same_judge_segment": "qverdict.judge_lineage",
    "assert_judge_series_same_segment": "qverdict.judge_lineage",
    "audit_judge_change": "qverdict.judge_lineage",
    "CrossJudgeSegmentError": "qverdict.judge_lineage",
    "UnapprovedJudgeChangeError": "qverdict.judge_lineage",
    "DEFAULT_DRIFT_THRESHOLDS": "qverdict.drift",
    "DriftMetrics": "qverdict.drift",
    "DriftSentinel": "qverdict.drift",
    "LineageGraph": "qverdict.lineage",
    "LineageNode": "qverdict.lineage",
    "NodeType": "qverdict.lineage",
    # G3 收尾：不变量机制（哈希原语仍在 qledger.hash，不重复承载）。
    "diff": "qverdict.invariant.diff",
    "DiffResult": "qverdict.invariant.diff",
    "InvariantViolation": "qverdict.invariant.violation",
    "InvariantVersion": "qverdict.invariant.version",
    "create_version": "qverdict.invariant.version",
    "InvariantRegistry": "qverdict.invariant.registry",
}

__all__ = list(_LAZY)


def __getattr__(name):
    mod = _LAZY.get(name)
    if mod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_ql_imp.import_module(mod), name)
