"""批次八：生产 N / acceptance N / effective N / post_hoc 记账验收。"""
from types import SimpleNamespace

from qledger.event_log import SqliteEventLog
from qledger.intake.schema import NarrativeMode, NarrativeSource, Provenance
from qledger.stats.post_hoc import PostHocDetector
from qledger.trial_counter import ScreeningLevel, SearchBatchCounter


def test_effective_n_collapses_high_correlation_cluster():
    counter = SearchBatchCounter(event_log=SqliteEventLog(":memory:"))
    for idx in range(3):
        counter.record(
            "b1", f"h{idx}", ScreeningLevel.BACKTESTED,
            net_sharpe=0.5, n_obs=100, cluster_id="cluster-1",
        )
    assert counter.get_n("b1") == 3
    assert counter.get_effective_n("b1") == 1.0
    assert all(r.counted_in_n for r in counter.get_records("b1"))


def test_acceptance_and_post_hoc_do_not_enter_production_n():
    counter = SearchBatchCounter(event_log=SqliteEventLog(":memory:"))
    counter.record("b1", "prod", ScreeningLevel.BACKTESTED, 0.1, 100)
    counter.record(
        "b1", "accept", ScreeningLevel.BACKTESTED, 0.1, 100,
        mode=NarrativeMode.ACCEPTANCE.value,
    )
    counter.record(
        "b1", "posthoc", ScreeningLevel.BACKTESTED, 0.1, 100,
        post_hoc=True,
    )
    assert counter.get_n("b1") == 1
    assert counter.get_n_acceptance("b1") == 1
    assert counter.get_effective_n("b1") == 1.0


def test_post_hoc_detector_hard_and_soft_paths():
    log = SqliteEventLog(":memory:")
    detector = PostHocDetector(event_log=log)
    record = SimpleNamespace(
        hid="new_1",
        narrative_hash="hash_new",
        family="momentum",
        narrative=SimpleNamespace(economic_logic="动量在成交量放大后延续"),
        provenance=Provenance(
            source=NarrativeSource.USER_DIRECTED,
            author="analyst", ts=200.0,
        ),
    )
    assert detector.assess(record)["post_hoc"] is False

    log.append("backtested", {
        "hid": "old_1", "narrative_hash": "hash_old",
        "narrative": {"economic_logic": "动量在成交量放大后延续"},
    })
    assert detector.assess(record)["post_hoc"] is True

    record.narrative_hash = "hash_another"
    record.narrative = SimpleNamespace(economic_logic="完全不同的价值叙事")
    promoted = log.append("promoted", {"fid": "f1", "family": "momentum"})
    record.provenance = Provenance(
        source=NarrativeSource.USER_DIRECTED,
        author="analyst", ts=promoted.timestamp + 100.0,
    )
    assert detector.assess(record)["suspected_post_hoc"] is True
