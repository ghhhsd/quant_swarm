"""
所有 Agent 输出的 JSON Schema。
v3.1 要求全流程结构化报告，因此每个 Agent 输出必须通过 schema 校验。

v5.3 新增：REFLECTION_SCHEMA（QuarterlyReflector 的 LLM 输出结构）。
"""
from typing import Optional

ANALYST_REPORT_SCHEMA = {
    "type": "object",
    "required": ["analyst", "view", "confidence", "evidence"],
    "properties": {
        "analyst": {"type": "string", "enum": ["technical", "fundamental"]},
        "view": {"type": "string", "enum": ["bullish", "bearish", "neutral"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "evidence": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
}

DEBATE_TURN_SCHEMA = {
    "type": "object",
    "required": ["round_idx", "side", "argument", "strength"],
    "properties": {
        "round_idx": {"type": "integer", "minimum": 0},
        "side": {"type": "string", "enum": ["bull", "bear"]},
        "argument": {"type": "string"},
        "strength": {"type": "number", "minimum": 0, "maximum": 1},
        "rebuttal_target": {"type": "string"},
    },
}

DEBATE_SUMMARY_SCHEMA = {
    "type": "object",
    "required": ["n_rounds", "final_divergence", "converged",
                 "bull_points", "bear_points"],
    "properties": {
        "n_rounds": {"type": "integer", "minimum": 1},
        "final_divergence": {"type": "number", "minimum": 0, "maximum": 1},
        "converged": {"type": "boolean"},
        "bull_points": {"type": "array", "items": {"type": "string"}},
        "bear_points": {"type": "array", "items": {"type": "string"}},
    },
}

CODEGEN_REPORT_SCHEMA = {
    "type": "object",
    # 仅 LLM 应返回的字段参与 required；hid / ast_depth / narrative_hash /
    # llm_call_hashes 由代码在 AST 检查后注入（v5.5 修正字段注入顺序）。
    "required": ["expression", "rationale"],
    "properties": {
        "hid": {"type": "string"},
        "expression": {"type": "string"},
        "family": {"type": "string"},
        "rationale": {"type": "string"},
        "ast_depth": {"type": "integer", "minimum": 1},
        "narrative_hash": {"type": "string"},
        "llm_call_hashes": {"type": "array", "items": {"type": "string"}},
    },
}

PLAN_SCHEMA = {
    "type": "object",
    "required": ["target_functions", "target_fields",
                 "expected_direction", "out_of_scope", "rationale"],
    "properties": {
        "target_functions": {"type": "array", "items": {"type": "string"}},
        "target_fields": {"type": "array", "items": {"type": "string"}},
        "expected_direction": {"type": "string",
                               "enum": ["long", "short", "neutral"]},
        "out_of_scope": {"type": "array", "items": {"type": "string"}},
        "rationale": {"type": "string"},
    },
}

# 【v5.3 新增】QuarterlyReflector 的 LLM 输出结构
REFLECTION_SCHEMA = {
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
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "referenced_facts": {"type": "object"},
                },
            },
        },
        "reasoning": {"type": "string"},
    },
}


def kernel_schema(schema: dict, *injected_keys: str) -> dict:
    """v5.6 B-5：生成"内核用 schema"——剔除由代码注入的必填字段。

    LLM 原始输出不含注入字段（如 analyst / round_idx / side），若把含这些
    字段的完整 schema 交给内核 DefensiveParser 会误判 schema 违规。这里复制
    一份 schema，仅从 required 中移除注入键，其余约束（minItems/items/enum）
    原样保留，让内核校验真正生效。
    """
    import copy
    ks = copy.deepcopy(schema)
    ks["required"] = [k for k in ks.get("required", [])
                      if k not in injected_keys]
    return ks


def validate_schema(obj: dict, schema: dict) -> tuple:
    """轻量 schema 校验（不引入 jsonschema 依赖，仅校验 required + type + enum）。"""
    for key in schema.get("required", []):
        if key not in obj:
            return False, f"缺少必填字段: {key}"
    required = set(schema.get("required", []))
    for key, prop in schema.get("properties", {}).items():
        if key not in obj:
            continue
        val = obj[key]
        # Q96：可选字段的 null 等价于缺省（真机 debate 的 rebuttal_target
        # 常输出 null，下游 `.get(key, "")` 本就按缺省处理）。必填字段的
        # null 仍由上面的 required 检查 + 下面的类型检查严格拒绝。
        if val is None and key not in required:
            continue
        expected_type = prop.get("type")
        if expected_type == "string" and not isinstance(val, str):
            return False, f"{key} 应为 string"
        if expected_type == "number" and not isinstance(val, (int, float)):
            return False, f"{key} 应为 number"
        if expected_type == "integer" and not isinstance(val, int):
            return False, f"{key} 应为 integer"
        if expected_type == "boolean" and not isinstance(val, bool):
            return False, f"{key} 应为 boolean"
        if expected_type == "array" and not isinstance(val, list):
            return False, f"{key} 应为 array"
        if "enum" in prop and val not in prop["enum"]:
            return False, f"{key} 取值不在枚举内: {val}"
        if "minimum" in prop and val < prop["minimum"]:
            return False, f"{key} 小于最小值"
        if "maximum" in prop and val > prop["maximum"]:
            return False, f"{key} 大于最大值"
    return True, "ok"

# =============================================================================
# Q96：把 schema 约束翻译成"模型可读"的契约文本（单一真相源）
# =============================================================================

def schema_contract_text(schema: Optional[dict]) -> str:
    """把 JSON Schema 的类型/enum/范围约束生成紧凑的自然语言，注入 system 契约。

    Q95/Q96 真机取证：ANALYST_REPORT_SCHEMA 早已声明 view ∈ {bullish,bearish,neutral}
    且 evidence 是 array，但约束只用于本地 DefensiveParser 校验——模型从未收到，
    于是输出 `reject`/`plausible`/长中文/字符串 evidence，9/9 假设全挂在 analyst。
    这就是"约束没传达到模型"的根因：约束存在于校验器，却不在给模型的输入里。

    本函数让 schema（校验真相源）同时成为 prompt 约束真相源——两者恒等，
    不再逐 agent 手写 prompt 枚举。字段按 schema 顺序输出（dict 插入序稳定），
    保证请求指纹确定、replay 幂等。
    """
    if not schema or schema.get("type") != "object":
        return ""
    props = schema.get("properties", {})
    required = set(schema.get("required", []))
    if not props:
        return ""
    lines = ["输出 JSON 的字段约束（必须严格遵守，否则整条输出被系统拒绝）："]
    for key, prop in props.items():
        typ = prop.get("type", "")
        tmap = {"string": "字符串", "number": "数值", "integer": "整数",
                "boolean": "布尔", "array": "数组"}
        parts = [tmap.get(typ, typ)]
        if "enum" in prop:
            parts.append("只能是 " + " / ".join(str(x) for x in prop["enum"]))
        if "minimum" in prop and "maximum" in prop:
            parts.append(f"范围 {prop['minimum']}~{prop['maximum']}")
        elif "minimum" in prop:
            parts.append(f"≥ {prop['minimum']}")
        elif "maximum" in prop:
            parts.append(f"≤ {prop['maximum']}")
        if typ == "array" and "items" in prop:
            item_t = prop["items"].get("type", "")
            parts.append(f"元素为 {tmap.get(item_t, item_t)}")
        if "minItems" in prop:
            parts.append(f"至少 {prop['minItems']} 个元素")
        mark = "必填" if key in required else "可选"
        lines.append(f"- {key}（{mark}）：" + "；".join(p for p in parts if p))
    return "\n".join(lines)
