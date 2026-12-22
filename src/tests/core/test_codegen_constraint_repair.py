"""Q96 守卫：DSL 约束真正传达到模型 + AST 拒绝纠错闭环。

背景（Q95 真机取证）：真机 codegen 的 9 个假设里 4 个挂在 AST 白名单——
模型臆造 `diff`/`ts_zscore`/`Skew_24m`/`bid_ask_spread`。根因是约束只写在
user prompt 自然语言层（且手写清单仅 6 字段+9 特征，真相源有 40 符号），
system 层无具体清单、schema 层无校验、违反后无反馈重试。

Q96 三层修复（本测试固化）：
1. DSL 符号全集从 qkernel.dsl 真相源生成（system 契约层最高优先级）；
2. 手写清单改为指向 system 契约，杜绝"prompt 清单 < 白名单"漂移；
3. AST 拒绝后把原因 + 完整清单 + 被拒历史回灌模型，最多纠错两次（Q133）。

STUB 后端首次必产出合法表达式，纠错分支在 STUB 下不触发——replay 幂等零影响。
"""
import json
import types

import pytest

from qagents.l1_favor.narrative import (
    Narrative, NarrativeCommitment, Direction, DecayPattern,
)
from qagents.l2_agents.codegen import CodegenAgent
from qagents.l2_agents.debate import DebateSummary
from qagents.l2_agents.llm_client import LLMCallRecord
from qledger.config import AGENT_CAPABILITIES


def _fixtures():
    n = Narrative(
        hid="h1", mechanism_family="momentum", direction=Direction.LONG,
        conditions=["c1"], decay=DecayPattern.PERSISTENT,
        economic_logic="动量延续", falsifiable_statement="可证伪",
    )
    commit = NarrativeCommitment(narrative=n, hash="abc", commit_event_hash="def")
    debate = DebateSummary(n_rounds=1, final_divergence=0.5, converged=True,
                           bull_points=["b"], bear_points=["r"])
    return n, commit, debate


class _SequenceStub:
    """按调用次序返回预设输出（模拟真机先臆造、后纠正）。"""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.i = 0
        self.prompts = []

    def complete(self, prompt, *, role, temperature=0.7,
                 max_tokens=1024, seed=None):
        self.prompts.append(prompt)
        out = self.outputs[min(self.i, len(self.outputs) - 1)]
        self.i += 1
        return LLMCallRecord(
            agent_role=role, model="stub", temperature=temperature,
            prompt=prompt, output=out, tokens_in=10, tokens_out=10, seed=seed,
        )


class _FakeGovernance:
    def __init__(self):
        self.event_log = _FakeEventLog()

    def consume_token(self, n):
        pass


class _FakeEventLog:
    def append(self, *a, **kw):
        pass


def _make_agent(outputs):
    AGENT_CAPABILITIES.setdefault("codegen", set()).add("llm_call")

    class _AuditedFacade:
        def __init__(self, stub):
            self.stub = stub

        def complete_sync(self, *, messages, **kw):
            prompt = "\n".join(m["content"] for m in messages)
            rec = self.stub.complete(
                prompt, role=kw.get("role", "codegen"),
                temperature=kw.get("temperature", 0.3),
                max_tokens=kw.get("max_tokens", 1024))
            return types.SimpleNamespace(
                ok=True, output=rec.output, error="", snapshot_ref="",
                fingerprint="", served_model="", eval_anchor="")

    stub = _SequenceStub(outputs)
    gov = _FakeGovernance()
    agent = CodegenAgent(_AuditedFacade(stub), gov)
    return agent, stub


def _json(expr, rationale="r"):
    return json.dumps({"expression": expr, "family": "momentum",
                       "rationale": rationale}, ensure_ascii=False)


def test_repair_succeeds_on_second_attempt():
    """AST 拒绝臆造字段后回灌纠错，第二次合法表达式应被采纳。"""
    agent, stub = _make_agent([
        _json("Skew_24m * 2"),
        _json("ts_mean(returns, 20)"),
    ])
    n, commit, debate = _fixtures()
    report = agent.run(n, commit, debate)
    assert report.expression == "ts_mean(returns, 20)"
    assert stub.i == 2, "应发生一次纠错重试"
    assert "受限 DSL 的合法符号全集" in stub.prompts[1]
    assert "Skew_24m" in stub.prompts[1]
    assert "未通过校验" in stub.prompts[1]
    assert len(report.llm_call_hashes) == 2, "两次 LLM 调用都应进审计哈希"


def test_repair_exhausted_still_fails():
    """负向对照：两次都臆造符号，必须抛 SYNTAX 失败（非恒真、不放行）。"""
    from qagents.l2_agents.base_agent import AgentFailure

    agent, stub = _make_agent([
        _json("bid_ask_spread * 2"),
        _json("yield_10y_vol * 3"),
    ])
    n, commit, debate = _fixtures()
    with pytest.raises(AgentFailure) as ei:
        agent.run(n, commit, debate)
    assert "重试后仍失败" in ei.value.message
    assert stub.i == 3, "Q133：首次 + 2 次纠错回灌耗尽后才拒绝"


def test_repair_succeeds_on_third_attempt():
    """Q133 真机取证：bid_ask_spread_quantile 两次回灌后纠回合法字段。"""
    agent, stub = _make_agent([
        _json("bid_ask_spread_quantile * 2"),
        _json("ts_zscore(bid_ask_spread_quantile, 20)"),
        _json("ts_mean(returns, 20)"),
    ])
    n, commit, debate = _fixtures()
    report = agent.run(n, commit, debate)
    assert report.expression == "ts_mean(returns, 20)"
    assert stub.i == 3
    assert len(report.llm_call_hashes) == 3
    # 第 2 次回灌点名非法字段；第 3 次回灌累积列出此前被拒尝试
    assert "被拒符号 `bid_ask_spread_quantile`" in stub.prompts[1]
    assert "此前已被拒绝的尝试" in stub.prompts[2]
    assert "bid_ask_spread_quantile * 2" in stub.prompts[2]
    assert "被拒符号 `ts_zscore`" in stub.prompts[2]


def test_stub_valid_first_attempt_no_retry():
    """STUB 路径：首次即合法，不触发重试（replay 幂等前提）。"""
    agent, stub = _make_agent([_json("ts_std(returns, 60)")])
    n, commit, debate = _fixtures()
    report = agent.run(n, commit, debate)
    assert stub.i == 1, "STUB 合法输出不得触发纠错重试"
    assert report.expression == "ts_std(returns, 60)"


def test_stub_prompt_has_no_bogus_symbols():
    """负向对照：首轮 prompt 不含臆造符号，且 system 层含此前遗漏的合法字段。"""
    agent, stub = _make_agent([_json("ts_std(returns, 60)")])
    n, commit, debate = _fixtures()
    agent.run(n, commit, debate)
    first = stub.prompts[0]
    for bogus in ("Skew_24m", "bid_ask_spread", "ts_zscore"):
        assert bogus not in first
    for real in ("main_net_inflow", "ev_ebitda", "amihud"):
        assert real in first, f"system 契约应含此前遗漏的合法符号 {real}"


def test_schema_constraints_reach_system_contract():
    """Q96 通用守卫：schema 的 enum/类型/范围必须进入 system 契约（所有 agent 自动受益）。

    Q96 真机取证：ANALYST_REPORT_SCHEMA 早有 view enum 和 evidence array 约束，
    但只在本地 DefensiveParser 校验，模型从未收到 → 9/9 假设输出 reject/plausible/
    长中文 + 字符串 evidence 全挂。此守卫确保约束从校验真相源直达模型输入。
    """
    from qagents.l2_agents.schema import (
        ANALYST_REPORT_SCHEMA, DEBATE_TURN_SCHEMA, schema_contract_text,
    )
    from qagents.l2_agents.analyst import AnalystAgent

    a = schema_contract_text(ANALYST_REPORT_SCHEMA)
    assert "bullish" in a and "bearish" in a and "neutral" in a
    assert "evidence" in a and "至少 1 个元素" in a
    d = schema_contract_text(DEBATE_TURN_SCHEMA)
    assert "bull" in d and "bear" in d

    # analyst 的 system 契约（经 BaseAgent 默认实现）确实含 view 枚举
    agent = AnalystAgent.__new__(AnalystAgent)
    sys_text = agent._system_contract(ANALYST_REPORT_SCHEMA)
    assert "只能是 bullish / bearish / neutral" in sys_text

    # 负向对照：无 schema 时不注入约束（零行为变更）
    assert agent._system_contract(None) == AnalystAgent._SYSTEM_CONTRACT


def test_schema_contract_is_deterministic():
    """schema 约束文本必须确定（排序稳定 → 请求指纹稳定 → replay 幂等）。"""
    from qagents.l2_agents.schema import ANALYST_REPORT_SCHEMA, schema_contract_text
    assert schema_contract_text(ANALYST_REPORT_SCHEMA) == \
        schema_contract_text(ANALYST_REPORT_SCHEMA)


def _llm_raw(obj: dict) -> dict:
    return {"choices": [{"message": {
        "content": json.dumps(obj, ensure_ascii=False)}}]}


def test_optional_null_field_is_normalized_before_validation():
    """Q96 真机 7/9 失败：可选字符串输出 null，应等价于字段缺省。"""
    from qagents.l2_agents.schema import DEBATE_TURN_SCHEMA, kernel_schema
    from qllm.defensive_parser import DefensiveParser

    schema = kernel_schema(DEBATE_TURN_SCHEMA, "round_idx", "side")
    raw = {"argument": "vol clustering", "strength": 0.7,
           "rebuttal_target": None}
    parsed = DefensiveParser.parse_structured(_llm_raw(raw), schema)
    assert parsed["data"]["argument"] == "vol clustering"
    assert "rebuttal_target" not in parsed["data"], "可选 null 应归一化为缺省"


def test_required_null_field_still_rejected():
    """负向对照：必填字段的 null 必须继续拒绝（归一化非恒真放行）。"""
    from qllm.defensive_parser import DefensiveParser
    from qllm.errors import SchemaViolation

    schema = {"type": "object", "required": ["argument"],
              "properties": {"argument": {"type": "string"}}}
    with pytest.raises(SchemaViolation):
        DefensiveParser.parse_structured(
            _llm_raw({"argument": None}), schema)


def test_debate_token_budget_prevents_real_truncation():
    """Q96/Q127 真机：1024 与 2048 都被用满截断（推理模型占掉大半预算）。

    Q131 真机扫描锁定上界：4096 已足够（36/36 stop，completion 峰值 2180），
    6144/8192/12288 对成功率零增益且线性放大预算扣减，不得无依据上调。
    """
    from qagents.l2_agents.debate import DebateAgent

    assert 4096 <= DebateAgent.max_tokens < 6144, (
        "真机辩论输出 1024/2048 两轮均被截断，token 预算不足会再次产生非法 JSON；"
        "Q131 实测 4096 已足够，更高档位只增加预算扣减")


def test_optional_null_accepted_by_agent_schema_validator():
    """第二层校验（BaseAgent.validate_schema）同样须把可选 null 当缺省。"""
    from qagents.l2_agents.schema import DEBATE_TURN_SCHEMA, validate_schema

    ok, reason = validate_schema(
        {"round_idx": 0, "side": "bull", "argument": "a", "strength": 0.5,
         "rebuttal_target": None}, DEBATE_TURN_SCHEMA)
    assert ok, reason

    # 负向对照：必填字段 null 必须继续拒绝
    ok, _ = validate_schema(
        {"round_idx": 0, "side": "bull", "argument": None, "strength": 0.5},
        DEBATE_TURN_SCHEMA)
    assert not ok


def test_dsl_contract_overrides_upstream_observable_claims():
    """真机模型曾以『上游称 observable/未被禁止』为由使用臆造字段。"""
    from qkernel.dsl import dsl_contract_text
    from qagents.l2_agents.codegen import CodegenAgent

    text = dsl_contract_text()
    assert "observable" in text and "没有例外" in text
    prompt = CodegenAgent._repair_prompt("orig", "bad_expr", "未声明字段: X")
    assert "未被禁止" in prompt and "没有例外" in prompt
    # Q133：点名被拒字段 + 累积被拒历史，防止重复臆造同类符号
    prompt2 = CodegenAgent._repair_prompt(
        "orig", "bad_expr2", "未声明字段: bid_ask_spread_quantile",
        history=[("bid_ask_spread_quantile * 2", "未声明字段: bid_ask_spread_quantile")])
    assert "被拒符号 `bid_ask_spread_quantile`" in prompt2
    assert "此前已被拒绝的尝试" in prompt2 and "bad_expr2" in prompt2


# ---- Q133：辩论层输出格式回灌重试 -----------------------------------------
def _make_debate_agent(complete_sync):
    from qagents.l2_agents.debate import DebateAgent

    AGENT_CAPABILITIES.setdefault("debate_bear", set()).add("llm_call")

    class _FakeEventLog:
        def __init__(self):
            self.events = []

        def append(self, event_type, payload, **kw):
            self.events.append((event_type, dict(payload)))

    class _FakeGov:
        def __init__(self):
            self.event_log = _FakeEventLog()

        def consume_token(self, n):
            pass

    class _Facade:
        def __init__(self, fn):
            self.fn = fn

        def complete_sync(self, *, messages, **kw):
            return self.fn(messages, **kw)

    gov = _FakeGov()
    return DebateAgent(_Facade(complete_sync), gov, "bear"), gov


def _ok_resp(text):
    return types.SimpleNamespace(
        ok=True, output=text, error="", snapshot_ref="",
        fingerprint="", served_model="", eval_anchor="")


def test_debate_format_repair_succeeds_and_records_retry():
    """Q129 seq315 复现：无 JSON 块时同 provider 回灌一次并写 llm_call_retried。"""
    from qledger.events import LLM_CALL_RETRIED
    from qllm.errors import SchemaViolation

    calls = []

    def complete(messages, **kw):
        calls.append((messages, dict(kw)))
        if len(calls) == 1:
            raise SchemaViolation("未找到 JSON 块")
        return _ok_resp(json.dumps({
            "argument": "vol clustering", "strength": 0.6,
            "rebuttal_target": "",
        }, ensure_ascii=False))

    agent, gov = _make_debate_agent(complete)
    turn = agent.run(_fixtures()[0], 0, [])
    assert turn.argument == "vol clustering" and turn.strength == 0.6
    assert len(calls) == 2
    assert calls[0][1]["role"] == calls[1][1]["role"] == "debate_bear"
    assert calls[0][1]["max_tokens"] == calls[1][1]["max_tokens"] == 4096
    assert calls[0][1]["trace_id"] != calls[1][1]["trace_id"]

    retries = [p for et, p in gov.event_log.events if et == LLM_CALL_RETRIED]
    assert len(retries) == 1
    assert retries[0]["retry_of"] == calls[0][1]["trace_id"]
    assert retries[0]["trace_id"] == calls[1][1]["trace_id"]
    assert retries[0]["reason"] == "schema_format_repair"
    assert "未找到 JSON 块" in retries[0]["error"]
    second_prompt = "\n".join(m["content"] for m in calls[1][0])
    assert "未找到 JSON 块" in second_prompt
    assert "仅输出 JSON 本身" in second_prompt
    assert "argument" in second_prompt


def test_debate_format_repair_does_not_retry_transport_or_budget():
    """负向对照：传输故障与预算不足绝不触发格式回灌重试。"""
    from qagents.l0_governance.quota import BudgetExceeded
    from qagents.l2_agents.base_agent import AgentFailure
    from qledger.events import LLM_CALL_RETRIED

    for exc in (RuntimeError("call failed after retries"),
                BudgetExceeded("Token", 4200, 3166)):
        calls = []

        def complete(messages, **kw):
            calls.append(kw)
            raise exc

        agent, gov = _make_debate_agent(complete)
        with pytest.raises(AgentFailure) as ei:
            agent.run(_fixtures()[0], 0, [])
        assert ei.value.format_error is False
        assert len(calls) == 1
        assert not [p for et, p in gov.event_log.events
                    if et == LLM_CALL_RETRIED]


def test_debate_format_repair_exhausted_still_fails():
    """负向对照：回灌一次后仍格式错误，必须抛可分类失败（非恒真放行）。"""
    from qagents.l2_agents.base_agent import AgentFailure
    from qledger.events import LLM_CALL_RETRIED
    from qllm.defensive_parser import ParseError
    from qllm.errors import SchemaViolation

    calls = []

    def complete(messages, **kw):
        calls.append(kw)
        if len(calls) == 1:
            raise SchemaViolation("未找到 JSON 块")
        raise ParseError("JSON 解析失败: Expecting value")

    agent, gov = _make_debate_agent(complete)
    with pytest.raises(AgentFailure) as ei:
        agent.run(_fixtures()[0], 0, [])
    assert ei.value.format_error is True
    assert "格式回灌重试 1 次后仍失败" in ei.value.message
    assert "JSON 解析失败" in ei.value.message
    assert len(calls) == 2
    assert len([p for et, p in gov.event_log.events
                if et == LLM_CALL_RETRIED]) == 1
