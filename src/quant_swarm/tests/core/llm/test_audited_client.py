"""AuditedLLMClient 测试。

覆盖：
1. 请求指纹计算
2. 快照保存
3. 防御性 JSON 解析
4. 限流拒绝
5. 调用成功
6. 调用失败
"""
import pytest

from core.llm import (
    RequestFingerprint, SnapshotStore, DefensiveParser, ParseError,
    Throttler, AuditedLLMClient, LLMResponse, Priority,
)
from core.event_log import EventLog


class _StubLLM:
    """测试用桩 LLM。"""
    def __init__(self, output="ok", fail=False):
        self.output = output
        self.fail = fail

    def complete(self, prompt, role="stub", temperature=0.7):
        if self.fail:
            raise RuntimeError("stub failure")
        from main_tier.l2_agents.llm_client import LLMCallRecord
        return LLMCallRecord(
            agent_role=role, model="stub", temperature=temperature,
            prompt=prompt, output=self.output,
            tokens_in=10, tokens_out=10, seed=42,
        )


def test_fingerprint_compute():
    """请求指纹计算。"""
    fp = RequestFingerprint.compute(
        "gpt-4", [{"role": "user", "content": "hi"}],
        {"temperature": 0.7}, "system",
    )
    assert len(fp.combined_hash) == 64
    # 相同输入产生相同指纹
    fp2 = RequestFingerprint.compute(
        "gpt-4", [{"role": "user", "content": "hi"}],
        {"temperature": 0.7}, "system",
    )
    assert fp.combined_hash == fp2.combined_hash


def test_fingerprint_differs_on_params():
    """参数不同 → 指纹不同。"""
    fp1 = RequestFingerprint.compute("gpt-4", [], {"temperature": 0.7})
    fp2 = RequestFingerprint.compute("gpt-4", [], {"temperature": 0.9})
    assert fp1.combined_hash != fp2.combined_hash


def test_snapshot_store(tmp_path):
    """快照保存 + 加载。"""
    store = SnapshotStore(str(tmp_path / "snapshots"))
    ref = store.save("fp123", {"model": "gpt-4"}, {"output": "hi"})
    loaded = store.load(ref)
    assert loaded["response"]["output"] == "hi"


def test_defensive_parser_valid():
    """防御性解析合法 JSON。"""
    parser = DefensiveParser()
    assert parser.parse_json_block('{"a": 1}') == {"a": 1}


def test_defensive_parser_markdown_block():
    """防御性解析 Markdown 代码块。"""
    parser = DefensiveParser()
    text = "```json\n{\"a\": 1}\n```"
    assert parser.parse_json_block(text) == {"a": 1}


def test_defensive_parser_invalid():
    """防御性解析非法 JSON 抛异常。"""
    parser = DefensiveParser()
    with pytest.raises(ParseError):
        parser.parse_json_block("no json here")


def test_throttler():
    """令牌桶限流。"""
    throttler = Throttler(rate=100.0, capacity=2)
    assert throttler.acquire("ep") is True
    assert throttler.acquire("ep") is True
    # 第三次应该被拒（容量 2，速率虽高但瞬间不会补满）
    result = throttler.acquire("ep")
    assert result is False


def test_audited_client_success(tmp_path):
    """调用成功。"""
    log = EventLog(str(tmp_path / "events.jsonl"))
    store = SnapshotStore(str(tmp_path / "snapshots"))
    client = AuditedLLMClient(
        _StubLLM("result"), event_log=log, snapshot_store=store,
        throttler=Throttler(rate=100.0, capacity=10),
    )
    resp = client.complete(
        [{"role": "user", "content": "hi"}], model="gpt-4",
    )
    assert resp.ok
    assert resp.output == "result"
    assert resp.fingerprint
    assert resp.snapshot_ref
    # 事件流应该有发起和完成事件
    assert len(log.query("llm_call_initiated")) == 1
    assert len(log.query("llm_call_completed")) == 1


def test_audited_client_failure(tmp_path):
    """调用失败。"""
    log = EventLog(str(tmp_path / "events.jsonl"))
    store = SnapshotStore(str(tmp_path / "snapshots"))
    client = AuditedLLMClient(
        _StubLLM(fail=True), event_log=log, snapshot_store=store,
        throttler=Throttler(rate=100.0, capacity=10),
    )
    resp = client.complete([{"role": "user", "content": "hi"}])
    assert not resp.ok
    assert "stub failure" in resp.error
    assert len(log.query("llm_call_failed")) == 1