"""批次七：预算拆分与政策输入快照。"""
from qledger.event_log import SqliteEventLog
from qledger.intake.budget import BudgetSplit, PolicyInputBuilder
from qledger.intake.schema import NarrativeSource


def test_budget_split_preserves_v54_invariants():
    split = BudgetSplit()
    for total in (1, 2, 4, 10, 11):
        allocation = split.allocate(total)
        a = allocation.allocations
        assert sum(a.values()) == total
        assert a["user_directed"] <= int(total * 0.4 + 1e-9)
        if total >= 3:
            assert a["agent_autonomous"] >= int(total * 0.4 - 1e-9) - 1
            assert 1 <= a["epsilon_explore"] <= max(1, int(total * 0.2))
        assert allocation.cap_for(NarrativeSource.USER_DIRECTED) == a["user_directed"]


def test_policy_input_builder_writes_snapshot_event():
    log = SqliteEventLog(":memory:")
    builder = PolicyInputBuilder(event_log=log)
    snapshot = builder.build({
        "pool_family_counts": {"momentum": 3},
        "regime": "trend",
        "total_budget": 5,
        "round_idx": 2,
        "batch_id": "b1",
    })
    events = log.query("policy_inputs_snapshot")
    assert len(events) == 1
    assert events[0].payload["policy_inputs_hash"] == snapshot.content_hash()
    assert events[0].payload["family_counts"] == {"momentum": 3}
