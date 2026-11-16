"""防御性 JSON 解析（v5.1：严格解析 + 确定性异常，不做容错）。"""
import json
import re
from typing import Any, Optional


class ParseError(Exception):
    """解析错误（确定性异常，不重试）。"""
    pass


class DefensiveParser:
    """防御性 JSON 解析。"""

    @staticmethod
    def parse_json_block(text: str) -> Any:
        """从文本中提取 JSON（严格解析）。"""
        # 1) 尝试直接解析
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        # 2) 提取 Markdown 代码块
        match = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```",
                          text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError as e:
                raise ParseError(f"代码块内 JSON 解析失败: {e}")
        # 3) 提取第一个 JSON 对象
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError as e:
                raise ParseError(f"JSON 对象解析失败: {e}")
        raise ParseError("未找到合法 JSON")