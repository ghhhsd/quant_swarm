"""批次十：DriftSentinel 漂移检测验收。"""
from quant_swarm.core.drift import DriftSentinel
from quant_swarm.core.event_log import SqliteEventLog


def test_high_user_share_triggers_drift_alert():
    log = SqliteEventLog(":memory:")
    for idx in range(4):
        log.append("narrative_intake_accepted", {
            "provenance": {"source": "user_directed"},
            "family": "momentum",
            "cluster_id": f"c{idx}",
        })
    metrics = DriftSentinel(event_log=log, n_families=9).evaluate()
    assert metrics.user_share == 1.0
    assert "user_share_too_high" in metrics.reasons
    assert "family_collapse" in metrics.reasons
    assert log.query("drift_alert")


def test_balanced_autonomous_intake_has_no_alert():
    log = SqliteEventLog(":memory:")
    families = ("momentum", "value", "volatility", "liquidity",
                "higher_moment", "microstructure", "trend", "ml_synthesis",
                "other")
    for idx, family in enumerate(families):
        log.append("narrative_intake_accepted", {
            "provenance": {"source": "agent_autonomous"},
            "family": family,
            "cluster_id": f"c{idx}",
        })
    metrics = DriftSentinel(event_log=log, n_families=9).evaluate()
    assert metrics.user_share == 0.0
    assert metrics.family_entropy > 2.0
    assert metrics.reasons == []
    assert not log.query("drift_alert")
