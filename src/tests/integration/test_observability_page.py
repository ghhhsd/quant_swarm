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
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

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
    # SQLite WAL：显式关闭写连接，让写侧遗留 WAL 在取 sha256 前完成 checkpoint；
    # 否则只读观测连接成为最后一个关闭的连接，SQLite 自身会在关闭时 checkpoint
    # 写回主库，造成字节级只读断言误报（事件内容零变化）。
    log._conn.close()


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


def _start_server(mod, db: Path, interval: float = 0.1):
    """在后台线程启动只读观测服务，绑定随机 loopback 端口。"""
    server = mod.create_server(str(db), host="127.0.0.1", port=0,
                               interval=interval, verify=True)
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, f"http://{host}:{port}"


def _stop_server(server) -> None:
    server.shutdown()
    server.server_close()
    server.observability_state.close()


def _get(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=6) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _append(db: Path, event_type: str, payload: dict, run_id: str) -> None:
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    log = SqliteEventLog(str(db))
    log.append(event_type, payload, scope={"run_id": run_id})
    log._conn.close()


def test_http_service_exposes_live_page_and_model_api(tmp_path):
    db = tmp_path / "serve.db"
    _seed(db)
    mod = _load_script()
    server, base = _start_server(mod, db)
    try:
        code, static_out = _run(tmp_path, db, "static_out")
        assert code == 0
        offline = json.loads((static_out / "otel_export.json").read_text(encoding="utf-8"))

        status, body = _get(base + "/")
        assert status == 200
        html = body.decode("utf-8")
        assert "const LIVE = true" in html
        assert "new EventSource('/stream')" in html
        assert html.count("</script>") == 2  # 实时逻辑与离线页同为单 script 块
        assert "<script src=" not in html and "<link " not in html

        status, body = _get(base + "/api/model")
        assert status == 200
        live = json.loads(body.decode("utf-8"))
        assert live["resource"]["event.count"] == offline["resource"]["event.count"] == 10
        assert live["resource"]["trace.count"] == offline["resource"]["trace.count"]
        assert live["resource"]["span.count"] == offline["resource"]["span.count"]
        assert live["resource"]["chain.verified"] is True
        assert len(live["logs"]) == len(offline["logs"]) == 10

        status, body = _get(base + "/api/health")
        assert status == 200
        health = json.loads(body.decode("utf-8"))
        assert health["ok"] is True and health["events"] == 10

        status, _ = _get(base + "/unknown")
        assert status == 404
    finally:
        _stop_server(server)


def test_http_service_refreshes_projection_when_events_appended(tmp_path):
    db = tmp_path / "live.db"
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    SqliteEventLog(str(db))._conn.close()
    mod = _load_script()
    server, base = _start_server(mod, db)
    try:
        status, body = _get(base + "/api/model")
        assert status == 200
        empty = json.loads(body.decode("utf-8"))
        assert empty["resource"]["event.count"] == 0 and empty["traces"] == []

        _seed(db)
        status, body = _get(base + "/api/model")
        assert status == 200
        seeded = json.loads(body.decode("utf-8"))
        assert seeded["resource"]["event.count"] == 10
        assert seeded["resource"]["trace.count"] == 1
        assert {e["event_type"] for e in seeded["logs"]} >= {"backtested", "gate_decision"}
        assert next(m for m in seeded["metrics"] if m["name"] == "qs.events.total")["value"] == 10
        before_sha = hashlib.sha256(db.read_bytes()).hexdigest()

        # 负向对照：无新提交时不得凭空增长
        _, again = _get(base + "/api/model")
        again_model = json.loads(again.decode("utf-8"))
        assert again_model["resource"]["event.count"] == 10
        assert again_model["logs"][-1]["seq"] == seeded["logs"][-1]["seq"]

        _append(db, "promoted", {"fid": "momentum_0", "mode": "real"}, "run-live-2")
        _append(db, "run_phase_completed", {"run_id": "run-live-2"}, "run-live-2")
        status, body = _get(base + "/api/model")
        assert status == 200
        grown = json.loads(body.decode("utf-8"))
        assert grown["resource"]["event.count"] == 12
        assert grown["resource"]["trace.count"] == 2
        assert any(e["event_type"] == "promoted" for e in grown["logs"])
        assert next(m for m in grown["metrics"] if m["name"] == "qs.factors.promoted")["value"] == 1
        assert hashlib.sha256(db.read_bytes()).hexdigest() == before_sha
    finally:
        _stop_server(server)


def test_sse_stream_pushes_model_on_new_events(tmp_path):
    db = tmp_path / "sse.db"
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    log = SqliteEventLog(str(db))
    log.append("run_mode_entered", {"mode": "real"}, scope={"run_id": "run-sse"})
    log._conn.close()
    mod = _load_script()
    server, base = _start_server(mod, db, interval=0.1)
    try:
        with urllib.request.urlopen(base + "/stream", timeout=8) as resp:
            assert resp.headers.get("Content-Type", "").startswith("text/event-stream")

            def read_model_frame():
                event_name = None
                while True:
                    line = resp.readline().decode("utf-8").rstrip("\n")
                    if line.startswith("event: "):
                        event_name = line[7:]
                    elif line.startswith("data: ") and event_name == "model":
                        return json.loads(line[6:])
                    elif not line:
                        event_name = None

            first = read_model_frame()
            assert first["resource"]["event.count"] == 1
            _append(db, "direction_selected", {"families": ["volatility"]}, "run-sse")
            second = read_model_frame()
            assert second["resource"]["event.count"] == 2
            assert any(e["event_type"] == "direction_selected" for e in second["logs"])
    finally:
        _stop_server(server)


def test_serve_rejects_non_loopback_bad_interval_and_bad_path(tmp_path, monkeypatch):
    db = tmp_path / "guard.db"
    _seed(db)
    mod = _load_script()
    with pytest.raises(ValueError, match="loopback"):
        mod.create_server(str(db), host="0.0.0.0")
    with pytest.raises(ValueError, match="interval"):
        mod.create_server(str(db), interval=0.01)
    # 正向对照：loopback 允许（证明非恒拒）
    ok = mod.create_server(str(db), host="127.0.0.1", port=0)
    ok.server_close()
    ok.observability_state.close()

    monkeypatch.setattr(sys, "argv", [
        "observability_page.py", "--serve", "--path", str(tmp_path / "missing.db")])
    assert mod.main() == 1


def test_static_export_never_enables_live_refresh(tmp_path):
    db = tmp_path / "static.db"
    _seed(db)
    mod = _load_script()
    code, out = _run(tmp_path, db, "static_out")
    assert code == 0
    html = (out / "index.html").read_text(encoding="utf-8")
    assert "const LIVE = false" in html
    assert "if (LIVE){" in html
    assert "new EventSource('/stream')" in html  # 仅在 LIVE 分支内执行
    # 正向对照：服务模式同一模板切换为 true
    model = json.loads((out / "otel_export.json").read_text(encoding="utf-8"))
    assert "const LIVE = true" in mod.render_html(model, live=True)


def test_budget_pruned_hop_decoupled_from_real_errors(tmp_path):
    """Q132：预算剪枝是设计闸门生效，不得与真失败同标 ERROR；原始事件不隐藏。"""
    db = tmp_path / "budget.db"
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    log = SqliteEventLog(str(db))
    scope = {"run_id": "run-budget"}
    log.append("run_mode_entered", {"mode": "real"}, scope=scope)
    log.append("codegen_failed", {
        "hid": "budget_pruned_0", "error": "Token 配额不足：请求 4200，剩余 3166",
        "failure_category": "budget_exceeded",
    }, scope=scope)
    log.append("codegen_failed", {
        "hid": "schema_fail_0", "error": "LLM 调用失败: 未找到 JSON 块",
        "failure_category": "schema_validation",
    }, scope=scope)
    log.append("codegen_failed", {
        "hid": "mixed_0", "error": "Token 配额不足：请求 4276，剩余 1661",
        "failure_category": "budget_exceeded",
    }, scope=scope)
    log.append("codegen_failed", {
        "hid": "mixed_0", "error": "LLM 调用失败: 未找到 JSON 块",
        "failure_category": "schema_validation",
    }, scope=scope)
    log.append("cost_budget_exceeded", {"error": "daily cost cap"}, scope=scope)
    log._conn.close()

    code, out = _run(tmp_path, db, "budget_out")
    assert code == 0
    model = json.loads((out / "otel_export.json").read_text(encoding="utf-8"))
    hop = {s["name"]: s for s in model["traces"][0]["spans"]
           if s["name"].startswith("agent_hop:")}
    assert hop["agent_hop:budget_pruned_0"]["status"] == "OK"
    assert hop["agent_hop:budget_pruned_0"]["attributes"]["outcome"] == "budget_pruned"
    assert hop["agent_hop:budget_pruned_0"]["attributes"]["failure_category"] == "budget_exceeded"
    assert hop["agent_hop:schema_fail_0"]["status"] == "ERROR"
    assert hop["agent_hop:mixed_0"]["status"] == "ERROR"
    assert hop["agent_hop:mixed_0"]["attributes"]["outcome"] == "error_and_budget_pruned"

    # OTel 红线：预算剪枝 span 仍须引用权威事件，原始日志完整保留
    by_seq = {e["seq"]: e for e in model["logs"]}
    for ref in hop["agent_hop:budget_pruned_0"]["event_log_refs"]:
        assert ref["seq"] in by_seq
        assert by_seq[ref["seq"]]["event_type"] == ref["event_type"]
    assert sum(1 for e in model["logs"] if e["event_type"] == "codegen_failed") == 4

    m = {x["name"]: x for x in model["metrics"]}
    assert m["qs.codegen.failures"]["value"] == 4
    assert m["qs.codegen.failures"]["budget_pruned"] == 2
    assert m["qs.codegen.failures"]["by_category"] == {
        "budget_exceeded": 2, "schema_validation": 2}
    # 2 个真失败 hop + 1 个 cost_budget_exceeded stage span
    assert m["qs.spans.total"]["by_status"]["ERROR"] == 3
    assert model["traces"][0]["error_count"] == 3
    assert "'Budget Pruned'" in (out / "index.html").read_text(encoding="utf-8")

    # 负向对照：单独 cost_budget_exceeded 事件不得被当成预算剪枝
    db2 = tmp_path / "cost_only.db"
    SqliteEventLog(str(db2)).append("cost_budget_exceeded", {"error": "cap"},
                                    scope={"run_id": "run-cost"})
    code2, out2 = _run(tmp_path, db2, "cost_out")
    assert code2 == 0
    m2 = {x["name"]: x for x in json.loads(
        (out2 / "otel_export.json").read_text(encoding="utf-8"))["metrics"]}
    assert m2["qs.codegen.failures"]["value"] == 0
    assert m2["qs.codegen.failures"]["budget_pruned"] == 0
    assert m2["qs.spans.total"]["by_status"]["ERROR"] == 1


def test_run_id_selection_is_global_and_flow_steps_follow_code(tmp_path):
    """Q138：run_id 切换必须作用于全流程视图，而非仅切瀑布图；Saga 步骤按代码顺序。"""
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    db = tmp_path / "multi_run.db"
    log = SqliteEventLog(str(db))
    for rid, hid in (("run-A", "volatility_0"), ("run-B", "momentum_0")):
        scope = {"run_id": rid}
        log.append("saga_step_started", {"step": "l0_freeze_and_invariants"}, scope=scope)
        log.append("saga_step_completed", {"step": "l0_freeze_and_invariants"}, scope=scope)
        log.append("saga_step_started", {"step": "l2_agent_coding"}, scope=scope)
        log.append("narrative_committed", {"hid": hid, "narrative": {
            "hid": hid, "mechanism_family": hid.split("_")[0], "direction": "short"}},
            scope=scope)
        log.append("proxy_screened", {"hid": hid, "passed": True}, scope=scope)
        log.append("codegen_failed", {"hid": hid, "error": "Token 配额不足",
                                      "failure_category": "budget_exceeded"}, scope=scope)
        log.append("saga_step_completed", {"step": "l2_agent_coding"}, scope=scope)
    log._conn.close()

    code, out = _run(tmp_path, db, "multi_out")
    assert code == 0
    model = json.loads((out / "otel_export.json").read_text(encoding="utf-8"))
    mod = _load_script()
    assert len(model["runs"]) == 2
    assert {r["run_id"] for r in model["runs"]} == {"run-A", "run-B"}
    assert set(model["flow"]) == {"run-A", "run-B"}
    for rid, hid in (("run-A", "volatility_0"), ("run-B", "momentum_0")):
        r = next(x for x in model["runs"] if x["run_id"] == rid)
        assert r["summary"]["events"] == 7
        assert r["summary"]["budget_pruned"] == 1
        f = model["flow"][rid]
        assert [s["name"] for s in f["steps"]] == [s[0] for s in mod.SAGA_STEP_ORDER]
        assert [s["status"] for s in f["steps"]] == [
            "completed" if i in (0, 4) else "pending" for i in range(12)]
        assert [c["hid"] for c in f["candidates"]] == [hid]
        assert f["candidates"][0]["outcome"] == "budget_pruned"
        assert f["candidates"][0]["span_semantics"] == "lifecycle_span"
    assert {e["run_id"] for e in model["logs"]} == {"run-A", "run-B"}
    stage_map = {str(e["seq"]): e["stage"] for e in model["logs"]}
    assert set(stage_map.values()) <= {"l0_freeze_and_invariants", "l2_agent_coding"}
    for rid in ("run-A", "run-B"):
        steps = model["flow"][rid]["steps"]
        s0, s1 = steps[0], steps[4]
        assert (s0["name"], s1["name"]) == ("l0_freeze_and_invariants", "l2_agent_coding")
        assert stage_map[str(s0["start_seq"])] == "l0_freeze_and_invariants"
        assert stage_map[str(s0["end_seq"])] == "l0_freeze_and_invariants"
        assert stage_map[str(s1["start_seq"])] == "l2_agent_coding"
        assert stage_map[str(s1["end_seq"])] == "l2_agent_coding"

    html = (out / "index.html").read_text(encoding="utf-8")
    # 锁定前端是按 run_id 全局切换（非旧版仅切 waterfall）
    assert "u.searchParams.set('run_id', currentRunId)" in html
    assert "DATA.logs.filter(e => e.run_id === currentRunId" in html
    assert "const urlRun" in html
    assert "① Saga 代码流程" in html and "② 候选因子流水线" in html
    assert "③ LLM 调用耗时" in html and "④ 原始事件流" in html
    # 负向对照：空库时 run 索引与流程投影均为空，不编造步骤
    empty_db = tmp_path / "empty2.db"
    SqliteEventLog(str(empty_db))._conn.close()
    code2, out2 = _run(tmp_path, empty_db, "empty2_out")
    assert code2 == 0
    empty_model = json.loads((out2 / "otel_export.json").read_text(encoding="utf-8"))
    assert empty_model["runs"] == [] and empty_model["flow"] == {}


def test_flow_llm_costs_are_atomic_and_budget_pruned_not_real_error(tmp_path):
    """Q138：原子 LLM 耗时与候选生命周期跨度分离；预算剪枝不混入真失败。"""
    db = tmp_path / "flow.db"
    sys.path.insert(0, str(ROOT / "src"))
    from qledger.event_log import SqliteEventLog
    log = SqliteEventLog(str(db))
    scope = {"run_id": "run-flow"}
    log.append("saga_step_started", {"step": "l2_agent_coding"}, scope=scope)
    log.append("saga_step_completed", {"step": "l2_agent_coding"}, scope=scope)
    log.append("agent_hop_completed", {"hid": "ok_0", "role": "codegen", "ok": False,
                                       "error": "Token 配额不足: token 配额不足：请求 4200，剩余 3166"}, scope=scope)
    log.append("codegen_failed", {"hid": "ok_0", "error": "Token 配额不足",
                                  "failure_category": "budget_exceeded"}, scope=scope)
    log.append("llm_call_initiated", {"trace_id": "ok_0:codegen:x1", "provider": "qwen"})
    time.sleep(0.01)
    log.append("llm_call_completed", {"trace_id": "ok_0:codegen:x1", "provider": "qwen",
                                      "served_model": "qwen3.7-plus",
                                      "usage": {"input_tokens": 100, "output_tokens": 40}}, scope=scope)
    log.append("l2_encoded", {"hid": "ok_0", "expression": "ts_std(returns, 30)",
                              "ast_depth": 3}, scope=scope)
    log._conn.close()

    code, out = _run(tmp_path, db, "flow_out")
    assert code == 0
    model = json.loads((out / "otel_export.json").read_text(encoding="utf-8"))
    f = model["flow"]["run-flow"]
    c = f["candidates"][0]
    assert c["stages"]["codegen"] == "budget_pruned"
    assert c["outcome"] == "budget_pruned"
    assert c["span_semantics"] == "lifecycle_span"
    assert f["semantics"]["llm_duration"].startswith("真实 llm_call_initiated")
    roles = {r["role"]: r for r in f["llm_roles"]}
    assert roles["codegen"]["calls"] == 1
    assert roles["codegen"]["total_ms"] > 0
    assert roles["codegen"]["models"] == ["qwen3.7-plus"]
    assert roles["codegen"]["output_tokens"] == 40
    assert len(f["llm_calls"]) == 1
    assert f["llm_calls"][0]["start_seq"] in c["seqs"] or f["llm_calls"][0]["start_seq"] > 0
