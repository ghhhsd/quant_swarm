"""
五类 Failure Trace + 自愈分流。
"""
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Dict, Any


class FailureType(str, Enum):
    SYNTAX = "syntax"
    LOGIC = "logic"
    DATA = "data"
    BACKTEST = "backtest"
    GATE_REJECTED = "gate_rejected"
    # v6.1：工具基础设施故障（外部行情超时 / 熔断 / 返回不合 schema）。
    # 它没有构成一次真实试验，不产生 N 计数，与"结果性拒绝"严格分开。
    TOOL_INFRA = "tool_infra"


HEAL_STRATEGY = {
    FailureType.SYNTAX: "retry_codegen",
    FailureType.LOGIC: "backtrack_hypothesis",
    FailureType.DATA: "fix_data_contract",
    FailureType.BACKTEST: "reduce_complexity",
    FailureType.GATE_REJECTED: "record_negative",
    FailureType.TOOL_INFRA: "retry_tool_with_backoff",
}

RETRYABLE = {
    FailureType.SYNTAX: True,
    FailureType.LOGIC: True,
    FailureType.DATA: True,
    FailureType.BACKTEST: True,
    FailureType.GATE_REJECTED: False,
    FailureType.TOOL_INFRA: True,
}


@dataclass
class FailureTrace:
    """结构化失败轨迹。"""
    hid: str
    failure_type: FailureType
    stage: str
    message: str
    context: Optional[Dict[str, Any]] = None
    heal_strategy: str = ""
    retryable: bool = False

    def __post_init__(self):
        self.heal_strategy = HEAL_STRATEGY[self.failure_type]
        self.retryable = RETRYABLE[self.failure_type]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hid": self.hid,
            "failure_type": self.failure_type.value,
            "stage": self.stage,
            "message": self.message,
            "context": self.context or {},
            "heal_strategy": self.heal_strategy,
            "retryable": self.retryable,
        }


# ---------------------------------------------------------------------------
# CODEGEN_FAILED 失败桶的可观测细分（纯函数，不改控制流/不改计数/不触达 provider）
#
# 背景：orchestrator._l2_agent_coding 把 MultiAgentNetwork.run() 的任何异常
# 统一记成 CODEGEN_FAILED。该事件名是单一事实源，不拆事件名（避免字符串分裂）；
# 这里只从 error 文本派生一个分类标签写进 payload，让真机复盘能看清失败结构。
# 分类依据全部来自真机取证与代码里实际的 error 模板，未命中一律 "unknown"。
# ---------------------------------------------------------------------------
CODEGEN_FAILURE_CATEGORIES = (
    "provider_transport",  # LLM 调用/传输：call failed after retries / loop closed / timeout
    "schema_validation",   # schema 校验：枚举/类型/必填字段不符
    "dsl_whitelist",       # DSL AST 白名单：未声明字段/函数
    "budget_exceeded",     # token / 成本闸门
    "unknown",             # 兜底：不把未识别文本硬塞进某一类
)

# 顺序敏感：先判更具体的语义，避免 "LLM 调用失败: schema 校验失败: …"
# 这类嵌套文本被外层的 "LLM 调用失败" 前缀误归为 provider_transport。
_CODEGEN_FAILURE_RULES = (
    ("dsl_whitelist", (
        "AST 白名单", "未声明字段", "未声明函数", "未授权函数", "重试后仍失败",
    )),
    ("schema_validation", (
        "schema 校验失败", "不在枚举", "期望 array", "期望 object",
        "缺少必填字段", "实际 str", "实际 dict",
        # Q129/Q132 真机取证：DebateAgent 的 bear 回合输出无 JSON 块，
        # base_agent 把 DefensiveParser 的 SchemaViolation / ParseError 包装成
        # "LLM 调用失败: 未找到 JSON 块"，属输出格式校验失败而非传输故障。
        # 关键词全部取自 defensive_parser.py 的实际异常文本。
        "未找到 JSON 块", "JSON 解析失败", "SchemaViolation",
    )),
    ("budget_exceeded", (
        "Token 配额不足", "COST_BUDGET_EXCEEDED", "成本预算", "预算超限",
    )),
    ("provider_transport", (
        "call failed after retries", "LLM 调用失败", "Event loop is closed",
        "circuit open", "provider 已暂停", "已达最大重试次数", "timeout",
        "timed out", "连接失败", "connection error",
    )),
)


def classify_codegen_failure(error: str) -> str:
    """把 CODEGEN_FAILED 的 error 文本归类（纯函数）。

    - 只做字符串判定，无副作用、不访问事件流、不改控制流；
    - 分类标签来自 :data:`CODEGEN_FAILURE_CATEGORIES` 常量集；
    - 未命中任何规则返回 ``"unknown"``，不臆测根因。
    """
    text = str(error or "")
    for category, needles in _CODEGEN_FAILURE_RULES:
        if any(n in text for n in needles):
            return category
    return "unknown"