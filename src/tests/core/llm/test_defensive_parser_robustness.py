"""P4：DefensiveParser 对真实 LLM 输出噪声的容错（含负向对照）。

正向：前置文本 / 尾部说明 / 字符串内裸换行 / Markdown 块，都应提取出合法 JSON。
负向：真正非法的 JSON（无 JSON 块、类型错误无法自愈）仍必须被拒绝，
      不能因为"逐候选尝试 + 控制字符转义"而把垃圾当合法数据放行。
"""
import json

import pytest

from qllm.defensive_parser import DefensiveParser, ParseError
from qllm.errors import SchemaViolation

_SCHEMA = {
    "type": "object",
    "required": ["proposals", "reasoning"],
    "properties": {
        "proposals": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["target_skill", "content", "justification"],
                "properties": {
                    "target_skill": {"type": "string"},
                    "content": {"type": "string"},
                    "justification": {"type": "string"},
                },
            },
        },
        "reasoning": {"type": "string"},
    },
}

_PAYLOAD = {
    "proposals": [{
        "target_skill": "analyst",
        "content": "x" * 30,
        "justification": "y" * 50,
    }],
    "reasoning": "ok",
}


def _parse(text):
    raw = {"choices": [{"message": {"content": text}}]}
    return DefensiveParser.parse_structured(raw, _SCHEMA)


def test_clean_json():
    assert _parse(json.dumps(_PAYLOAD))["data"]["proposals"]


def test_prefix_text_with_brace():
    """前置文本含 `{因子}` 假块，必须跳过它取到真 JSON。"""
    assert _parse("基于 {因子} 的分析如下：\n" + json.dumps(_PAYLOAD))["data"]["proposals"]


def test_trailing_prose():
    """尾部说明文字不能污染 JSON 解析。"""
    assert _parse(json.dumps(_PAYLOAD) + "\n\n以上是全部提案。")["data"]["proposals"]


def test_markdown_fence():
    assert _parse("```json\n" + json.dumps(_PAYLOAD) + "\n```")["data"]["proposals"]


def test_bare_newline_in_string():
    """字符串内裸换行必须转义后解析成功（line 20 column 23 那类真机失败）。"""
    payload = json.loads(json.dumps(_PAYLOAD))
    payload["proposals"][0]["content"] = "line1\nline2 continued"
    text = json.dumps(payload, ensure_ascii=False)
    # 手动把已转义的 \\n 还原成裸换行，模拟真实 LLM 未转义输出
    text = text.replace("line1\\nline2", "line1\nline2")
    parsed = _parse(text)["data"]
    assert parsed["proposals"][0]["content"] == "line1\nline2 continued"


def test_no_json_block_rejected():
    """负向对照：完全没有 JSON 块必须拒绝。"""
    with pytest.raises(SchemaViolation):
        _parse("这是一段没有任何 JSON 的纯文本说明。")


def test_wrong_type_not_healed():
    """负向对照：字段类型错误不能靠容错蒙混过关（jsonschema 严格校验）。"""
    bad = dict(_PAYLOAD)
    bad["proposals"] = "not-a-list"
    with pytest.raises(SchemaViolation):
        _parse(json.dumps(bad))


def test_malformed_json_rejected():
    """负向对照：真正语法错误的 JSON（缺值）不能被逐候选循环放行。"""
    text = '{"proposals": [{"target_skill": ,}], "reasoning": "ok"}'
    with pytest.raises(ParseError):
        _parse(text)
