"""Q139：L1 叙事可观测性三处断口守卫（生成 → 叙事门 → 粗筛）。

可失败断言：
1. Narrator 把 dsl_contract_text() 注入 system 契约并要求 observable_fields；
   缺失/空声明的旧格式输出被 _parse 拒绝（负向对照）。
2. NarrativeGate 确定性拒绝清单外字段，合法声明通过并进入 content_hash。
3. ProxyScreener 前置可观测性校验 + 用声明字段作去重键（而非 mechanism_family），
   非法字段绕过叙事门时粗筛仍兜底拒绝。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from qagents.l1_favor import (
    DecayPattern, Direction, Narrative, NarrativeCommitter, NarrativeGate,
    Narrator,
)
from qagents.l5_vag.proxy_screener import ProxyScreener
from qkernel.dsl import dsl_contract_text
from qledger.config import KernelConfig
from qledger.event_log import SqliteEventLog
from qorchestrator.orchestrator import Orchestrator
from qagents.l0_governance import GovernanceLayer


class _FakeLLM:
    def __init__(self, output: str):
        self.output = output
        self.calls = []

    def complete_sync(self, *, messages, **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        return SimpleNamespace(output=self.output, ok=True, error="")


def _narrative(hid: str, family: str = "momentum",
               fields=None) -> Narrative:
    return Narrative(
        hid=hid,
        mechanism_family=family,
        direction=Direction.LONG,
        conditions=["高流动性市场"],
        decay=DecayPattern.PERSISTENT,
        economic_logic="动量延续效应",
        falsifiable_statement="若 OOS 期 IC 不显著为正，则假设被证伪",
        observable_fields=list(fields or []),
    )


def _valid_narrative_json(fields) -> str:
    return json.dumps({
        "direction": "long",
        "conditions": ["高流动性市场"],
        "decay": "persistent",
        "economic_logic": "动量延续效应",
        "falsifiable_statement": "若 OOS 期 IC 不显著为正，则假设被证伪",
        "observable_fields": fields,
    }, ensure_ascii=False)


def test_narrator_injects_contract_and_requires_observable_fields(tmp_path):
    """断口 1：system 契约注入合法符号全集；缺声明的旧输出被拒绝。"""
    log = SqliteEventLog(str(tmp_path / "narrator.db"))
    good = _FakeLLM(_valid_narrative_json(["returns", "amihud"]))
    narrator = Narrator(good, event_log=log)
    policy = SimpleNamespace(policy_hash="p139")

    # 用 _call_llm / _parse 精确验证 prompt 结构与解析契约，避免发真实 HTTP
    raw = narrator._call_llm("momentum", "batch_001_momentum_0", policy)
    assert raw == good.output
    system, user = good.calls[0]["messages"]
    assert system["role"] == "system" and user["role"] == "user"
    assert dsl_contract_text() in system["content"], "system 未注入 DSL 符号全集"
    assert "observable_fields" in system["content"]
    assert "observable_fields" in user["content"]
    assert "amihud" in system["content"] and "bid_ask_spread_quantile" not in system["content"]

    parsed = Narrator._parse("momentum", "batch_001_momentum_0", raw)
    assert parsed is not None
    assert parsed.observable_fields == ["returns", "amihud"]
    assert parsed.to_dict()["observable_fields"] == ["returns", "amihud"]
    # 声明进入预承诺哈希：字段变化必须改变叙事哈希
    assert parsed.content_hash() != _narrative(
        "batch_001_momentum_0", fields=["returns"]).content_hash()

    # 负向对照：缺字段 / 空数组 / 非数组均拒绝解析
    for bad in (_valid_narrative_json([]),
                json.dumps({"economic_logic": "x"}),
                _valid_narrative_json("returns")):
        assert Narrator._parse("momentum", "h", bad) is None


def test_narrative_gate_checks_observable_fields(tmp_path):
    """断口 2：清单外字段被叙事门拒绝，合法/空声明通过。"""
    log = SqliteEventLog(str(tmp_path / "gate.db"))
    gate = NarrativeGate(log)

    bad = gate.commit(_narrative("h_bad", fields=["bid_ask_spread_quantile"]))
    assert not bad.passed
    assert "清单外字段" in bad.failure_trace.message
    assert "bid_ask_spread_quantile" in bad.failure_trace.message
    assert len(log.query("narrative_gate_failed")) == 1
    assert len(log.query("narrative_committed")) == 0

    ok = gate.commit(_narrative("h_ok", fields=["returns", "amihud"]))
    assert ok.passed and ok.commitment is not None
    committed = log.query("narrative_committed")
    assert len(committed) == 1
    assert committed[0].payload["narrative"]["observable_fields"] == ["returns", "amihud"]

    # 兼容对照：用户自由文本/历史叙事无显式声明时不误杀
    legacy = gate.commit(_narrative("h_legacy", fields=[]))
    assert legacy.passed


def test_proxy_screen_uses_declared_fields_and_rejects_unobservable(tmp_path):
    """断口 3：粗筛以声明字段作去重键，并对绕过门控的清单外字段兜底拒绝。"""
    log = SqliteEventLog(str(tmp_path / "screen.db"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=20, triggered_by="test")
    committer = NarrativeCommitter(log)
    narratives = [
        _narrative("h_returns", "momentum", ["returns"]),
        _narrative("h_amihud", "momentum", ["amihud"]),
        _narrative("h_dup", "momentum", ["returns"]),  # 与 h_returns 同字段
        _narrative("h_bad", "microstructure", ["bid_ask_spread_quantile"]),
    ]
    commitments = [committer.commit(n) for n in narratives]

    orch = Orchestrator.__new__(Orchestrator)
    orch.event_log = log
    orch.replay_contexts = None
    orch.runtime_mode = None
    ctx = {
        "proxy_screener": ProxyScreener(event_log=log),
        "gov": gov,
        "narratives": narratives,
        "commitments": commitments,
        "batch_id": "batch_139",
        "policy": SimpleNamespace(policy_hash="p139"),
        "narrative_by_hid": {},
        "regime": "sideways",
        # 已有因子表达式以 observable_fields 为去重键；冷启动时若为空则
        # ProxyScreener 会 dedup_skipped=True，无法验证去重键来源。
        "known_codes": ["observable_fields:returns"],
    }
    out = orch._l1_proxy_screen(ctx)
    survivors = [n.hid for n in out["screened_narratives"]]
    assert survivors == ["h_amihud"], f"实际存活: {survivors}"

    events = [e.payload for e in log.query("proxy_screened")]
    by_hid = {p["hid"]: p for p in events}
    assert all(p["code_source"] == "observable_fields" for p in events)
    assert by_hid["h_amihud"]["passed"] is True
    assert by_hid["h_returns"]["passed"] is False
    assert by_hid["h_dup"]["passed"] is False
    assert "去重命中" in by_hid["h_returns"]["reason"]
    assert by_hid["h_bad"]["passed"] is False
    assert by_hid["h_bad"]["stage"] == "unobservable"
    assert "清单外字段" in by_hid["h_bad"]["reason"]

    # 负向对照：若退回旧口径 mechanism_family，则 known_codes 中的
    # observable_fields:returns 与 "momentum" 无 token 重叠，h_returns 不会被去重。
    assert ProxyScreener._dedup_distance(
        "observable_fields:returns", ["observable_fields:returns"]) == 0.0
    assert ProxyScreener._dedup_distance(
        "momentum", ["observable_fields:returns"]) == 1.0
