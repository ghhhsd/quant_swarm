"""
C1.5 新颖性门测试。

1. 阈值事前冻结
2. 二次 commit 被拒
3. 从库标定
4. 三档判定
5. 机制开放集
6. 新机制进事件流
7. 异质来源
8. shadow 汇总
9. shadow 不阻断
"""
import pytest

from quant_swarm.candidate_tier.c1_5_novelty import (
    KnownFactorLibrary, KnownFactor, SemanticDistance, ASTDistance,
    MechanismDeclaration, MechanismValidator,
    HeterogeneousGenerator, HeterogeneousHypothesis, HypothesisSource,
    NoveltyGate, NoveltyVerdict, NoveltyThresholdCommitter,
)
from quant_swarm.core.event_log import SqliteEventLog


def _make_gate(tmp_path, library=None):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    library = library or KnownFactorLibrary()
    sem = SemanticDistance()
    ast = ASTDistance()
    committer = NoveltyThresholdCommitter(log)
    sem_thr, ast_thr = committer.calibrate_from_library(
        library, sem, ast, percentile=10.0)
    th = committer.commit(sem_thr, ast_thr, note="从学术库标定")
    return NoveltyGate(
        library=library, thresholds=th,
        semantic=sem, ast_dist=ast,
        event_log=log,
    ), log


def test_threshold_commit_once(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    library = KnownFactorLibrary()
    committer = NoveltyThresholdCommitter(log)
    sem_thr, ast_thr = committer.calibrate_from_library(
        library, SemanticDistance(), ASTDistance())
    committer.commit(sem_thr, ast_thr)
    with pytest.raises(ValueError):
        committer.commit(0.5, 0.5)


def test_calibration_from_library(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    library = KnownFactorLibrary()
    committer = NoveltyThresholdCommitter(log)
    sem_thr, ast_thr = committer.calibrate_from_library(
        library, SemanticDistance(), ASTDistance(), percentile=10.0)
    assert 0 < sem_thr < 1
    assert 0 < ast_thr < 1


def test_duplicate_verdict(tmp_path):
    gate, _ = _make_gate(tmp_path)
    hyp = HeterogeneousHypothesis(
        hid="h_dup", family="momentum",
        raw_text="与库中完全相同",
        code="ts_mean(returns, 20) - ts_mean(returns, 60)",
        source=HypothesisSource.LLM,
        mechanism_family="momentum",
        failure_precondition="高波动期失效",
        economic_rationale="动量延续",
    )
    d = gate.evaluate(hyp)
    assert d.verdict == NoveltyVerdict.DUPLICATE


def test_mechanism_open_set(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    validator = MechanismValidator(log)
    decl = MechanismDeclaration(
        mechanism_family="量子金融",
        failure_precondition="市场正常期",
        economic_rationale="量子效应",
    )
    ok, reason = validator.validate(decl)
    assert ok
    assert decl.is_novel_mechanism

    decl_bad = MechanismDeclaration(
        mechanism_family="",
        failure_precondition="x",
        economic_rationale="y",
    )
    ok, reason = validator.validate(decl_bad)
    assert not ok


def test_novel_mechanism_logged(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    validator = MechanismValidator(log)
    decl = MechanismDeclaration(
        mechanism_family="全新机制",
        failure_precondition="x",
        economic_rationale="y",
    )
    validator.validate(decl)
    assert len(log.query("novel_mechanism_declared")) == 1


def test_heterogeneous_sources(tmp_path):
    gen = HeterogeneousGenerator(seed=42)
    library = KnownFactorLibrary()
    known_codes = [f.code for f in library.get_all()]

    llm_hyps = gen.generate_llm(3)
    rule_hyps = gen.generate_rule_template(3)
    resid_hyps = gen.generate_residual(known_codes, 3)
    alt_hyps = gen.generate_alternative_data(3)

    all_hyps = llm_hyps + rule_hyps + resid_hyps + alt_hyps
    sources = {h.source for h in all_hyps}
    assert len(sources) == 4


def test_shadow_summary(tmp_path):
    gate, _ = _make_gate(tmp_path)
    gen = HeterogeneousGenerator(seed=42)
    library = KnownFactorLibrary()
    known_codes = [f.code for f in library.get_all()]
    hyps = (gen.generate_llm(5) + gen.generate_rule_template(5) +
            gen.generate_residual(known_codes, 5) +
            gen.generate_alternative_data(5))
    decisions = gate.evaluate_batch(hyps)
    summary = gate.shadow_summary(decisions)
    assert summary["n_total"] == 20
    assert summary["n_novel"] + summary["n_variant"] + summary["n_duplicate"] == 20
    assert summary["would_filter"] == summary["n_variant"] + summary["n_duplicate"]


def test_shadow_does_not_block(tmp_path):
    gate, log = _make_gate(tmp_path)
    gen = HeterogeneousGenerator(seed=42)
    hyps = gen.generate_llm(3)
    decisions = gate.evaluate_batch(hyps)
    for d in decisions:
        assert d.shadow
    assert len(log.query("novelty_shadow_decision")) == 3