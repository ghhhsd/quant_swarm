"""
输出治理（借鉴 Harness 的输出治理子系统）。

关键设计：
- 格式校正：LLM 没返回期望 JSON 时尝试修复。
- 语义验证：检查工具调用参数是否合理。
- 安全检查：检查输出是否违反约束。
- 在循环内运行，不是事后。

为什么需要：LLM 输出不可预测。即使要求"返回 JSON"，
也可能返回 Markdown 或多余解释。
"""
from dataclasses import dataclass
from typing import Optional, List, Dict, Any
import json
import re


@dataclass
class GovernedOutput:
    ok: bool
    cleaned_output: Optional[str] = None
    tool_calls: List[Dict[str, Any]] = None
    is_final: bool = False
    reason: Optional[str] = None

    def __post_init__(self):
        if self.tool_calls is None:
            self.tool_calls = []


class OutputGovernor:
    """输出治理器。"""

    def govern(self, raw_output: str,
               expected_schema: str) -> GovernedOutput:
        # 1) 格式校正：尝试提取 JSON
        cleaned = self._extract_json(raw_output)

        if cleaned is None:
            # 尝试修复：去掉 Markdown 代码块标记
            cleaned = re.sub(r"```json?\s*", "", raw_output)
            cleaned = re.sub(r"```\s*$", "", cleaned)
            cleaned = cleaned.strip()

        # 2) 语义验证：检查是否包含工具调用
        tool_calls = self._extract_tool_calls(cleaned)

        # 3) 安全检查：DSL 白名单预检（只检查明显违规）
        safety = self._check_safety(cleaned)

        if not safety.ok:
            return GovernedOutput(
                ok=False, reason=safety.reason,
            )

        # 4) 判断是否最终输出
        is_final = ("expression" in cleaned.lower()
                    or "ts_mean" in cleaned
                    or "ts_std" in cleaned)

        return GovernedOutput(
            ok=True,
            cleaned_output=cleaned,
            tool_calls=tool_calls,
            is_final=is_final,
        )

    def _extract_json(self, text: str) -> Optional[str]:
        """尝试从文本中提取 JSON。"""
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                json.loads(match.group())
                return match.group()
            except json.JSONDecodeError:
                return None
        return None

    def _extract_tool_calls(self, text: str) -> List[Dict[str, Any]]:
        """从输出中提取工具调用意图。"""
        # 简化：检测 "call_tool" 或 "use_tool" 模式
        calls = []
        pattern = r"call_tool\s*\(\s*['\"](\w+)['\"]\s*,\s*(\{[^}]*\})\s*\)"
        for match in re.finditer(pattern, text):
            try:
                args = json.loads(match.group(2))
                calls.append({"name": match.group(1), "args": args})
            except json.JSONDecodeError:
                pass
        return calls

    def _check_safety(self, text: str) -> "SafetyResult":
        """安全检查（简化）。"""
        forbidden = ["__import__", "eval(", "exec(", "open("]
        for f in forbidden:
            if f in text:
                return SafetyResult(False, f"检测到危险调用: {f}")
        return SafetyResult(True)


@dataclass
class SafetyResult:
    ok: bool
    reason: Optional[str] = None