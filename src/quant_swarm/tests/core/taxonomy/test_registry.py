"""批次九：Taxonomy 冻结与家族提案验收。"""
from qledger.event_log import SqliteEventLog
from qledger.intake.narrative_intake import NarrativeIntake, UserNarrativeIntake, UserNarrativeRequest
from qledger.intake.schema import NarrativeMode
from qledger.taxonomy.registry import TaxonomyRegistry


def test_unknown_family_is_proposal_not_silently_admitted():
    log = SqliteEventLog(":memory:")
    taxonomy = TaxonomyRegistry(event_log=log)
    assert taxonomy.resolve("momentum")[1] == "accepted"

    family, status = taxonomy.resolve(
        "weather", narrative_hash="n1", author="analyst")
    assert family == "other"
    assert status == "proposal_pending"
    proposals = log.query("family_proposal")
    assert len(proposals) == 1
    assert proposals[0].payload["family_name"] == "weather"

    before = taxonomy.taxonomy_hash
    taxonomy.approve_proposal(
        "weather", approved_by="risk", adr_ref="ADR-001", quota=2)
    assert taxonomy.resolve("weather") == ("weather", "accepted")
    assert taxonomy.taxonomy_hash != before
    assert log.query("family_proposal_decided")
    assert len(log.query("taxonomy_version_committed")) == 2


def test_user_production_unknown_family_rejected_acceptance_allowed():
    log = SqliteEventLog(":memory:")
    taxonomy = TaxonomyRegistry(event_log=log)
    user = UserNarrativeIntake(event_log=log, taxonomy=taxonomy)
    intake = NarrativeIntake(event_log=log, user_intake=user, explorer=None)
    request = UserNarrativeRequest(
        text="天气异常导致电力需求上升从而形成交易机会",
        author="analyst", family="weather", ts=100.0,
    )
    assert user.submit(request) is None
    assert any(e.payload["reason"] == "family_proposal_pending"
               for e in log.query("narrative_intake_rejected"))

    acceptance_request = UserNarrativeRequest(
        text="天气异常导致电力需求上升从而形成交易机会",
        author="analyst", family="weather", ts=101.0,
        mode=NarrativeMode.ACCEPTANCE,
    )
    record = user.submit(acceptance_request)
    assert record is not None
    assert record.family == "other"
    assert record.provenance.mode == NarrativeMode.ACCEPTANCE
