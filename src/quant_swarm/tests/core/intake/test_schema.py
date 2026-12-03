"""批次六：v5.4 事件 schema 与数据结构验收。"""
from quant_swarm.core import events as flow_events
from quant_swarm.core.intake import (
    BudgetAllocation,
    NarrativeMode,
    NarrativeRecord,
    NarrativeSource,
    PolicyInputsSnapshot,
    Provenance,
)
from quant_swarm.main_tier.l1_favor.narrative import (
    DecayPattern, Direction, Narrative,
)


def test_v54_events_registered():
    for name in (
        "POLICY_INPUTS_SNAPSHOT", "BUDGET_ALLOCATED",
        "NARRATIVE_INTAKE_ACCEPTED", "NARRATIVE_INTAKE_REJECTED",
        "FAMILY_PROPOSAL", "FAMILY_PROPOSAL_DECIDED",
        "TAXONOMY_VERSION_COMMITTED", "DRIFT_ALERT", "SHADOW_FINALIZED",
    ):
        value = getattr(flow_events, name)
        assert value in flow_events.FLOW_EVENTS


def test_narrative_record_requires_provenance_and_hash():
    narrative = Narrative(
        hid="h1", mechanism_family="momentum", direction=Direction.LONG,
        conditions=["c1"], decay=DecayPattern.UNKNOWN,
        economic_logic="趋势延续", falsifiable_statement="样本外 IC > 0",
    )
    record = NarrativeRecord(
        narrative=narrative,
        commitment=type("C", (), {"hash": narrative.content_hash()})(),
        narrative_hash=narrative.content_hash(),
        provenance=Provenance(
            source=NarrativeSource.USER_DIRECTED,
            author="analyst", ts=1.0, mode=NarrativeMode.PRODUCTION,
        ),
        family="momentum",
        post_hoc=False,
        cluster_id="cluster-1",
    )
    payload = record.to_dict()
    assert payload["provenance"]["source"] == "user_directed"
    assert payload["provenance"]["mode"] == "production"
    assert payload["narrative_hash"] == narrative.content_hash()
    assert payload["cluster_id"] == "cluster-1"


def test_policy_snapshot_and_budget_hash_are_deterministic():
    snapshot = PolicyInputsSnapshot(
        family_counts={"momentum": 2}, regime="sideways",
        capacity_status={}, recent_decay_signals=(),
        total_budget=4, round_idx=1, batch_id="b1",
    )
    assert snapshot.content_hash() == PolicyInputsSnapshot(**snapshot.to_dict()).content_hash()
    allocation = BudgetAllocation(
        total_budget=4,
        allocations={"user_directed": 1, "agent_autonomous": 2,
                     "epsilon_explore": 1},
        limits={"user_max": 0.4, "agent_min": 0.4, "epsilon": (0.1, 0.2)},
    )
    assert allocation.cap_for(NarrativeSource.USER_DIRECTED) == 1
    assert allocation.content_hash() == BudgetAllocation(**allocation.to_dict()).content_hash()
