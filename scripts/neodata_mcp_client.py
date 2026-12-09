"""Direct MCP client for the connected NeoData connector (local proxy).

Calls mcp__neodata__capital_flow via the session's connector proxy and writes the
structured result JSON (with a top-level "result" array) to a local file, so large
responses never enter the assistant context.

Usage:
  python scripts/neodata_mcp_client.py --codes "002617.SZ,..." --start 20190701 \
      --end 20191117 --out D:/quant_data/raw/neodata_flow/tmp/x.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path


def proxy_config() -> tuple[str, dict[str, str]]:
    raw = os.environ.get("CODEBUDDY_MCP_CONFIG", "")
    if not raw:
        sys.exit("CODEBUDDY_MCP_CONFIG missing")
    cfg = json.loads(raw)
    node = cfg["mcpServers"]["neodata"]
    headers = dict(node.get("headers", {}))
    headers["Content-Type"] = "application/json"
    headers["Accept"] = "application/json, text/event-stream"
    return node["url"], headers


def parse_body(body: bytes) -> dict:
    text = body.decode("utf-8", errors="replace")
    if text.lstrip().startswith("{"):
        return json.loads(text)
    events = []
    for line in text.splitlines():
        if line.startswith("data:"):
            chunk = line[5:].strip()
            if chunk and chunk != "[DONE]":
                events.append(json.loads(chunk))
    if not events:
        raise RuntimeError("empty MCP response: " + text[:500])
    return events[-1]


def request(url: str, headers: dict[str, str], payload: dict | None,
            session_id: str = "") -> tuple[dict, str]:
    h = dict(headers)
    if session_id:
        h["Mcp-Session-Id"] = session_id
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=h, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=180) as resp:
        sid = resp.headers.get("Mcp-Session-Id", session_id)
        if resp.status == 202 or not resp.readable():
            return {}, sid
        return parse_body(resp.read()), sid


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--retries", type=int, default=3)
    a = ap.parse_args()

    url, headers = proxy_config()
    init, sid = request(url, headers, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "quant-swarm-fetch", "version": "1.0"},
        },
    })
    if "error" in init:
        sys.exit("INIT_FAILED " + json.dumps(init["error"], ensure_ascii=False))
    request(url, headers, {"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)

    payload = {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {
            "name": "capital_flow",
            "arguments": {
                "codes": a.codes,
                "start_date": a.start,
                "end_date": a.end,
                "limit": a.limit,
            },
        },
    }
    last_err = ""
    for i in range(a.retries):
        try:
            reply, _ = request(url, headers, payload, sid)
            if "error" in reply:
                last_err = json.dumps(reply["error"], ensure_ascii=False)
                time.sleep(2 * (i + 1))
                continue
            content = reply.get("result", {}).get("content", [])
            text = ""
            for part in content:
                if part.get("type") == "text":
                    text = part.get("text", "")
                    break
            if not text:
                last_err = "empty tool content: " + json.dumps(reply, ensure_ascii=False)[:500]
                time.sleep(2 * (i + 1))
                continue
            data = json.loads(text)
            if data.get("status") != "success":
                last_err = "tool status error: " + text[:500]
                time.sleep(2 * (i + 1))
                continue
            out = Path(a.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            n = sum(len(x.get("data", [])) for x in data.get("result", []))
            print(f"OK rows={n} codes={len(data.get('result', []))} out={out}")
            return
        except Exception as ex:  # noqa: BLE001
            last_err = repr(ex)
            time.sleep(2 * (i + 1))
    sys.exit("FETCH_FAILED " + last_err)


if __name__ == "__main__":
    main()
