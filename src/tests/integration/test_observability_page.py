"""OpenTelemetry 风格只读观测页守卫（Q129）。

锁定：
- span / metrics 只读事件流投影，event_log_refs 指向真实事件，不伪造权威语义；
- 导出过程不修改事实源（sha256 不变、事件数不变）；
- HTML 内嵌 JSON 转义安全、自包含；
- 空库与坏路径负向对照，不编造 trace / 指标。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "observability_page.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("observability_page_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _run(tmp_path, db, out_name="otel_out"):
    mod = _load_script()
    out = tmp_path / out_name
    old = sys.argv
    sys.argv = ["observability_page.py", "--path", str(db), "--out-dir", str(out)]
    try:
        code = mod.main()
    finally:
        sys.argv = old
    return code, out


def _seed(db: Path) -> None:
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    log = SqliteEventLog(str(db))
    scope = {"run_id": "run-otel-test"}
    log.append("run_mode_entered", {"mode": "real"}, scope=scope)
    log.append("direction_selected", {"families": ["volatility"]}, scope=scope)
    log.append("narrative_committed", {
        "hid": "volatility_0",
        "narrative": {"hid": "volatility_0", "mechanism_family": "volatility",
                      "direction": "short", "decay": "fast_decay"},
    }, scope=scope)
    log.append("llm_call_initiated", {
        "trace_id": "volatility_0:codegen:abc", "provider": "deepseek",
    })
    time.sleep(0.01)  # 真实时间戳跨度，验证 duration 来自事件而非估算
    log.append("llm_call_completed", {
        "trace_id": "volatility_0:codegen:abc", "provider": "deepseek",
        "served_model": "deepseek-flash",
        "usage": {"input_tokens": 100, "output_tokens": 20},
    })
    log.append("l2_encoded", {
        "hid": "volatility_0", "family": "volatility",
        "expression": "-ts_std(returns,60)", "ast_depth": 3,
    }, scope=scope)
    log.append("backtested", {
        "hid": "volatility_0", "expression": "-ts_std(returns,60)",
        "ic": -0.0438, "sharpe": 0.174,
    }, scope=scope)
    log.append("gate_decision", {
        "fid": "volatility_0", "admitted": False,
        "failure_stage": "statistical", "reasons": ["DSR too low"],
    }, scope=scope)
    log.append("trial_recorded", {
        "hid": "volatility_0", "mode": "production",
        "counted_in_n": True, "screening_level": "BACKTESTED",
    }, scope=scope)
    log.append("skill_graded", {
        "fid": "volatility_0", "target_skill": "codegen", "skill_score": 0.0,
    }, scope=scope)


def test_otel_model_projects_real_traces_spans_and_metrics(tmp_path):
    db = tmp_path / "events.db"
    _seed(db)
    code, out = _run(tmp_path, db)
    assert code == 0
    model = json.loads((out / "otel_export.json").read_text(encoding="utf-8"))
    assert model["schema"] == "qs.otel.view/v1"
    assert model["resource"]["chain.verified"] is True
    assert model["resource"]["event.count"] == 10

    assert len(model["traces"]) == 1
    trace = model["traces"][0]
    assert trace["run_id"] == "run-otel-test"
    names = {s["name"] for s in trace["spans"]}
    assert "run" in names
    assert "agent_hop:volatility_0" in names
    assert any(n.startswith("llm:") for n in names)

    hop = next(s for s in trace["spans"] if s["name"] == "agent_hop:volatility_0")
    assert hop["attributes"]["direction"] == "short"
    assert hop["attributes"]["expression"] == "-ts_std(returns,60)"
    assert hop["attributes"]["gate_admitted"] is False
    assert hop["attributes"]["failure_stage"] == "statistical"

    llm = next(s for s in trace["spans"] if s["name"].startswith("llm:"))
    assert llm["duration_ms"] > 0
    assert llm["attributes"]["provider"] == "deepseek"
    assert llm["attributes"]["input_tokens"] == 100
    assert llm["parent_span_id"] == hop["span_id"]

    # OTel 红线：每个 span 必须能回到真实事件，不得持有无引用的虚构数据
    by_seq = {e["seq"]: e for e in model["logs"]}
    for span in trace["spans"]:
        assert span["event_log_refs"]
        for ref in span["event_log_refs"]:
            assert ref["seq"] in by_seq
            assert by_seq[ref["seq"]]["event_type"] == ref["event_type"]
            assert by_seq[ref["seq"]]["content_hash"].startswith(ref["content_hash"])

    m = {x["name"]: x for x in model["metrics"]}
    assert m["qs.events.total"]["value"] == 10
    assert m["qs.factors.backtested"]["value"] == 1
    assert m["qs.gate.decisions"]["admitted"] == 0
    assert m["qs.trials.total"]["counted_in_n"] == 1
    assert m["qs.llm.calls"]["value"] == 1


def test_export_never_mutates_event_source(tmp_path):
    db = tmp_path / "events.db"
    _seed(db)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    code, out = _run(tmp_path, db)
    assert code == 0
    assert (out / "index.html").exists()
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    assert SqliteEventLog(str(db)).size() == 10


def test_html_is_self_contained_and_escapes_script_close(tmp_path):
    db = tmp_path / "xss.db"
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    SqliteEventLog(str(db)).append("custom_event", {
        "hint": "</script><img src=x onerror=alert(1)>",
    }, scope={"run_id": "run-xss"})
    code, out = _run(tmp_path, db)
    assert code == 0
    html = (out / "index.html").read_text(encoding="utf-8")
    assert "OTel 只引用不持有" in html
    assert "<\\/script>" in html
    assert html.count("</script>") == 2  # 仅模板自身的两段 script 收尾
    assert "<script src=" not in html
    assert "<link " not in html


def test_run_phase_window_attribution_is_explicit(tmp_path):
    """真实主链仅 run_phase_* 带 run_id；窗口内无锚点事件须显式标注推断来源。"""
    db = tmp_path / "window.db"
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    log = SqliteEventLog(str(db))
    log.append("run_phase_started", {"run_id": "run-window"}, scope={"run_id": "run-window"})
    log.append("direction_selected", {"families": ["volatility"]})  # 无 scope
    log.append("run_phase_completed", {"run_id": "run-window"}, scope={"run_id": "run-window"})
    code, out = _run(tmp_path, db, "window_out")
    assert code == 0
    model = json.loads((out / "otel_export.json").read_text(encoding="utf-8"))
    assert len(model["traces"]) == 1
    assert model["traces"][0]["run_id"] == "run-window"
    assert model["resource"]["attribution.counts"] == {"scope": 2, "run_phase_window": 1}
    direction = next(e for e in model["logs"] if e["event_type"] == "direction_selected")
    assert direction["attribution"] == "run_phase_window"
    assert direction["run_id"] == "run-window"


def test_non_finite_metrics_stay_strict_json(tmp_path):
    """真机回测指标可能含 NaN/Inf；浏览器 JSON.parse 拒绝裸 NaN，必须规范化。"""
    import re
    db = tmp_path / "nan.db"
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    SqliteEventLog(str(db)).append("backtested", {
        "hid": "vol_0", "ic": float("nan"), "sharpe": float("inf"),
    }, scope={"run_id": "run-nan"})
    code, out = _run(tmp_path, db, "nan_out")
    assert code == 0
    html = (out / "index.html").read_text(encoding="utf-8")
    raw = re.search(
        r'<script id="otel-data" type="application/json">(.*?)</script>',
        html, re.S).group(1).replace("<\\/", "</")
    def _reject_constant(token):
        raise ValueError(f"非合法 JSON 常量: {token}")
    parsed = json.loads(raw, parse_constant=_reject_constant)
    p = parsed["logs"][0]["payload"]
    assert p["ic"] == "NaN" and p["sharpe"] == "Infinity"
    json.loads((out / "otel_export.json").read_text(encoding="utf-8"),
               parse_constant=_reject_constant)


def test_empty_and_bad_path_negative_controls(tmp_path):
    db = tmp_path / "empty.db"
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    SqliteEventLog(str(db))
    code, out = _run(tmp_path, db, "empty_out")
    assert code == 0
    model = json.loads((out / "otel_export.json").read_text(encoding="utf-8"))
    assert model["traces"] == []
    assert model["logs"] == []
    assert all(m["value"] == 0 for m in model["metrics"])

    code, _ = _run(tmp_path, tmp_path / "missing.db", "missing_out")
    assert code == 1
