#!/usr/bin/env python3
"""OpenTelemetry 风格只读观测页面生成器（Q129）。

设计红线（docs/storage_protocol.md §3 / src/qledger/observability/tracer.py）：
- OTel span 是 sampled、ephemeral、observability-tier 的，只引用不持有。
- 权威记录住 append-only 事件流；本脚本**只读**事件流，span 只携带
  ``event_log_refs`` 指向权威事件，审计答案始终回到事件流。
- 所有指标与耗时均来自真实事件字段，不推断、不补造；无数据时显示空态。

用法：
    python scripts/observability_page.py --path events.db --out-dir ./observability
    python scripts/observability_page.py --path events.db --serve --port 8765

离线模式输出：
    index.html      自包含离线观测页面（Trace 瀑布 / Span 详情 / Metrics / Logs）
    otel_export.json OTel 风格结构化导出，便于外部采集或二次分析

本地 HTTP 服务模式（--serve，跑期实时刷新）：
    仅绑定 loopback，只读事件流（SQLite mode=ro / JSONL 只读查询），
    通过指纹检测新事件并经 SSE (/stream) 推送投影更新，绝不写事实源。
    /            实时页面（内嵌当前投影 + EventSource 自动更新）
    /api/model   当前 OTel 投影 JSON
    /api/health  服务健康与事件数
    /stream      SSE，事件流有新提交时推送 model 帧
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import math
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SRC = Path(__file__).resolve().parent.parent / "src"
if _SRC.exists() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from qledger.event_log.chain_verifier import ChainVerifier  # noqa: E402
from qledger.event_log.event import Event  # noqa: E402

MAX_PAYLOAD_CHARS = 8000
STAGE_EVENTS = {
    "run_mode_entered", "research_mode_entered", "params_committed",
    "invariants_verified", "direction_selected", "budget_allocated",
    "ablation_done", "saga_step_completed", "saga_step_failed",
    "l7_write_cycle_completed", "l7_reflect_completed", "promoted",
    "retracted", "factor_state_transition", "run_context_closed",
    "run_phase_completed", "export_report", "effect_replayed",
    "cost_budget_exceeded", "checkpoint_created",
}
HOP_EVENTS = {
    "narrative_proposed", "narrative_committed", "narrative_gate_passed",
    "proxy_screened", "l2_encoded", "codegen_failed", "backtested",
    "gate_decision", "vag_decision", "trial_recorded", "referee_vote_cast",
    "factor_referee_rejected", "skill_graded", "shadow_started",
    "shadow_ended", "ablation_done", "promoted", "retracted",
    "factor_state_transition", "agent_hop_completed",
}
LLM_EVENTS = {"llm_call_initiated", "llm_call_completed", "llm_call_failed",
              "llm_call_retried", "llm_call_redo"}
ERROR_EVENTS = {"codegen_failed", "llm_call_failed", "saga_step_failed",
                "cost_budget_exceeded", "provider_routing_violation"}
# Q132：预算闸门按设计剪枝候选（不发 LLM 请求、不计 N、不晋升），与真失败
# 在观测语义上解耦。仅认权威事件 codegen_failed 的 failure_category 标签，
# 不改事件名、不改控制流、不隐藏原始日志（Logs 仍完整保留该事件）。
BUDGET_PRUNED_CATEGORY = "budget_exceeded"


def _is_budget_pruned(ev: Event) -> bool:
    """是否为预算闸门剪枝产生的 codegen_failed（严格按 payload 分类标签）。"""
    if ev.event_type != "codegen_failed":
        return False
    p = dict(ev.payload or {})
    return str(p.get("failure_category") or "") == BUDGET_PRUNED_CATEGORY


def load_events(path: Path, conn: Optional[sqlite3.Connection] = None) -> List[Tuple[int, Event]]:
    """按魔数只读 SQLite / JSONL 事件流，返回 (提交序号, Event) 列表。

    SQLite 必须用 `mode=ro` URI 直连，禁止实例化 `SqliteEventLog`——后者
    构造时会执行 PRAGMA journal_mode=WAL / CREATE TABLE / TRIGGER，对事实源
    产生字节级写入，违反观测层只读红线（Q129 守卫锁定）。
    可选传入长期持有的只读 `conn`（服务模式复用，避免每次关闭连接时触发
    SQLite「最后一个连接关闭」的 WAL checkpoint）。
    """
    if not path.exists():
        raise FileNotFoundError(f"事件流不存在: {path}")
    if ChainVerifier.is_sqlite(str(path)):
        sql = ("SELECT event_type, payload, timestamp, prev_hash, content_hash "
               "FROM events ORDER BY id")
        if conn is None:
            uri = "file:" + quote(path.resolve().as_posix(), safe="/:") + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True)
            try:
                rows = conn.execute(sql).fetchall()
            finally:
                conn.close()
        else:
            rows = conn.execute(sql).fetchall()
        events = [Event(event_type=r[0], payload=json.loads(r[1]),
                        timestamp=r[2], prev_hash=r[3], content_hash=r[4])
                  for r in rows]
    else:
        from qledger.event_log import EventLog
        events = EventLog(str(path)).query()
    return list(enumerate(events, start=1))


def _scope_run_id(payload: Dict[str, Any]) -> str:
    scope = payload.get("_scope") or {}
    if isinstance(scope, dict) and scope.get("run_id"):
        return str(scope["run_id"])
    rid = payload.get("run_id")
    return str(rid) if rid else "unscoped"


def _event_ref(seq: int, ev: Event) -> Dict[str, Any]:
    return {
        "seq": seq,
        "event_type": ev.event_type,
        "content_hash": (ev.content_hash or "")[:16],
        "timestamp": ev.timestamp,
    }


def _json_finite(value: Any) -> Any:
    """把 NaN / ±Inf 规范为字符串，保证输出是严格合法 JSON（浏览器可解析）。"""
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
    if isinstance(value, dict):
        return {k: _json_finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_finite(v) for v in value]
    return value


def _safe_payload(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) <= MAX_PAYLOAD_CHARS:
        return payload, False
    return {
        "_truncated": True,
        "_original_chars": len(text),
        "preview": text[:MAX_PAYLOAD_CHARS],
    }, True


def _num(value: Any, digits: int = 6) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), digits)
    return None


def _pick_attrs(payload: Dict[str, Any], keys: Tuple[str, ...]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k in keys:
        if k in payload and payload[k] is not None:
            v = payload[k]
            out[k] = v if isinstance(v, (str, int, float, bool)) else str(v)[:300]
    return out


def _hop_key(payload: Dict[str, Any]) -> Optional[str]:
    for key in ("hid", "fid", "factor_id"):
        if payload.get(key):
            return str(payload[key])
    narrative = payload.get("narrative")
    if isinstance(narrative, dict) and narrative.get("hid"):
        return str(narrative["hid"])
    return None


def _llm_role(payload: Dict[str, Any], trace_id: str) -> str:
    role = payload.get("role")
    if role:
        return str(role)
    # trace_id 形如 "<hid>:<role>:<nonce>" 或含角色关键字
    for token in ("debate_bear", "debate_bull", "codegen", "analyst", "narrator",
                  "planner", "proxy_screen", "format_normalizer", "referee"):
        if token in trace_id:
            return token
    return "unknown"


def _span_id(run_id: str, kind: str, key: str) -> str:
    import hashlib
    return hashlib.sha1(f"{run_id}|{kind}|{key}".encode("utf-8")).hexdigest()[:16]


def _make_span(run_id: str, key: str, name: str, kind: str,
               parent_span_id: Optional[str], records: List[Tuple[int, Event]],
               status: str = "OK") -> Dict[str, Any]:
    times = [ev.timestamp for _, ev in records]
    start = min(times) if times else 0.0
    end = max(times) if times else 0.0
    return {
        "trace_id": run_id,
        "span_id": _span_id(run_id, kind, key),
        "parent_span_id": parent_span_id,
        "name": name,
        "kind": kind,
        "start_time": start,
        "end_time": end,
        "duration_ms": round((end - start) * 1000.0, 3),
        "status": status,
        "attributes": {},
        "event_log_refs": [_event_ref(seq, ev) for seq, ev in records],
        "events": [
            {"name": ev.event_type, "seq": seq, "time": ev.timestamp,
             "content_hash": (ev.content_hash or "")[:16]}
            for seq, ev in records
        ],
    }


def build_otel_model(records: List[Tuple[int, Event]], source_path: str,
                     chain_check: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """把真实事件流投影为 OTel 语义模型（只引用不持有）。"""
    # 第一遍：识别真实 scope 中的 run_id、各 run 关联的 hid，以及真实 run 时间边界。
    # 归属优先级：scope > trace_id_link > run_phase_window > unscoped，
    # 每一级都在 logs[].attribution 显式留痕，绝不把投影推断伪装成事件自带 scope。
    hid_to_runs: Dict[str, set] = defaultdict(set)
    run_times: Dict[str, List[float]] = defaultdict(list)
    for _, ev in records:
        p = dict(ev.payload or {})
        rid = _scope_run_id(p)
        if rid == "unscoped":
            continue
        run_times[rid].append(ev.timestamp)
        hid = _hop_key(p)
        if hid:
            hid_to_runs[hid].add(rid)
        llm_tid = str(p.get("trace_id") or "")
        if llm_tid:
            for known_hid in hid_to_runs:
                if known_hid in llm_tid:
                    hid_to_runs[known_hid].add(rid)
    run_windows = {rid: (min(ts), max(ts)) for rid, ts in run_times.items()}

    by_run: Dict[str, List[Tuple[int, Event]]] = defaultdict(list)
    logs: List[Dict[str, Any]] = []

    for seq, ev in records:
        payload = dict(ev.payload or {})
        run_id = _scope_run_id(payload)
        attribution = "scope"
        if run_id == "unscoped":
            link_text = " ".join((str(payload.get("trace_id") or ""),
                                  _hop_key(payload) or ""))
            matched: set = set()
            if link_text.strip():
                matched = {rid for hid, rids in hid_to_runs.items()
                           if hid and hid in link_text for rid in rids}
            if len(matched) == 1:
                run_id = next(iter(matched))
                attribution = "trace_id_link"
            else:
                # 无显式锚点时，仅当时间戳唯一落入某真实 run_phase 窗口才归属；
                # 多 run 重叠或窗口外一律留 unscoped，避免猜测。
                in_window = [rid for rid, (t0, t1) in run_windows.items()
                             if t0 <= ev.timestamp <= t1]
                if len(in_window) == 1:
                    run_id = in_window[0]
                    attribution = "run_phase_window"
        by_run[run_id].append((seq, ev))
        safe, truncated = _safe_payload(payload)
        logs.append({
            "seq": seq,
            "timestamp": ev.timestamp,
            "event_type": ev.event_type,
            "run_id": run_id,
            "attribution": attribution,
            "content_hash": ev.content_hash or "",
            "truncated": truncated,
            "payload": safe,
        })

    traces: List[Dict[str, Any]] = []
    for run_id, run_records in by_run.items():
        root = _make_span(run_id, "root", "run", "INTERNAL", None, run_records)
        spans: List[Dict[str, Any]] = [root]

        # 1) agent_hop spans（按真实 hid 聚合，时间跨度来自原始事件时间戳）
        hop_records: Dict[str, List[Tuple[int, Event]]] = defaultdict(list)
        for seq, ev in run_records:
            if ev.event_type in HOP_EVENTS:
                hid = _hop_key(dict(ev.payload or {}))
                if hid:
                    hop_records[hid].append((seq, ev))
        hop_span_by_hid: Dict[str, Dict[str, Any]] = {}
        for hid, recs in hop_records.items():
            pruned_by_budget = any(_is_budget_pruned(ev) for _, ev in recs)
            real_error = any(ev.event_type in ERROR_EVENTS and not _is_budget_pruned(ev)
                             for _, ev in recs)
            span = _make_span(run_id, f"hop:{hid}", f"agent_hop:{hid}",
                              "INTERNAL", root["span_id"], recs,
                              "ERROR" if real_error else "OK")
            attrs: Dict[str, Any] = {"hid": hid}
            if pruned_by_budget:
                attrs["outcome"] = ("error_and_budget_pruned" if real_error
                                    else "budget_pruned")
            for _, ev in recs:
                p = dict(ev.payload or {})
                narrative = p.get("narrative") if isinstance(p.get("narrative"), dict) else {}
                merged = {**narrative, **p}
                attrs.update(_pick_attrs(
                    merged, ("family", "mechanism_family", "direction", "decay",
                             "expression", "ast_depth", "ic", "sharpe", "admitted",
                             "failure_stage", "failure_type", "failure_category",
                             "skill_score", "target_skill", "provenance", "mode")))
                if ev.event_type == "gate_decision" and "admitted" in p:
                    attrs["gate_admitted"] = p["admitted"]
            span["attributes"] = attrs
            spans.append(span)
            hop_span_by_hid[hid] = span

        # 2) LLM spans：由 llm_call_initiated / completed / failed 的真实时间戳配对
        initiated: Dict[str, Tuple[int, Event]] = {}
        for seq, ev in records:
            p = dict(ev.payload or {})
            if ev.event_type == "llm_call_initiated" and p.get("trace_id"):
                initiated[str(p["trace_id"])] = (seq, ev)
        llm_seen: set = set()
        for seq, ev in run_records:
            p = dict(ev.payload or {})
            if ev.event_type not in LLM_EVENTS or ev.event_type == "llm_call_initiated":
                continue
            llm_trace = str(p.get("trace_id") or "")
            pair_key = llm_trace or f"seq:{seq}"
            if pair_key in llm_seen:
                continue
            llm_seen.add(pair_key)
            pair = [initiated[llm_trace]] if llm_trace in initiated else []
            pair.append((seq, ev))
            role = _llm_role(p, llm_trace)
            is_err = ev.event_type == "llm_call_failed"
            parent = root["span_id"]
            for hid, hspan in hop_span_by_hid.items():
                if hid in llm_trace:
                    parent = hspan["span_id"]
                    break
            span = _make_span(run_id, f"llm:{pair_key}", f"llm:{role}",
                              "CLIENT", parent, pair, "ERROR" if is_err else "OK")
            usage = p.get("usage") if isinstance(p.get("usage"), dict) else {}
            attrs = _pick_attrs(p, ("provider", "served_model", "model",
                                    "cache_hit", "resp_ref", "req_ref", "error"))
            if usage:
                for k in ("input_tokens", "output_tokens", "total_tokens",
                          "reasoning_tokens"):
                    if k in usage:
                        attrs[k] = usage[k]
            span["attributes"] = attrs
            spans.append(span)

        # 3) stage spans：不属于任何 hop 的关键阶段瞬时事件
        for seq, ev in run_records:
            if ev.event_type not in STAGE_EVENTS or _hop_key(dict(ev.payload or {})):
                continue
            span = _make_span(run_id, f"stage:{seq}", f"stage:{ev.event_type}",
                              "INTERNAL", root["span_id"], [(seq, ev)],
                              "ERROR" if ev.event_type in ERROR_EVENTS else "OK")
            span["attributes"] = {
                k: str(v)[:300]
                for k, v in (dict(ev.payload or {})).items()
                if k in ("run_id", "research_mode", "window", "fingerprint",
                         "provenance", "cost_state", "observations", "error",
                         "n_evaluated", "n_admitted", "step", "stage")
                and v is not None
            }
            spans.append(span)

        # root 只保留轻量关联锚点，权威语义在 logs
        root["attributes"] = {
            "run_id": run_id,
            "event_count": len(run_records),
            "span_count": len(spans),
            "first_event_seq": run_records[0][0],
            "last_event_seq": run_records[-1][0],
        }
        spans.sort(key=lambda s: (s["start_time"], s["span_id"]))
        times = [s["start_time"] for s in spans] + [s["end_time"] for s in spans]
        traces.append({
            "trace_id": run_id,
            "run_id": run_id,
            "start_time": min(times) if times else 0.0,
            "end_time": max(times) if times else 0.0,
            "duration_ms": round((max(times) - min(times)) * 1000.0, 3) if times else 0.0,
            "span_count": len(spans),
            "error_count": sum(1 for s in spans if s["status"] == "ERROR"),
            "event_count": len(run_records),
            "spans": spans,
        })

    traces.sort(key=lambda t: t["start_time"], reverse=True)
    metrics = _build_metrics(logs, traces)
    all_spans = [s for t in traces for s in t["spans"]]
    return _json_finite({
        "schema": "qs.otel.view/v1",
        "resource": {
            "service.name": "quant-swarm",
            "service.version": _service_version(),
            "observability.tier": "ephemeral-reference-only",
            "authority": "append-only event_log (OTel 只引用不持有)",
            "source.path": source_path,
            "event.count": len(records),
            "trace.count": len(traces),
            "span.count": len(all_spans),
            "chain.verified": chain_check["verified"] if chain_check else None,
            "chain.events": chain_check["events"] if chain_check else None,
            "chain.errors": chain_check["errors"] if chain_check else None,
            "attribution.counts": dict(Counter(e["attribution"] for e in logs)),
        },
        "traces": traces,
        "metrics": metrics,
        "logs": logs,
    })


def _service_version() -> str:
    p = Path(__file__).resolve().parent.parent / "pyproject.toml"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.startswith("version = "):
                return line.split("=", 1)[1].strip().strip('"')
    return "unknown"


def _build_metrics(logs: List[Dict[str, Any]],
                   traces: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """每个指标都来自真实事件字段；无事件则计数为 0，不补造。"""
    by_type = Counter(e["event_type"] for e in logs)
    trials = [e["payload"] for e in logs if e["event_type"] == "trial_recorded"
              and isinstance(e["payload"], dict)]
    gates = [e["payload"] for e in logs if e["event_type"] == "gate_decision"
             and isinstance(e["payload"], dict)]
    backs = [e["payload"] for e in logs if e["event_type"] == "backtested"
             and isinstance(e["payload"], dict)]
    llm = [e["payload"] for e in logs if e["event_type"] == "llm_call_completed"
           and isinstance(e["payload"], dict)]
    grades = [e["payload"] for e in logs if e["event_type"] == "skill_graded"
              and isinstance(e["payload"], dict)]
    proposals = [e for e in logs if "proposal" in e["event_type"]
                 and e["event_type"].endswith("_proposed")]
    codegen_failed = [e["payload"] for e in logs
                      if e["event_type"] == "codegen_failed"
                      and isinstance(e["payload"], dict)]

    def dist(items: List[Dict[str, Any]], key: str) -> Dict[str, int]:
        return dict(Counter(str(i.get(key, "unknown")) for i in items))

    return [
        {"name": "qs.events.total", "unit": "1", "value": len(logs),
         "description": "权威事件流中的事件总数", "by_type": dict(by_type.most_common())},
        {"name": "qs.traces.total", "unit": "1", "value": len(traces),
         "description": "按 run_id 聚合的 trace 数"},
        {"name": "qs.spans.total", "unit": "1",
         "value": sum(t["span_count"] for t in traces),
         "description": "OTel 引用型 span 总数",
         "by_status": dict(Counter(
             s["status"] for t in traces for s in t["spans"]))},
        {"name": "qs.codegen.failures", "unit": "1",
         "value": by_type.get("codegen_failed", 0),
         "description": "CODEGEN_FAILED 失败桶按 failure_category 细分（预算剪枝与真失败解耦）",
         "by_category": dist(codegen_failed, "failure_category"),
         "budget_pruned": sum(1 for p in codegen_failed
                              if p.get("failure_category") == BUDGET_PRUNED_CATEGORY)},
        {"name": "qs.trials.total", "unit": "1", "value": len(trials),
         "description": "试验记录总数",
         "by_mode": dist(trials, "mode"),
         "by_screening_level": dist(trials, "screening_level"),
         "counted_in_n": sum(1 for t in trials if t.get("counted_in_n") is True)},
        {"name": "qs.llm.calls", "unit": "1", "value": len(llm),
         "description": "真实 LLM 完成调用数",
         "by_provider": dist(llm, "provider"),
         "cache_hits": sum(1 for p in llm if p.get("cache_hit") is True)},
        {"name": "qs.factors.backtested", "unit": "1", "value": len(backs),
         "description": "完成回测求值的候选数"},
        {"name": "qs.gate.decisions", "unit": "1", "value": len(gates),
         "description": "VAG 门控裁决数",
         "admitted": sum(1 for g in gates if g.get("admitted") is True),
         "by_failure_stage": dist(gates, "failure_stage")},
        {"name": "qs.factors.promoted", "unit": "1",
         "value": by_type.get("promoted", 0),
         "description": "晋升事件数（唯一晋升事实来源）"},
        {"name": "qs.skill.graded", "unit": "1", "value": len(grades),
         "description": "L7 评分记录数"},
        {"name": "qs.l7.proposals", "unit": "1", "value": len(proposals),
         "description": "学习提案事件数",
         "by_type": dict(Counter(e["event_type"] for e in proposals))},
    ]


def render_html(model: Dict[str, Any], live: bool = False) -> str:
    """生成页面；内嵌 JSON 对 </ 做转义防止提前闭合 script。

    离线模式（默认）完全自包含、无网络请求；live=True 供本地 HTTP 服务
    在同一 script 块内启用 SSE 自动刷新，不新增外部脚本或样式链接。
    """
    embedded = json.dumps(model, ensure_ascii=False, allow_nan=False,
                          default=str).replace("</", "<\\/")
    return (_HTML_TEMPLATE
            .replace("__OTEL_DATA__", embedded)
            .replace("__LIVE_MODE__", "true" if live else "false"))


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>quant-swarm · OpenTelemetry 风格观测台</title>
<style>
:root{
  --bg:#0b1020; --panel:#121a2e; --panel2:#18233c; --line:#263450;
  --txt:#e6ecf8; --muted:#93a4c4; --accent:#5b8cff; --otel:#425cc7;
  --ok:#2dd4bf; --err:#f87171; --warn:#fbbf24; --mono:ui-monospace,SFMono-Regular,Consolas,monospace;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);font:13px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif}
header{padding:16px 22px;background:linear-gradient(90deg,#131d38,#0f172b);border-bottom:1px solid var(--line);display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between}
header h1{margin:0;font-size:18px;letter-spacing:.3px}
header h1 span{color:var(--accent)}
.meta{color:var(--muted);font-family:var(--mono);font-size:11px}
.banner{padding:9px 22px;background:#152440;border-bottom:1px solid var(--line);color:#bcd0f5;font-size:12px}
.banner b{color:var(--warn)}
main{padding:18px 22px 40px;max-width:1680px;margin:0 auto}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:18px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.kpi .label{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.6px}
.kpi .value{font-size:24px;font-weight:600;margin-top:3px;font-family:var(--mono)}
.kpi.ok .value{color:var(--ok)} .kpi.err .value{color:var(--err)} .kpi.warn .value{color:var(--warn)}
section{background:var(--panel);border:1px solid var(--line);border-radius:8px;margin-bottom:16px;overflow:hidden}
.sec-head{padding:11px 16px;background:var(--panel2);border-bottom:1px solid var(--line);display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between}
.sec-head h2{margin:0;font-size:14px;font-weight:600}
select,input[type=text],button{background:#0d1529;color:var(--txt);border:1px solid var(--line);border-radius:5px;padding:5px 9px;font:12px var(--mono)}
button{cursor:pointer} button:hover{border-color:var(--accent);color:var(--accent)}
.sel-wrap{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.pad{padding:14px 16px}
.muted{color:var(--muted)}
.mono{font-family:var(--mono)}
table{width:100%;border-collapse:collapse;font-size:12px}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;background:#101830;position:sticky;top:0}
tr:hover td{background:#1a2642}
.scroll{max-height:480px;overflow:auto}
.wf-row{display:grid;grid-template-columns:280px 1fr 90px;gap:10px;align-items:center;padding:5px 12px;border-bottom:1px solid #1d2942;cursor:pointer;font-size:12px}
.wf-row:hover{background:#1a2642} .wf-row.active{background:#233763}
.wf-name{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-family:var(--mono)}
.wf-track{position:relative;height:15px;background:#0d1529;border-radius:3px}
.wf-bar{position:absolute;top:2px;height:11px;min-width:3px;border-radius:2px;background:var(--otel)}
.wf-bar.ERROR{background:var(--err)} .wf-bar.CLIENT{background:#38bdf8} .wf-bar.root{background:#a78bfa}
.wf-dur{text-align:right;font-family:var(--mono);color:var(--muted)}
.pill{display:inline-block;padding:1px 7px;border-radius:10px;font-size:10px;font-family:var(--mono);border:1px solid var(--line)}
.pill.OK{color:var(--ok);border-color:#1d6f68} .pill.ERROR{color:var(--err);border-color:#8c3535}
.detail{background:#0e162b;border-top:1px solid var(--line);padding:12px 16px}
.detail h3{margin:0 0 8px;font-size:13px;color:var(--accent)}
.kv{display:grid;grid-template-columns:180px 1fr;gap:4px 12px;font-family:var(--mono);font-size:11px}
.kv .k{color:var(--muted);word-break:break-all} .kv .v{word-break:break-all}
.metric-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:10px}
.metric{background:#0e162b;border:1px solid var(--line);border-radius:6px;padding:10px 12px}
.metric .m-name{font-family:var(--mono);color:var(--accent);font-size:12px}
.metric .m-val{font-family:var(--mono);font-size:20px;font-weight:600;margin:3px 0}
.metric .m-desc{color:var(--muted);font-size:11px}
.bar-row{display:grid;grid-template-columns:150px 1fr 45px;gap:6px;align-items:center;font-size:11px;margin-top:3px}
.bar-bg{background:#1b2742;height:7px;border-radius:3px;overflow:hidden}
.bar-fg{height:100%;background:var(--accent)}
pre{background:#090e1c;border:1px solid var(--line);border-radius:5px;padding:10px;overflow:auto;max-height:360px;font:11px/1.45 var(--mono);white-space:pre-wrap;word-break:break-all}
.logrow{cursor:pointer}
.ref-link{color:var(--accent);cursor:pointer;text-decoration:underline}
.empty{padding:22px;text-align:center;color:var(--muted)}
</style>
</head>
<body>
<header>
  <h1><span>OTel</span> 风格观测台 · quant-swarm</h1>
  <div class="meta" id="resourceMeta"></div>
  <div class="sel-wrap" id="liveBar" style="display:none">
    <span class="pill" id="liveStatus">连接中…</span>
    <button id="pauseBtn" type="button">暂停</button>
  </div>
</header>
<div class="banner">
  <b>OTel 只引用不持有</b>：span / metrics 是 sampled、ephemeral 的观测投影；
  权威记录住 append-only 事件流，点击任意 <span class="mono">event_log_ref</span> 可回到原始事件。
  本页只读，不写入事件库。事件归属 <span class="mono">attribution</span>：
  <span class="mono">scope</span>=事件自带 run_id、
  <span class="mono">trace_id_link</span>=经真实 trace_id/hid 锚点关联、
  <span class="mono">run_phase_window</span>=唯一落入真实 run 时间窗（均可在 Logs 详情核验）。
</div>
<main>
  <div class="kpis" id="kpis"></div>

  <section>
    <div class="sec-head">
      <h2>Trace 瀑布图（按 run_id）</h2>
      <div class="sel-wrap">
        <label class="muted" for="traceSelect">Trace</label>
        <select id="traceSelect"></select>
        <span class="meta" id="traceMeta"></span>
      </div>
    </div>
    <div id="waterfall"></div>
    <div class="detail" id="spanDetail"><span class="muted">点击任一 span 查看关联属性与 event_log_ref。</span></div>
  </section>

  <section>
    <div class="sec-head"><h2>Metrics（OTel 风格计量 · 全部来自真实事件字段）</h2></div>
    <div class="pad"><div class="metric-grid" id="metrics"></div></div>
  </section>

  <section>
    <div class="sec-head">
      <h2>Logs / Events（权威事件流只读视图）</h2>
      <div class="sel-wrap">
        <input type="text" id="logFilter" placeholder="按关键字 / hid / seq 过滤" style="width:260px">
        <select id="logType"></select>
        <span class="meta" id="logCount"></span>
      </div>
    </div>
    <div class="scroll"><table><thead><tr>
      <th style="width:60px">seq</th><th style="width:170px">时间</th>
      <th style="width:210px">event_type</th><th>payload 摘要 / 全文</th>
    </tr></thead><tbody id="logs"></tbody></table></div>
  </section>
</main>
<script id="otel-data" type="application/json">__OTEL_DATA__</script>
<script>
let DATA = JSON.parse(document.getElementById('otel-data').textContent);
const LIVE = __LIVE_MODE__;
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtMs = ms => ms < 1000 ? ms.toFixed(1) + ' ms' : (ms/1000).toFixed(2) + ' s';
const fmtTime = t => t ? new Date(t * 1000).toLocaleString('zh-CN', {hour12:false}) : '-';
const $ = id => document.getElementById(id);
let currentTrace = 0, currentTraceId = null, currentSpan = null, currentSpanId = null;
const expandedSeqs = new Set();

function renderResourceMeta(){
  $('resourceMeta').textContent = [
    'service=' + DATA.resource['service.name'],
    'version=' + DATA.resource['service.version'],
    'events=' + DATA.resource['event.count'],
    'traces=' + DATA.resource['trace.count'],
    'spans=' + DATA.resource['span.count'],
    'chain=' + (DATA.resource['chain.verified'] === true ? 'OK' : (DATA.resource['chain.verified'] === false ? 'BROKEN' : '未校验')),
    'source=' + DATA.resource['source.path']
  ].join('  |  ');
}

function renderKpis(){
  const mOf = n => DATA.metrics.find(m => m.name === n) || {value:0};
  const kpis = [
    ['Traces', DATA.resource['trace.count'], ''],
    ['Spans', DATA.resource['span.count'], ''],
    ['Events', DATA.resource['event.count'], ''],
    ['ERROR Spans', (mOf('qs.spans.total').by_status || {}).ERROR || 0, 'err'],
    ['Budget Pruned', mOf('qs.codegen.failures').budget_pruned || 0, 'warn'],
    ['Backtested', mOf('qs.factors.backtested').value, ''],
    ['Promoted', mOf('qs.factors.promoted').value, 'ok'],
    ['L7 Proposals', mOf('qs.l7.proposals').value, 'warn'],
    ['Chain', DATA.resource['chain.verified'] === true ? 'OK' : (DATA.resource['chain.verified'] === false ? 'BROKEN' : 'N/A'),
     DATA.resource['chain.verified'] === false ? 'err' : 'ok']
  ];
  $('kpis').innerHTML = kpis.map(([l,v,c]) =>
    `<div class="kpi ${c}"><div class="label">${esc(l)}</div><div class="value">${esc(v)}</div></div>`).join('');
}

function renderTraces(){
  const sel = $('traceSelect');
  sel.innerHTML = DATA.traces.map((t,i) =>
    `<option value="${i}">${esc(t.run_id)} · ${t.event_count} events · ${t.span_count} spans</option>`).join('')
    || '<option value="0">（无事件）</option>';
  const restored = currentTraceId ? DATA.traces.findIndex(t => t.run_id === currentTraceId) : -1;
  currentTrace = restored >= 0 ? restored : 0;
  currentTraceId = DATA.traces.length ? DATA.traces[currentTrace].run_id : null;
  sel.value = String(currentTrace);
  sel.onchange = () => { currentTrace = +sel.value; currentTraceId = DATA.traces.length ? DATA.traces[currentTrace].run_id : null; currentSpan = null; currentSpanId = null; renderWaterfall(); };
  if (DATA.traces.length){
    const t = DATA.traces[currentTrace] || DATA.traces[0];
    $('traceMeta').textContent = `span=${t.span_count} error=${t.error_count} duration=${fmtMs(t.duration_ms)}`;
  } else $('traceMeta').textContent = '';
}

function renderWaterfall(){
  const t = DATA.traces[currentTrace];
  const box = $('waterfall');
  if (!t || !t.spans.length){ box.innerHTML = '<div class="empty">暂无 trace / span 数据</div>'; return; }
  const idMap = new Map(t.spans.map(s => [s.span_id, s]));
  const depthOf = s => { let d=0, p=s.parent_span_id, guard=0;
    while(p && idMap.has(p) && guard++ < 20){ d++; p = idMap.get(p).parent_span_id; } return d; };
  const t0 = t.start_time, total = Math.max((t.end_time - t0) * 1000, 1e-6);
  const rows = t.spans.map(s => {
    const left = Math.max(0, Math.min(100, ((s.start_time - t0) * 1000) / total * 100));
    const width = Math.max(0.4, Math.min(100 - left, (s.duration_ms / total) * 100));
    const d = depthOf(s);
    return `<div class="wf-row" data-sid="${esc(s.span_id)}">
      <div class="wf-name" style="padding-left:${d*14}px" title="${esc(s.name)}">${esc(s.name)}</div>
      <div class="wf-track"><div class="wf-bar ${esc(s.status)} ${s.kind==='INTERNAL'&&d===0?'root':''}"
        style="left:${left.toFixed(2)}%;width:${width.toFixed(2)}%"></div></div>
      <div class="wf-dur">${esc(fmtMs(s.duration_ms))}</div>
    </div>`;
  }).join('');
  box.innerHTML = rows;
  currentSpan = currentSpanId ? t.spans.find(s => s.span_id === currentSpanId) || null : null;
  box.querySelectorAll('.wf-row').forEach(el => {
    if (currentSpan && el.dataset.sid === currentSpan.span_id) el.classList.add('active');
    el.onclick = () => {
      currentSpan = t.spans.find(s => s.span_id === el.dataset.sid);
      currentSpanId = currentSpan ? currentSpan.span_id : null;
      renderSpanDetail();
      box.querySelectorAll('.wf-row').forEach(r => r.classList.remove('active'));
      el.classList.add('active');
    };
  });
  renderSpanDetail();
}

function renderSpanDetail(){
  const s = currentSpan;
  if (!s){ $('spanDetail').innerHTML = '<span class="muted">点击任一 span 查看关联属性与 event_log_ref。</span>'; return; }
  const attrs = Object.entries(s.attributes || {}).map(([k,v]) =>
    `<div class="k">${esc(k)}</div><div class="v">${esc(v)}</div>`).join('');
  const refs = (s.event_log_refs || []).map(r =>
    `<span class="pill">#${r.seq} ${esc(r.event_type)} <span class="ref-link" data-seq="${r.seq}">${esc(r.content_hash)}</span></span> `).join(' ');
  $('spanDetail').innerHTML = `
    <h3>${esc(s.name)} <span class="pill ${esc(s.status)}">${esc(s.status)}</span>
      <span class="pill">${esc(s.kind)}</span></h3>
    <div class="kv"><div class="k">trace_id / span_id</div><div class="v">${esc(s.trace_id)} / ${esc(s.span_id)}</div>
      <div class="k">start → end</div><div class="v">${esc(fmtTime(s.start_time))} → ${esc(fmtTime(s.end_time))} (${esc(fmtMs(s.duration_ms))})</div></div>
    <div style="margin:10px 0 6px;color:#93a4c4">attributes（关联锚点，非权威存储）</div>
    <div class="kv">${attrs || '<div class="muted">（无）</div>'}</div>
    <div style="margin:10px 0 6px;color:#93a4c4">event_log_refs（权威事件引用）</div>
    <div>${refs || '<span class="muted">（无）</span>'}</div>`;
  $('spanDetail').querySelectorAll('.ref-link').forEach(el => el.onclick = () => {
    $('logFilter').value = '#' + el.dataset.seq + ' ';
    $('logType').value = '';
    renderLogs();
    $('logs').scrollIntoView({behavior:'smooth', block:'nearest'});
  });
}

function renderMetrics(){
  $('metrics').innerHTML = DATA.metrics.map(m => {
    const parts = [];
    for (const [k,v] of Object.entries(m)){
      if (!['name','unit','value','description'].includes(k) && v && typeof v === 'object'){
        const entries = Object.entries(v).sort((a,b)=>b[1]-a[1]).slice(0,10);
        const max = Math.max(1, ...entries.map(e=>e[1]));
        parts.push(`<div style="margin-top:8px;color:#93a4c4">${esc(k)}</div>` +
          entries.map(([ek,ev]) => `<div class="bar-row"><span class="mono" title="${esc(ek)}">${esc(ek).slice(0,24)}</span>
            <div class="bar-bg"><div class="bar-fg" style="width:${(ev/max*100).toFixed(1)}%"></div></div>
            <span class="mono">${esc(ev)}</span></div>`).join(''));
      }
    }
    return `<div class="metric"><div class="m-name">${esc(m.name)}</div>
      <div class="m-val">${esc(m.value)} <span class="muted" style="font-size:11px">${esc(m.unit)}</span></div>
      <div class="m-desc">${esc(m.description)}</div>${parts.join('')}</div>`;
  }).join('');
}

function renderLogs(){
  const q = ($('logFilter').value || '').trim().toLowerCase();
  const tp = $('logType').value;
  const rows = DATA.logs.filter(e => (!tp || e.event_type === tp) &&
    (!q || String(e.seq).includes(q) || e.event_type.toLowerCase().includes(q) ||
      JSON.stringify(e.payload).toLowerCase().includes(q)));
  $('logCount').textContent = `显示 ${rows.length} / ${DATA.logs.length} 条`;
  const max = 300;
  $('logs').innerHTML = (rows.length ? rows.slice(0,max).map(e => {
    const brief = JSON.stringify(e.payload);
    return `<tr class="logrow" data-seq="${e.seq}"><td class="mono">#${e.seq}</td>
      <td class="mono">${esc(fmtTime(e.timestamp))}</td>
      <td class="mono">${esc(e.event_type)}</td>
      <td class="mono muted">${esc(brief.length > 220 ? brief.slice(0,220)+' …' : brief)}</td></tr>`;
  }).join('') : '<tr><td colspan="4" class="empty">无匹配事件</td></tr>') +
    (rows.length > max ? `<tr><td colspan="4" class="empty">仅渲染前 ${max} 条，请用过滤缩小范围</td></tr>` : '');
  $('logs').querySelectorAll('.logrow').forEach(el => {
    const seq = +el.dataset.seq;
    el.onclick = () => {
      const e = DATA.logs.find(x => x.seq === seq);
      if (!e) return;
      const next = el.nextElementSibling;
      if (next && next.classList.contains('detail-row')){ next.remove(); expandedSeqs.delete(seq); return; }
      expandedSeqs.add(seq);
      appendLogDetail(el, e);
    };
    if (expandedSeqs.has(seq)){
      const e = DATA.logs.find(x => x.seq === seq);
      if (e) appendLogDetail(el, e);
    }
  });
}

function appendLogDetail(el, e){
  const tr = document.createElement('tr'); tr.className = 'detail-row';
  tr.innerHTML = `<td colspan="4"><div class="detail"><h3>#${e.seq} ${esc(e.event_type)}
    <span class="pill">run=${esc(e.run_id)}</span></h3>
    <div class="kv"><div class="k">content_hash</div><div class="v">${esc(e.content_hash)}</div>
      <div class="k">run_id / attribution</div><div class="v">${esc(e.run_id)} / ${esc(e.attribution || 'scope')}</div></div>
    <pre>${esc(JSON.stringify(e.payload, null, 2))}</pre></div></td>`;
  el.after(tr);
}

function renderTypeOptions(){
  const prev = $('logType').value;
  $('logType').innerHTML = '<option value="">全部类型</option>' +
    [...new Set(DATA.logs.map(e => e.event_type))].sort().map(t => `<option value="${esc(t)}">${esc(t)}</option>`).join('');
  if ([...$('logType').options].some(o => o.value === prev)) $('logType').value = prev;
}

function renderAll(){
  renderResourceMeta(); renderKpis(); renderTraces(); renderWaterfall();
  renderMetrics(); renderTypeOptions(); renderLogs();
}

renderTypeOptions();
$('logFilter').oninput = renderLogs;
$('logType').onchange = renderLogs;
renderAll();

if (LIVE){
  $('liveBar').style.display = 'flex';
  let es = null, poll = null, paused = false;
  const modelSig = m => [m.resource['event.count'], m.resource['trace.count'],
                         m.resource['span.count'], m.resource['chain.verified']].join('|');
  let lastSig = modelSig(DATA);
  function setLiveStatus(text, cls){
    const el = $('liveStatus');
    el.textContent = text;
    el.className = 'pill ' + (cls || 'OK');
  }
  function applyModel(next){
    const sig = modelSig(next);
    if (sig === lastSig) return;
    lastSig = sig;
    DATA = next;
    renderAll();
  }
  function disconnect(){
    if (es){ es.close(); es = null; }
    if (poll){ clearInterval(poll); poll = null; }
  }
  function connect(){
    if (paused) return;
    if (typeof EventSource === 'undefined'){
      setLiveStatus('轮询中…', 'OK');
      poll = setInterval(async () => {
        try {
          const r = await fetch('/api/model', {cache:'no-store'});
          if (r.ok) applyModel(await r.json());
        } catch(e){ setLiveStatus('重连中…', 'ERROR'); }
      }, 1500);
      return;
    }
    es = new EventSource('/stream');
    es.onopen = () => setLiveStatus('实时已连接 · events=' + DATA.resource['event.count'], 'OK');
    es.addEventListener('model', ev => {
      try {
        const next = JSON.parse(ev.data);
        applyModel(next);
        setLiveStatus('实时已连接 · events=' + DATA.resource['event.count'] +
          ' · ' + new Date().toLocaleTimeString('zh-CN', {hour12:false}), 'OK');
      } catch(e){ setLiveStatus('数据解析失败', 'ERROR'); }
    });
    es.onerror = () => setLiveStatus('重连中…', 'ERROR');
  }
  $('pauseBtn').onclick = () => {
    paused = !paused;
    $('pauseBtn').textContent = paused ? '继续' : '暂停';
    if (paused){ disconnect(); setLiveStatus('已暂停 · events=' + DATA.resource['event.count']); }
    else connect();
  };
  connect();
}
</script>
</body>
</html>
"""


def _chain_check(records: List[Tuple[int, Event]], is_sqlite: bool) -> Dict[str, Any]:
    """复用事实源同一套验链算法，不打开写连接。"""
    try:
        from qledger.event_log.sqlite_event_log import _verify_chain_no_timestamp
        events = [ev for _, ev in records]
        errors = (_verify_chain_no_timestamp(events) if is_sqlite
                  else ChainVerifier.verify(events))
        return {"verified": not errors, "events": len(events), "errors": errors[:10]}
    except Exception as e:  # 快照/损坏库不应使页面生成崩溃，显式标未通过
        return {"verified": False, "events": 0, "errors": [str(e)[:300]]}


class ObservabilityState:
    """只读事件流的实时投影缓存：仅指纹变化才从权威事件流重建模型。

    指纹读取同样走 SQLite `mode=ro` 或 stat()，不实例化写句柄。
    SQLite WAL 模式下新事件可能只落 `-wal` 而不改主库 mtime，因此同时
    读取 `COUNT(*)/MAX(id)` 与 `-wal` 文件元信息，保证跑期不漏新提交。
    """

    def __init__(self, path: Path, verify: bool = True):
        if not path.exists():
            raise FileNotFoundError(f"事件流不存在: {path}")
        self.path = path
        self.verify = verify
        self.is_sqlite = ChainVerifier.is_sqlite(str(path))
        self._lock = threading.Lock()
        self._fingerprint: Optional[Tuple[Any, ...]] = None
        self._model: Optional[Dict[str, Any]] = None
        # 服务期持有唯一只读连接：连续读能看见 WAL 中新提交，同时避免每次
        # 开/关连接触发 SQLite「最后一个连接关闭」checkpoint 改写事实源字节。
        self._ro_conn: Optional[sqlite3.Connection] = None
        if self.is_sqlite:
            uri = "file:" + quote(path.resolve().as_posix(), safe="/:") + "?mode=ro"
            # 服务线程与创建线程不同，且所有访问由 self._lock 串行化
            self._ro_conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
            self._ro_conn.execute("PRAGMA query_only = ON")

    def close(self) -> None:
        with self._lock:
            if self._ro_conn is not None:
                self._ro_conn.close()
                self._ro_conn = None

    def _current_fingerprint(self) -> Tuple[Any, ...]:
        if self.is_sqlite:
            assert self._ro_conn is not None
            row = self._ro_conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(id), 0) FROM events").fetchone()
            wal = self.path.with_name(self.path.name + "-wal")
            try:
                wst = wal.stat()
                wal_sig = (wst.st_size, wst.st_mtime_ns)
            except FileNotFoundError:
                wal_sig = (0, 0)
            return (int(row[0]), int(row[1]), wal_sig)
        st = self.path.stat()
        return (st.st_size, st.st_mtime_ns)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            try:
                fp = self._current_fingerprint()
            except (sqlite3.Error, OSError) as e:
                return {"error": f"事件流暂不可读: {e}"}
            if fp == self._fingerprint and self._model is not None:
                return self._model
            try:
                records = load_events(self.path, conn=self._ro_conn)
                check = (_chain_check(records, self.is_sqlite)
                         if self.verify else None)
                model = build_otel_model(records, str(self.path), check)
            except (sqlite3.Error, OSError, ValueError, json.JSONDecodeError) as e:
                return {"error": f"事件流读取失败: {e}"}
            self._fingerprint = fp
            self._model = model
            return model


class ObservabilityHandler(BaseHTTPRequestHandler):
    """本地只读观测 HTTP 处理器（由 create_server 绑定 state/interval）。"""

    state: ObservabilityState
    interval: float = 1.0

    def log_message(self, format: str, *args: Any) -> None:
        return  # 保持控制台整洁；错误通过 HTTP 状态码体现

    def _send(self, code: int, body: str, content_type: str,
              extra_headers: Optional[Dict[str, str]] = None) -> None:
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code: int, obj: Dict[str, Any]) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False, allow_nan=False,
                                    default=str), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        route = urlsplit(self.path).path
        if route in ("/", "/index.html"):
            model = self.state.snapshot()
            if "error" in model:
                self._json(503, model)
            else:
                self._send(200, render_html(model, live=True),
                           "text/html; charset=utf-8")
        elif route == "/api/model":
            model = self.state.snapshot()
            self._json(503 if "error" in model else 200, model)
        elif route == "/api/health":
            model = self.state.snapshot()
            self._json(200, {
                "ok": "error" not in model,
                "path": str(self.state.path),
                "events": model.get("resource", {}).get("event.count"),
                "error": model.get("error"),
            })
        elif route == "/stream":
            self._stream()
        else:
            self._json(404, {"error": f"未知路径: {route}"})

    def _stream(self) -> None:
        """SSE：每次事件流指纹变化推送完整 OTel 投影；空闲发注释心跳。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        last_sig: Optional[Tuple[Any, ...]] = None
        idle = 0.0
        try:
            while True:
                model = self.state.snapshot()
                if "error" in model:
                    frame = json.dumps(model, ensure_ascii=False, default=str)
                    self.wfile.write(f"event: error\ndata: {frame}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    return
                sig = (model["resource"]["event.count"],
                       model["resource"]["span.count"],
                       model["resource"]["chain.verified"])
                if sig != last_sig:
                    last_sig = sig
                    idle = 0.0
                    frame = json.dumps(model, ensure_ascii=False,
                                       allow_nan=False, default=str)
                    self.wfile.write((
                        f"event: model\nid: {model['resource']['event.count']}\n"
                        f"data: {frame}\n\n").encode("utf-8"))
                    self.wfile.flush()
                else:
                    idle += self.interval
                    if idle >= 15.0:
                        idle = 0.0
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                deadline = time.monotonic() + self.interval
                while time.monotonic() < deadline:
                    time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


def _validate_host(host: str) -> str:
    """本地只读服务禁止绑定非 loopback 地址。"""
    if host.lower() == "localhost":
        return "127.0.0.1"
    try:
        addr = ipaddress.ip_address(host)
    except ValueError as e:
        raise ValueError(f"无效监听地址: {host}") from e
    if not addr.is_loopback:
        raise ValueError(f"本地观测服务只允许 loopback 地址，拒绝: {host}")
    return str(addr)


def create_server(path: str, host: str = "127.0.0.1", port: int = 8765,
                  interval: float = 1.0, verify: bool = True) -> ThreadingHTTPServer:
    """创建只读观测 HTTP 服务实例（不阻塞，供测试或嵌入调用）。"""
    bind = _validate_host(host)
    if interval < 0.1:
        raise ValueError("--interval 不得小于 0.1 秒")
    state = ObservabilityState(Path(path), verify=verify)
    handler = type("BoundObservabilityHandler", (ObservabilityHandler,),
                   {"state": state, "interval": float(interval)})
    if ":" in bind:
        import socket
        class _IPv6Server(ThreadingHTTPServer):
            address_family = socket.AF_INET6
        cls: type[ThreadingHTTPServer] = _IPv6Server
    else:
        cls = ThreadingHTTPServer
    server = cls((bind, int(port)), handler)
    server.daemon_threads = True
    server.observability_state = state  # type: ignore[attr-defined]
    return server


def serve(path: str, host: str, port: int, interval: float,
          verify: bool = True) -> int:
    server = create_server(path, host, port, interval, verify)
    bound_host, bound_port = server.server_address[:2]
    print(f"[OK] 本地观测服务已启动: http://{bound_host}:{bound_port}/")
    print(f"[INFO] 只读事件流: {path} | 刷新间隔: {interval}s | Ctrl+C 退出")
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        server.observability_state.close()  # type: ignore[attr-defined]
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 OpenTelemetry 风格只读观测页面")
    ap.add_argument("--path", default="events.db", help="SQLite / JSONL 事件流路径")
    ap.add_argument("--out-dir", default="observability", help="离线输出目录")
    ap.add_argument("--no-verify", action="store_true", help="跳过链完整性校验")
    ap.add_argument("--serve", action="store_true",
                    help="启动本地 HTTP 服务模式（仅 loopback，跑期实时刷新）")
    ap.add_argument("--host", default="127.0.0.1",
                    help="服务监听地址，仅允许 loopback（默认 127.0.0.1）")
    ap.add_argument("--port", type=int, default=8765, help="服务监听端口（默认 8765）")
    ap.add_argument("--interval", type=float, default=1.0,
                    help="事件流检查间隔秒（默认 1.0，下限 0.1）")
    args = ap.parse_args()

    src = Path(args.path)
    if not src.exists():
        print(f"[ERROR] 事件流不存在: {src}", file=sys.stderr)
        return 1
    if args.serve:
        try:
            return serve(str(src), args.host, args.port, args.interval,
                         verify=not args.no_verify)
        except (FileNotFoundError, ValueError, OSError) as e:
            print(f"[ERROR] {e}", file=sys.stderr)
            return 1

    try:
        records = load_events(src)
    except (FileNotFoundError, ValueError) as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        return 1

    check = None if args.no_verify else _chain_check(
        records, ChainVerifier.is_sqlite(str(src)))
    model = build_otel_model(records, str(src), check)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    html_path = out / "index.html"
    json_path = out / "otel_export.json"
    html_path.write_text(render_html(model), encoding="utf-8")
    json_path.write_text(json.dumps(model, ensure_ascii=False, allow_nan=False,
                                    indent=2, default=str), encoding="utf-8")
    chain_txt = "未校验" if check is None else ("OK" if check["verified"] else f"BROKEN({len(check['errors'])})")
    print(f"[OK] OTel 观测页已生成: {html_path}")
    print(f"[OK] OTel 结构化导出: {json_path}")
    print(f"[INFO] events={len(records)} traces={model['resource']['trace.count']} "
          f"spans={model['resource']['span.count']} chain={chain_txt}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
