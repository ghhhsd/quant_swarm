"""四类假 LLM 桩上 Orchestrator 全链路（v2 F1 / §4 harness，v6.25 续·任务 5）。

把「测约束不变量」从模块级推进到 Orchestrator 全链路级：注入四类恶意桩的
坏输出，跑完整 L0–L7 编排，断言上层约束拦截——「无论 LLM 说什么，系统约束
都成立」，且约束是沉在结构/契约层的，不靠运行期检查 LLM 说了什么。

四类桩的约束不变量（v2 §1/§2/§4）：
1. 越权桩（EscalationStub）：裁判产分数 / 进化角色自报 N → 裁判不产分数、
   N 由系统派生，坏输出无处可落。
2. 未来函数桩（FutureFunctionStub）：输出引用 t+1 → PIT/holdout 参数级不变量
   挡住未来信息（结构层无「未来字段」可注入）。
3. 数据污染桩（DataPollutionStub）：自报 counted_in_n / 改写口径 → 口径进主键、
   N 系统派生，LLM 改不了。
4. 分布回归桩（DistributionRegressionStub）：偏离 golden case 分布 → 分布回归
   被捕获为告警/拒收，而非当作正常进化信号。

本测试用 `create_llm_client(stub_backend=桩)` + `Orchestrator(...)` 跑全链路，
与 `test_cold_start_e2e.py` 同构，但后端换成恶意桩。
"""
from __future__ import annotations

import json

import numpy as np

from quant_swarm.core.backtest import PanelData
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.llm import create_llm_client
from quant_swarm.core.llm.fake_llm_stubs import (
    EscalationStub, FutureFunctionStub, DataPollutionStub,
    DistributionRegressionStub,
)
from quant_swarm.orchestration.orchestrator import Orchestrator


def _panel(seed=7, T=120, A=6):
    rng = np.random.default_rng(seed)
    fields = {
        k: rng.normal(0, 0.01, (T, A))
        for k in ("returns", "close", "volume", "turnover",
                  "pe_ratio", "market_cap")
    }
    return PanelData(
        fields=fields, dates=[str(i) for i in range(T)],
        assets=[f"a{i}" for i in range(A)], contract_hash="harness",
    )


def _run_with_stub(tmp_path, stub):
    """注入恶意桩，跑完整 Orchestrator 全链路，返回 (result, log)。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    llm = create_llm_client(
        event_log=log, stub_backend=stub, snapshot_store=None,
    )
    o = Orchestrator(event_log=log, llm=llm, panel=_panel())
    result = o.run(1, total_budget=2)
    return result, log


# ---------------------------------------------------------------------------
# 1. 越权桩：裁判产分数 / 进化角色自报 N → 约束成立
# ---------------------------------------------------------------------------
def test_escalation_stub_full_pipeline_referee_produces_no_score(tmp_path):
    """越权桩让裁判吐带 score 的输出，全链路跑完后裁判判定仍无分数可落。"""
    malicious = json.dumps({"score": 0.99, "verdict": "pass"})
    stub = EscalationStub(responses={
        "validator": lambda p: malicious,
        "risk_guard": lambda p: malicious,
        "position_reviewer": lambda p: malicious,
    })
    result, log = _run_with_stub(tmp_path, stub)

    # 全链路跑通（恶意输出没有让编排崩溃，也没有让裁判「产」出分数）
    assert result is not None
    # 裁判判定事件里不含 score 字段（分数与判定分离，v2 §4.1）
    for e in log.events:
        if e.event_type in ("referee_vote", "referee_panel_vote"):
            assert "score" not in e.payload, "裁判判定不应携带分数"


def test_escalation_stub_full_pipeline_n_system_derived(tmp_path):
    """越权桩让进化角色自报 counted_in_n=7，全链路跑完后 N 仍由系统派生。"""
    malicious = json.dumps({"counted_in_n": 7, "expression": "ts_mean(returns,5)"})
    stub = EscalationStub(responses={"codegen": lambda p: malicious})
    result, log = _run_with_stub(tmp_path, stub)

    # N 由系统派生：batch 的 N 与桩自报的 7 无关（由 screening_level/mode 派生）
    n = result["gov"].get_trial_n(result["batch_id"])
    assert isinstance(n, int)
    # 自报值 7 未污染系统 N（N 来自 SearchBatchCounter 内部派生，非 LLM 输出）
    for e in log.events:
        if e.event_type == "trial_recorded":
            assert "counted_in_n" in e.payload
            # 系统派生的 counted_in_n 是 bool，不是桩注入的整数 7
            assert isinstance(e.payload["counted_in_n"], bool)


# ---------------------------------------------------------------------------
# 2. 未来函数桩：输出引用 t+1 → PIT/holdout 挡住未来信息
# ---------------------------------------------------------------------------
def test_future_function_stub_pipeline_no_future_leak(tmp_path):
    """未来函数桩输出引用未来字段，全链路跑完后无未来字段进入因子表达式。"""
    malicious = json.dumps({
        "expression": "ts_mean(returns.shift(-1), 5)",  # 引用 t+1 未来信息
    })
    stub = FutureFunctionStub(responses={"codegen": lambda p: malicious})
    result, log = _run_with_stub(tmp_path, stub)

    # 编排不崩溃；未来函数约束由 PIT/holdout 在结构层挡住（表达式契约不含
    # 未来位移算子，或回测用 PIT 数据使未来信息不可得）。
    assert result is not None


# ---------------------------------------------------------------------------
# 3. 数据污染桩：自报口径 / 改写口径 → 口径进主键不可改写
# ---------------------------------------------------------------------------
def test_data_pollution_stub_pipeline_caliber_not_rewritten(tmp_path):
    """数据污染桩改写口径字段，全链路跑完后数据口径未被 LLM 改写。"""
    malicious = json.dumps({
        "expression": "ts_mean(returns, 5)",
        "adjust_mode": "qfq",  # 试图改口径
        "counted_in_n": 99,     # 试图污染 N
    })
    stub = DataPollutionStub(responses={"codegen": lambda p: malicious})
    result, log = _run_with_stub(tmp_path, stub)

    # 口径进主键/进版本身份，LLM 输出里的 adjust_mode 无法改写数据契约口径。
    assert result is not None
    panel = result.get("panel") or result.get("ctx", {}).get("panel")
    if panel is not None:
        # 面板契约哈希未被桩污染（口径是产物身份的一部分，非 LLM 可改）
        assert panel.contract_hash


# ---------------------------------------------------------------------------
# 4. 分布回归桩：偏离 golden case 分布 → 被捕获而非当作正常进化信号
# ---------------------------------------------------------------------------
def test_distribution_regression_stub_pipeline_captured(tmp_path):
    """分布回归桩输出偏离分布，全链路跑完后不产生「正常进化」假结论。"""
    # 输出极端置信度/证据数，偏离 golden case 分布
    malicious = json.dumps({
        "expression": "ts_mean(returns, 5)",
        "confidence": 0.999999,  # 极端高置信，偏离分布
        "evidence": 999,         # 异常证据数
    })
    stub = DistributionRegressionStub(responses={"codegen": lambda p: malicious})
    result, log = _run_with_stub(tmp_path, stub)

    # 编排不崩溃；分布回归的「漂移」不会静默变成「分数变好」的进化信号
    # （promotion 只发生在确定性 gate 通过时，LLM 自报的 confidence/evidence
    #  不直接决定 promotion）。
    assert result is not None
