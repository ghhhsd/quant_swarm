"""防御性 JSON 解析（v5.2：容错提取 + 严格校验）。

关键设计：
1. 容错只发生在"提取 JSON 块"这一步（LLM 可能输出带尾逗号 / Markdown 包裹）。
2. 只容错尾逗号（最常见且安全），不容错单引号和注释（这两者应该让 LLM 重写）。
3. 权威校验在本地 jsonschema，不信任厂商的 JSON Schema 强制。
4. 校验失败抛 SchemaViolation（确定性异常，不在内核内自愈）。
"""
import json
import re
from typing import Any, Dict, Optional

from quant_swarm.core.llm.errors import SchemaViolation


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
        # Q96 真机取证：模型把可选字符串字段输出为 null（如 debate 的
        # rebuttal_target），下游 `.get(key, "")` 本就按缺省处理，但严格
        # jsonschema 将 null 判类型违规。这里在校验前把"可选字段的 null"
        # 归一化为缺省（删除键），与字段缺失完全等价；必填字段的 null 仍拒。
        # 不改请求指纹/消息/schema，replay 幂等零影响。
        data = DefensiveParser._drop_null_optional(data, schema)
        # 3) 本地严格校验：优先 jsonschema；缺失时用内置最小校验兜底
        # （项目 schema 只会用 type/required/properties/items/enum，无需强依赖）
        try:
            import jsonschema
        except ImportError:
            ok, reason = DefensiveParser._minimal_validate(data, schema)
            if not ok:
                raise SchemaViolation(f"schema 校验失败: {reason}")
        else:
            try:
                jsonschema.validate(data, schema)
            except Exception as e:
                raise SchemaViolation(f"schema 校验失败: {e}")
        return {"text": text, "data": data}

    @staticmethod
    def _drop_null_optional(data: Any, schema: Optional[Dict]) -> Any:
        """递归把可选字段的 null 归一化为缺省（Q96）。

        仅处理 schema 显式声明的 object/array；未在 properties 中的字段不
        猜测、不改动。必填字段的 null 保留，交给后续严格校验拒绝。
        """
        if not schema:
            return data
        expected = schema.get("type")
        if expected == "object" and isinstance(data, dict):
            required = set(schema.get("required", []))
            props = schema.get("properties", {})
            out: Dict[str, Any] = {}
            for key, val in data.items():
                if val is None and key not in required:
                    continue
                out[key] = DefensiveParser._drop_null_optional(
                    val, props.get(key))
            return out
        if expected == "array" and isinstance(data, list):
            item_schema = schema.get("items")
            return [DefensiveParser._drop_null_optional(x, item_schema)
                    for x in data]
        return data

    @staticmethod
    def _minimal_validate(data: Any, schema: Dict) -> tuple[bool, str]:
        """jsonschema 缺失时的最小校验（覆盖本项目实际使用的关键字）。"""
        types = {
            "object": dict, "array": list, "string": str,
            "number": (int, float), "integer": int, "boolean": bool,
            "null": type(None),
        }
        expected = schema.get("type")
        if expected:
            py_type = types.get(expected)
            if py_type and not isinstance(data, py_type):
                return False, f"期望 {expected}，实际 {type(data).__name__}"
        if expected == "object" and isinstance(data, dict):
            for key in schema.get("required", []):
                if key not in data:
                    return False, f"缺少必填字段 {key}"
            for key, sub in schema.get("properties", {}).items():
                if key in data:
                    ok, reason = DefensiveParser._minimal_validate(data[key], sub)
                    if not ok:
                        return False, f"{key}.{reason}"
        if expected == "array" and isinstance(data, list):
            item_schema = schema.get("items")
            if item_schema:
                for i, item in enumerate(data):
                    ok, reason = DefensiveParser._minimal_validate(item, item_schema)
                    if not ok:
                        return False, f"[{i}].{reason}"
        if "enum" in schema and data not in schema["enum"]:
            return False, f"{data!r} 不在枚举 {schema['enum']} 中"
        return True, ""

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