"""Q135：analyst 并发与只读顺序守卫。

锁定（可失败断言 + 负向对照）：
1. 真并发：technical / fundamental 两个 analyst 的 LLM 调用确实时间重叠
   （Barrier 强制同步，串行必超时）；关闭开关后负向对照必须不重叠；
2. 只读顺序：并发执行后 append-only 事件流哈希链完整、seq 连续、
   AGENT_HOP_STARTED/COMPLETED 按 role 正确配对；观测页投影只读
   （导出前后源库 sha256 不变、event_log_refs 全部指向真实事件）；
3. 结果顺序确定：analysts 恒按 [technical, fundamental] 汇总；
4. 预算原子性：并发扣减不超支、成功次数精确。

纪律：本测试只用桩后端验证并发编排与事件语义，不冒充真机 LLM 结论。
"""
from __future__ import annotations

import hashlib
import importlib.util
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "observability_page.py"


def _load_observability():
    spec = importlib.util.spec_from_file_location(
        "observability_page_q135", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class _ProbeStub:
    """包住确定性桩，记录 analyst 调用是否重叠与进入/退出顺序。"""

    def __init__(self, inner, barrier=None):
        self.inner = inner
        self.barrier = barrier
        self.lock = threading.Lock()
        self.active = 0
        self.overlap = False
        self.order = []

    def complete(self, prompt, role="stub", **kw):
        if role in ("analyst_technical", "analyst_fundamental"):
            with self.lock:
                self.active += 1
                self.overlap = self.overlap or self.active > 1
                self.order.append(("enter", role))
            try:
                if self.barrier is not None:
                    self.barrier.wait(timeout=2.0)
            finally:
                with self.lock:
                    self.active -= 1
                    self.order.append(("exit", role))
        return self.inner.complete(prompt, role=role, **kw)


def _build(tmp_path, *, parallel: bool, barrier=None):
    from qagents.l0_governance import GovernanceLayer
    from qagents.l1_favor import DecayPattern, Direction, Narrative, NarrativeGate
    from qagents.l2_agents import MultiAgentNetwork, StubLLMClient
    from qledger.config import KernelConfig
    from qledger.event_log import SqliteEventLog
    from qllm import AuditedLLMClient, SnapshotStore

    tag = "parallel" if parallel else "serial"
    db = tmp_path / f"events_{tag}.db"
    log = SqliteEventLog(str(db))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=20, triggered_by="q135")
    probe = _ProbeStub(StubLLMClient("analyst", seed=1), barrier=barrier)
    analyst_llm = AuditedLLMClient(
        event_log=log,
        snapshot_store=SnapshotStore(str(tmp_path / f"snap_{tag}")),
        stub_backend=probe,
        enforce_role_routing=False,
    )
    net = MultiAgentNetwork(
        governance=gov,
        analyst_llm=analyst_llm,
        debate_llm=StubLLMClient("debate", seed=2),
        codegen_llm=StubLLMClient("codegen", seed=3),
        max_debate_rounds=2,
        convergence_threshold=0.15,
        enable_analyst_parallel=parallel,
    )
    narrative = Narrative(
        hid="h_q135", mechanism_family="momentum",
        direction=Direction.LONG, conditions=["正常市场"],
        decay=DecayPattern.PERSISTENT, economic_logic="动量延续",
        falsifiable_statement="若 OOS 不显著则证伪",
    )
    commitment = NarrativeGate(log).commit(narrative).commitment
    return db, log, gov, net, probe, narrative, commitment


def test_analyst_parallel_overlaps_and_readonly_order(tmp_path):
    from qledger.event_log.chain_verifier import ChainVerifier

    barrier = threading.Barrier(2, timeout=2.0)
    db, log, gov, net, probe, narrative, commitment = _build(
        tmp_path, parallel=True, barrier=barrier)
    result = net.run(narrative, commitment)

    # 1) 真并发：两 analyst 必须同时到达 barrier，否则 BrokenBarrierError
    assert probe.overlap is True, "analyst 并发未产生时间重叠"
    assert [a.analyst for a in result.analysts] == ["technical", "fundamental"]
    assert result.codegen.hid == "h_q135"

    # 2) append-only 顺序与哈希链完整
    mod = _load_observability()
    records = mod.load_events(db)
    errors, n_events = ChainVerifier.verify_from_path(str(db))
    assert errors == [], f"并发后事件链损坏: {errors}"
    assert n_events == len(records), "链校验事件数与只读投影不一致"

    seqs = [seq for seq, _ in records]
    assert seqs == list(range(1, len(records) + 1)), "事件序号不连续"

    hop_starts = [(seq, ev.payload["role"]) for seq, ev in records
                  if ev.event_type == "agent_hop_started"]
    hop_ends = [(seq, ev.payload["role"]) for seq, ev in records
                if ev.event_type == "agent_hop_completed"]
    assert len(hop_starts) == len(hop_ends) == 5  # 2 analyst + debate + plan_gate + codegen
    for role in ("analyst_technical", "analyst_fundamental"):
        s = [seq for seq, r in hop_starts if r == role]
        e = [seq for seq, r in hop_ends if r == role]
        assert len(s) == 1 and len(e) == 1 and s[0] < e[0], f"{role} hop 配对异常"

    # 3) 只读投影：导出不改事实源，span 的 event_log_refs 全指向真实事件
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    model = mod.build_otel_model(records, str(db))
    html = mod.render_html(model)
    assert "const LIVE = false" in html
    after = hashlib.sha256(db.read_bytes()).hexdigest()
    assert before == after, "观测页投影改写了事件库"
    valid_seqs = set(seqs)
    for trace in model["traces"]:
        for span in trace["spans"]:
            assert all(r["seq"] in valid_seqs for r in span["event_log_refs"])
    assert gov.quota.current.token_used > 0


def test_parallel_off_is_serial_negative_control(tmp_path):
    """负向对照：关闭 enable_analyst_parallel 后两 analyst 不重叠。"""
    db, log, gov, net, probe, narrative, commitment = _build(
        tmp_path, parallel=False, barrier=None)
    result = net.run(narrative, commitment)
    assert probe.overlap is False, "串行负向对照竟出现重叠"
    assert [a.analyst for a in result.analysts] == ["technical", "fundamental"]
    roles = [r for _, r in probe.order]
    first = roles[0]
    assert roles[:2] == [first, first], "串行模式仍交错进入两个 analyst"

    from qledger.event_log.chain_verifier import ChainVerifier
    assert ChainVerifier.verify_from_path(str(db))[0] == []


def test_quota_concurrent_consume_is_atomic():
    """并发扣减不超支：16 线程各扣 100，配额 1000 时恰有 10 次成功。"""
    from qagents.l0_governance.quota import BudgetExceeded, QuotaManager

    qm = QuotaManager(1000, 1000.0, 100)
    qm.start_round()
    ok = []
    failed = []

    def worker():
        try:
            qm.consume_token(100)
            ok.append(1)
        except BudgetExceeded:
            failed.append(1)

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(lambda _: worker(), range(16)))
    assert len(ok) == 10 and len(failed) == 6
    assert qm.current.token_remaining == 0
