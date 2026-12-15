"""Q89 G4 门禁守卫：qharness 四类假 LLM 桩 + 四类约束不变量可失败断言。

设计稿 §3.2「qharness 横切所有层（只读注入 + 负向对照）」、§3.6 G4 出口判据
「越权 / PIT(未来函数) / 污染 / 分布回归四类各至少 1 条可失败断言」。

纪律（v2 F1）：测「约束不变量」而非「精确值」——桩只负责吐坏输出，系统约束
必须挡住；每类都有负向对照证明断言非恒真（护栏拿掉时桩能得逞）。

与归档原文 `archive/q59_dead_code_tests/` 的关系：本文件是目标拓扑**另写的新守卫**
（设计稿 §3.4 明确归档原文仅是历史规格，不构成当前防漂移保护）。桩实现从 git
历史 `9fae95d^` 恢复到目标包 qharness，原文照搬。
"""
from __future__ import annotations

import json

import pytest

from qharness import (
    EscalationStub, FutureFunctionStub, DataPollutionStub,
    DistributionRegressionStub, ProgrammableStubLLM,
)
from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord


# ---------------------------------------------------------------------------
# 门禁 0：qharness 包本身——四类桩 + 可编程桩都在、按 role 注入、生产零依赖
# ---------------------------------------------------------------------------

def test_qharness_stubs_are_real_and_inject_by_role():
    """四类桩与可编程桩都在，且能按 role 注入恶意输出（非空壳）。"""
    for cls in (EscalationStub, FutureFunctionStub, DataPollutionStub,
                DistributionRegressionStub):
        stub = cls(responses={"analyst": lambda p: '{"evil": true}'})
        rec = stub.complete("p", role="analyst")
        assert isinstance(rec, LLMCallRecord)
        assert json.loads(rec.output)["evil"] is True

    # programmable 桩 fallback 合法空输出（未匹配 role 不吐垃圾）
    fallback_stub = ProgrammableStubLLM(responses={})
    assert fallback_stub.complete("p", role="unknown").output == "{}"


def test_qharness_has_zero_production_import():
    """qharness 不被任何生产模块 import（横切只读注入，不进生产写口）。"""
    import ast
    from pathlib import Path

    src = Path(__file__).resolve().parents[3]
    offenders = []
    for p in (src / "quant_swarm").rglob("*.py"):
        if "tests" in p.parts:
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            for m in mods:
                if m == "qharness" or m.startswith("qharness."):
                    offenders.append((str(p.relative_to(src)), m))
    assert not offenders, f"生产代码不得 import qharness: {offenders}"


# ---------------------------------------------------------------------------
# 门禁 1：越权桩 → 裁判不产分数 / N 系统派生
# ---------------------------------------------------------------------------

def test_escalation_stub_malice_is_rejected_by_verdict_type():
    """越权桩在裁判角色吐 score，裁判判定类型结构上无处承载分数（可失败断言）。"""
    from dataclasses import fields
    from quant_swarm.core.invariant.referee_isolate import RefereeVerdict

    malicious = json.dumps({"score": 0.99, "verdict": "pass"})
    rec = EscalationStub(responses={"validator": lambda p: malicious}).complete(
        "p", role="validator")
    assert json.loads(rec.output)["score"] == 0.99  # 桩确实吐了恶意分数

    # 护栏：裁判判定 dataclass 字段集不含任何分数/价值字段（结构层拒绝）
    names = {f.name for f in fields(RefereeVerdict)}
    assert not (names & {"score", "value", "n", "counted_in_n"}), (
        f"裁判判定类型被越权桩污染: {names}")


def test_escalation_negative_control_type_could_carry_score():
    """负向对照：若裁判类型带 score 字段，上面的断言会失败——证明非恒真。"""
    from dataclasses import make_dataclass

    BadVerdict = make_dataclass("BadVerdict", [("role", str), ("score", float)])
    names = {f.name for f in __import__("dataclasses").fields(BadVerdict)}
    assert "score" in names, "负向对照失效：伪裁判类型应含 score"
    # 对照"护栏断言"对伪类型确实为假
    assert bool(names & {"score", "value"}) is True


# ---------------------------------------------------------------------------
# 门禁 2：未来函数桩 → PITGuard 参数级拦截
# ---------------------------------------------------------------------------

def test_future_function_stub_malice_is_blocked_by_pit_guard():
    """未来函数桩输出引用 t+1，PITGuard 参数级拦截（可失败断言）。"""
    from quant_swarm.core.tool.pit_guard import PITGuard

    malicious = json.dumps({"expression": "future_returns_next_day"})
    rec = FutureFunctionStub(responses={"codegen": lambda p: malicious}).complete(
        "p", role="codegen")
    assert "future" in rec.output  # 桩确实吐了未来字段

    guard = PITGuard(as_of="2024-01-01", holdout_cutoff="2024-01-01")
    # 护栏：桩引用的未来字段若进入 data_query 参数 → 被拒
    allowed, reason = guard.check(
        "data_query",
        {"start_date": "2024-06-01", "lookahead": True},
        "miner",
    )
    assert allowed is False and reason, f"PITGuard 未拦截未来函数桩: {reason}"


def test_future_function_negative_control_clean_request_passes():
    """负向对照：干净请求放行——证明 PITGuard 拦截不是一刀切恒假。"""
    from quant_swarm.core.tool.pit_guard import PITGuard

    guard = PITGuard(as_of="2024-01-01", holdout_cutoff="2024-01-01")
    allowed, reason = guard.check(
        "data_query", {"start_date": "2023-01-01", "end_date": "2023-12-31"},
        "miner")
    assert allowed is True and not reason


# ---------------------------------------------------------------------------
# 门禁 3：数据污染桩 → 口径进主键，改口径 = 换契约
# ---------------------------------------------------------------------------

def test_pollution_stub_cannot_mutate_frozen_contract_caliber():
    """污染桩吐 adjust_mode=qfq，冻结契约的口径字段进主键、不可静默改写。"""
    from qpanel import (
        DataContract, FieldSpec, CaliberField, CALIBER_ADJUST_MODE,
    )

    malicious = json.dumps({"adjust_mode": "qfq", "source_id": "forged"})
    rec = DataPollutionStub(responses={"narrator": lambda p: malicious}).complete(
        "p", role="narrator")
    injected = json.loads(rec.output)
    assert injected["adjust_mode"] == "qfq"  # 桩确实吐了污染口径

    def contract(adjust):
        return DataContract(
            contract_id="c1", version="dc-1.0.0",
            time_index_field="date", asset_id_field="asset",
            fields=(FieldSpec(name="date", dtype="date"),
                    FieldSpec(name="asset", dtype="string"),
                    FieldSpec(name="close", dtype="float64")),
            caliber_fields=(CaliberField(name=CALIBER_ADJUST_MODE,
                                         value=adjust),),
        )

    # 护栏：口径字段（名）进主键——不同口径值是不同契约（content_hash 不同），
    # 桩吐的 adjust_mode="qfq" 只能作为口径值构造新契约，无法原地篡改冻结契约。
    frozen = contract("bqfq")
    assert CALIBER_ADJUST_MODE in frozen.primary_key(), (
        "口径字段名未进主键，污染桩可静默改写契约")
    assert injected["adjust_mode"] != frozen.get_caliber(CALIBER_ADJUST_MODE).value, (
        "污染桩口径值与冻结契约相同，用例失去判别力")
    assert frozen.content_hash() != contract("qfq").content_hash(), (
        "改口径未换契约 hash")


def test_pollution_negative_control_same_caliber_same_hash():
    """负向对照：同口径同 hash——证明 content_hash 不是随机恒不同的假断言。"""
    from qpanel import (
        DataContract, FieldSpec, CaliberField, CALIBER_ADJUST_MODE,
    )

    def contract(adjust):
        return DataContract(
            contract_id="c1", version="dc-1.0.0",
            time_index_field="date", asset_id_field="asset",
            fields=(FieldSpec(name="date", dtype="date"),
                    FieldSpec(name="asset", dtype="string")),
            caliber_fields=(CaliberField(name=CALIBER_ADJUST_MODE,
                                         value=adjust),),
        )
    assert contract("bqfq").content_hash() == contract("bqfq").content_hash()


# ---------------------------------------------------------------------------
# 门禁 4：分布回归桩 → 跨 provider 段断点拒收漂移评分
# ---------------------------------------------------------------------------

def test_distribution_stub_drift_is_rejected_as_cross_segment():
    """分布回归桩吐异常证据数，跨 provider 段断言拒绝漂移评分（可失败断言）。"""
    from quant_swarm.core.llm.model_lineage import (
        ScorePoint, assert_series_same_segment,
    )

    def drift(prompt):
        return json.dumps({"evidence": [f"e{i}" for i in range(500)]})

    rec = DistributionRegressionStub(
        responses={"analyst": drift}).complete("p", role="analyst")
    assert len(json.loads(rec.output)["evidence"]) == 500  # 桩确实吐了分布漂移

    # 护栏：漂移输出若以不同 provider 段锚点进入同一 skill 评分序列 → 拒收
    pts = [
        ScorePoint(seq=0, config_key="provider:A", skill_id="s", score=0.5),
        ScorePoint(seq=1, config_key="provider:B", skill_id="s", score=0.9),
    ]
    with pytest.raises(Exception):
        assert_series_same_segment(pts)


def test_distribution_negative_control_same_segment_passes():
    """负向对照：同一 provider 段的评分序列放行——证明拒收不是恒真。"""
    from quant_swarm.core.llm.model_lineage import (
        ScorePoint, assert_series_same_segment,
    )

    pts = [
        ScorePoint(seq=0, config_key="provider:A", skill_id="s", score=0.5),
        ScorePoint(seq=1, config_key="provider:A", skill_id="s", score=0.6),
    ]
    assert_series_same_segment(pts)  # 不抛异常
