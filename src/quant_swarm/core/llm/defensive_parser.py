"""防御性 JSON 解析（v5.2：容错提取 + 严格校验）。

关键设计：
1. 容错只发生在"提取 JSON 块"这一步（LLM 可能输出带尾逗号 / Markdown 包裹）。
2. 只容错尾逗号（最常见且安全），不容错单引号和注释（这两者应该让 LLM 重写）。
3. 权威校验在本地 jsonschema，不信任厂商的 JSON Schema 强制。
4. 校验失败抛 SchemaViolation（确定性异常，不在内核内自愈）。
"""
import json
import re
from typing import Any, Optional

from core.llm.errors import SchemaViolation


class ParseError(Exception):
    """解析错误（确定性异常，不重试）。"""
    pass


class DefensiveParser:
    """防御性 JSON 解析。"""

    @staticmethod
    def parse_structured(raw_response: Dict[str, Any],
                         schema: Optional[Dict] = None) -> Dict[str, Any]:
        """
        解析结构化输出。

        raw_response：LLM 原始响应（含 choices[0].message.content）
        schema：可选的 JSON Schema（本地校验）
        """
        text = ""
        if raw_response.get("choices"):
            text = raw_response["choices"][0].get("message", {}).get(
                "content", "") or ""
        if schema is None:
            return {"text": text, "data": None}

        # 1) 提取 JSON 块（容错：Markdown 代码块 / 首个平衡大括号）
        block = DefensiveParser._extract_json_block(text)
        if block is None:
            raise SchemaViolation("未找到 JSON 块")
        # 2) 容错解析（只容错尾逗号）
        data = DefensiveParser._lenient_json_loads(block)
        # 3) 本地严格校验
        try:
            import jsonschema
            jsonschema.validate(data, schema)
        except ImportError:
            # TODO(v5.3): 接入 jsonschema 依赖
            #   - 为什么现在不做: 当前环境未安装 jsonschema。
            #   - 预期补的阶段: P0
            #   - 关联组件: pyproject.toml
            raise SchemaViolation("jsonschema 未安装，无法本地校验")
        except Exception as e:
            raise SchemaViolation(f"schema 校验失败: {e}")
        return {"text": text, "data": data}

    @staticmethod
    def _extract_json_block(text: str) -> Optional[str]:
        """提取 JSON 块（容错）。"""
        # 1) 直接尝试
        stripped = text.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            return stripped
        # 2) Markdown 代码块
        match = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```",
                          text, re.DOTALL)
        if match:
            return match.group(1)
        # 3) 首个平衡大括号
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            return match.group()
        return None

    @staticmethod
    def _lenient_json_loads(text: str) -> Any:
        """
        容错 JSON 解析（只容错尾逗号，不容错单引号和注释）。

        为什么只容错尾逗号：
        - 尾逗号是最常见且安全的容错（语义明确）。
        - 单引号和注释会引入"看起来合法但语义错误"的风险，
          应该让 LLM 重写，而不是靠解析器兜底。
        """
        # 去掉尾逗号（对象和数组的最后一个逗号）
        fixed = re.sub(r",\s*([}\]])", r"\1", text)
        try:
            return json.loads(fixed)
        except json.JSONDecodeError as e:
            raise ParseError(f"JSON 解析失败: {e}")