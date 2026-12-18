"""Q127 BaseAgent 输出解析兜底（真实 LLM 夹带尾随标记/围栏）。

真机 deepseek-flash 返回合法 JSON 后夹带 `</｜｜DSML｜｜ ...>` 标记，
内核 DefensiveParser 能提取校验通过，但 BaseAgent._parse_json_output
直接 json.loads(raw) 报 "Extra data" 把整个候选编码判失败。
"""
import pytest

from qagents.l2_agents.base_agent import BaseAgent, AgentFailure

_SCHEMA = {
    "type": "object",
    "required": ["argument", "strength"],
    "properties": {
        "argument": {"type": "string"},
        "strength": {"type": "number"},
    },
}


def test_trailing_framework_markup_still_parses():
    raw = ('{"argument": "看空理由", "strength": 0.72}'
           '</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>')
    obj = BaseAgent._parse_json_output(raw, _SCHEMA)
    assert obj["argument"] == "看空理由" and obj["strength"] == 0.72


def test_markdown_fenced_json_still_parses():
    raw = '```json\n{"argument": "多头", "strength": 0.6}\n```'
    obj = BaseAgent._parse_json_output(raw, _SCHEMA)
    assert obj["argument"] == "多头" and obj["strength"] == 0.6


def test_leading_prose_before_json_still_parses():
    raw = '分析如下：\n{"argument": "稳健", "strength": 0.5}\n以上。'
    obj = BaseAgent._parse_json_output(raw, _SCHEMA)
    assert obj["argument"] == "稳健"


def test_pure_prose_still_rejected():
    with pytest.raises(AgentFailure):
        BaseAgent._parse_json_output("没有 JSON，只有一段推理文字", _SCHEMA)


def test_missing_required_field_still_rejected():
    with pytest.raises(AgentFailure):
        BaseAgent._parse_json_output('{"argument": "只有论点"}', _SCHEMA)
