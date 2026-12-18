"""防御性 JSON 解析（v5.2：容错提取 + 严格校验）。

关键设计：
1. 容错只发生在"提取 JSON 块"这一步（LLM 可能输出带尾逗号 / Markdown 包裹）。
2. 只容错尾逗号（最常见且安全），不容错单引号和注释（这两者应该让 LLM 重写）。
3. 权威校验在本地 jsonschema，不信任厂商的 JSON Schema 强制。
4. 校验失败抛 SchemaViolation（确定性异常，不在内核内自愈）。
"""
import json
import re
from typing import Any, Dict, List, Optional

from qllm.errors import SchemaViolation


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

        # 1) 提取 JSON 候选块（容错：Markdown 代码块 / 平衡大括号 / 中括号）。
        #    Q125/P4：真实 LLM 可能在 JSON 前后夹带裸文本（含 ``` / 数字段落），
        #    逐个候选尝试解析，而不是 greedy 正则一把抓——后者会把前置文本里
        #    的 `{` 或尾随说明一起吞进 JSON，导致 "Expecting value"。
        blocks = DefensiveParser._iter_json_candidates(text)
        if not blocks:
            raise SchemaViolation("未找到 JSON 块")
        # 2) 容错解析（尾逗号 + 字符串内裸控制字符），逐候选尝试
        last_err = None
        for block in blocks:
            try:
                data = DefensiveParser._lenient_json_loads(block)
                break
            except ParseError as exc:
                last_err = exc
        else:
            raise ParseError(f"JSON 解析失败: {last_err}")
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
        """提取首个 JSON 候选块（保留旧 API；内部改用括号平衡扫描）。"""
        candidates = DefensiveParser._iter_json_candidates(text)
        return candidates[0] if candidates else None

    @staticmethod
    def _iter_json_candidates(text: str) -> List[str]:
        """按优先级产出所有可能的 JSON 块（Q125/P4）。

        顺序：① Markdown ```json 代码块；② 正文中所有"括号平衡"的字串
        （从每个 `{`/`[` 起，跳过字符串内转义，找到匹配的闭合符）。

        为什么不用 greedy `\\{.*\\}`：前置裸文本里的 `{`（如「基于 {因子}」）
        会成为错误起点，尾随说明又会被吞进尾部，两者都让 json.loads 失败。
        """
        out: List[str] = []

        # ① Markdown 代码块（最可信，优先）
        for m in re.finditer(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```",
                             text, re.DOTALL | re.IGNORECASE):
            out.append(m.group(1))

        # ② 括号平衡扫描：对每个可能的起始大括号/中括号，找配对闭合位置。
        #    一个简单的状态机：跟踪是否处于 JSON 字符串内（`in_str`）与转义。
        for start, ch in enumerate(text):
            if ch not in "{[":
                continue
            close = "}" if ch == "{" else "]"
            depth = 0
            in_str = False
            esc = False
            end = -1
            for i in range(start, len(text)):
                c = text[i]
                if in_str:
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == '"':
                        in_str = False
                    continue
                if c == '"':
                    in_str = True
                elif c == ch:
                    depth += 1
                elif c == close:
                    depth -= 1
                    if depth == 0:
                        end = i + 1
                        break
            if end > start:
                candidate = text[start:end]
                if candidate not in out:
                    out.append(candidate)

        return out

    @staticmethod
    def _lenient_json_loads(text: str) -> Any:
        """容错 JSON 解析（尾逗号 + 字符串内裸控制字符；不容错单引号/注释）。

        为什么只做这两类容错：
        - 尾逗号：语义明确、最常见；
        - 字符串内裸换行/tab：真实 LLM 常把长文本直接换行输出而未转义，
          语义仍明确（就是换行），转义后不改变数值/结构；
        - 单引号和注释会引入"看起来合法但语义错误"的风险，仍应让 LLM 重写。
        """
        fixed = re.sub(r",\s*([}\]])", r"\1", text)
        try:
            return json.loads(fixed)
        except json.JSONDecodeError as first_err:
            # 兜底：把 JSON 字符串内部的裸控制字符（换行/回车/tab）转义。
            # 必须区分字符串内外——只改字符串内的，不动结构空白。
            escaped = DefensiveParser._escape_string_controls(fixed)
            try:
                return json.loads(escaped)
            except json.JSONDecodeError:
                # 两种容错都失败：统一抛 ParseError，让上层逐候选循环能继续
                # 尝试下一个候选块（如前置文本里的 `{因子}` 假块之后真 JSON）。
                raise ParseError(f"JSON 解析失败: {first_err}")

    @staticmethod
    def _escape_string_controls(text: str) -> str:
        """只转义 JSON 字符串内部的裸控制字符（\\n/\\r/\\t → 转义序列）。

        字符串外的换行/缩进是合法 JSON 空白，保持不动。已转义的 `\\n`
        不会二次转义（因为反斜杠状态机跳过下一个字符）。
        """
        out: List[str] = []
        in_str = False
        esc = False
        mapping = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}
        for c in text:
            if in_str:
                if esc:
                    out.append(c)
                    esc = False
                elif c == "\\":
                    out.append(c)
                    esc = True
                elif c == '"':
                    out.append(c)
                    in_str = False
                elif c in mapping:
                    out.append(mapping[c])
                else:
                    out.append(c)
            else:
                if c == '"':
                    in_str = True
                out.append(c)
        return "".join(out)