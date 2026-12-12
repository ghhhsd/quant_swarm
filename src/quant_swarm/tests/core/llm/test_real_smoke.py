"""真机 HTTP 冒烟（D1–D7 判据）。

门控：REAL_LLM_SMOKE=1 才运行；凭证从 env 读取（先 source .env）。
不进默认 pytest 基线——真机调用会花钱且依赖外网。

    set -a; . ./.env; set +a
    REAL_LLM_SMOKE=1 pytest src/quant_swarm/tests/core/llm/test_real_smoke.py -q

判据出处：docs/real_llm_onboarding_plan.md §D（D1–D7）。
"""
import json
import os

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("REAL_LLM_SMOKE") != "1",
    reason="真机冒烟：REAL_LLM_SMOKE=1 且已加载 .env 时运行（会真实计费）",
)

# 当前 .env 的画像覆盖：reasoning→qwen / diverse→deepseek / cheap→qwen。
# D4 的「逐位一致」按实际冻结表解析结果断言（表含部署期 env 覆盖），
# 而非文档初稿写死的 narrator→deepseek——那是未覆盖时的默认值。
SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "n": {"type": "integer"},
    },
    "required": ["ok", "n"],
}


def _client(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    from quant_swarm.core.llm import create_llm_client

    return create_llm_client(
        provider=os.environ.get("LLM_PROVIDER", "deepseek"),
        event_log=SqliteEventLog(str(tmp_path / "events.jsonl")),
    )


def _events(path):
    return [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]


def test_d1_d2_d6_http_version_and_events(tmp_path):
    """D1 HTTP 通 / D2 served_model 回填且与 raw.model 一致 / D6 事件流完整。"""
    from quant_swarm.core.llm import resolve_provider

    client = _client(tmp_path)
    # 用一个 reasoning 角色，让冻结路由自行选 provider（不显式传，避免被 D5 拦截）
    decision = resolve_provider("analyst_technical")
    resp = client.complete_sync(
        messages=[{"role": "user", "content": 'Reply with JSON only: {"ok": true, "n": 3}'}],
        role="analyst_technical", schema=SCHEMA,
        temperature=0.0, max_tokens=64,
    )

    # D1
    assert resp.ok, f"真机 HTTP 未通：{resp.error}"
    # D2：served_model 非空，且与快照 raw['model'] 一致
    assert resp.served_model, "服务端实际版本未回填"
    raw = client.snapshot_store.load(resp.snapshot_ref)
    assert resp.served_model == raw["model"], (
        f"served_model={resp.served_model} 与 raw.model={raw['model']} 不一致"
    )
    # 血统锚点记录了请求 model → 服务端 model 的漂移
    assert resp.eval_anchor and decision.provider in resp.eval_anchor

    # D6：事件流含 initiated + completed，且 completed 带指纹/版本/锚点
    evs = _events(tmp_path / "events.jsonl")
    types = [e["event_type"] for e in evs]
    assert "llm_call_initiated" in types and "llm_call_completed" in types
    done = [e for e in evs if e["event_type"] == "llm_call_completed"][-1]
    p = done["payload"]
    assert p.get("fingerprint") and p.get("served_model") == resp.served_model
    assert p.get("eval_anchor") == resp.eval_anchor


def test_d3_schema_parse_real_output(tmp_path):
    """D3：真实输出过 DefensiveParser；若失败须正确抛 ParseError（走 SYNTAX 自愈）。"""
    from quant_swarm.core.llm.defensive_parser import DefensiveParser, ParseError

    client = _client(tmp_path)
    resp = client.complete_sync(
        messages=[{"role": "user",
                   "content": "只输出一个 JSON 对象，含布尔字段 ok=true 和整数字段 n=3，不要任何解释文字。"}],
        role="analyst_technical", schema=SCHEMA,
        temperature=0.0, max_tokens=96,
    )
    assert resp.ok, f"真机调用失败：{resp.error}"
    # 客户端已走 parse_structured；data 非空即真实输出通过本地严格校验
    if resp.data is None:
        # 失败也要是「正确归类」的 ParseError，而非静默吞掉
        with pytest.raises(ParseError):
            DefensiveParser.parse_structured(
                {"choices": [{"message": {"content": resp.output}}]}, SCHEMA)
    else:
        assert isinstance(resp.data, dict)


def test_d4_frozen_routing_table(tmp_path):
    """D4：冻结路由逐位一致（按当前 .env 覆盖后的实际表），裁判无 provider。"""
    from quant_swarm.core.llm import NonLLMRoleError, resolve_provider

    d = resolve_provider("narrator")
    assert d.provider == "qwen"        # reasoning 画像被 .env 覆盖为 qwen
    b = resolve_provider("debate_bear")
    assert b.provider == "deepseek"    # diverse 画像被覆盖为 deepseek
    s = resolve_provider("proxy_screen")
    assert s.provider == "qwen"        # cheap 画像 qwen
    with pytest.raises(NonLLMRoleError):
        resolve_provider("validator")


def test_d5_no_silent_fallback(tmp_path):
    """D5：显式 provider 与冻结表不一致时必须拒绝，而非静默换源。"""
    client = _client(tmp_path)
    resp = client.complete_sync(
        messages=[{"role": "user", "content": "hi"}],
        provider="deepseek",  # analyst_technical 冻结到 qwen，显式 deepseek 应被拒
        role="analyst_technical", max_tokens=16,
    )
    assert not resp.ok
    assert "路由被改写" in resp.error or "禁止静默" in resp.error
