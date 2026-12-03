"""契约红线（v5.7 E1 断言 1）：自动机制不得写 SKILL.md / spec.yaml / golden_cases.yaml。

设计纪律（不可让步）：
1. 契约层是冻结制品，只有人工 ADR（actor="human_adr" + 合法 adr_ref）能写。
2. Reflector / PromptGate / Orchestrator 等自动机制调用 assert_contract_writable
   时一律被拒，并写 contract_write_rejected 事件——拒绝必须可审计、可断言。
3. Learnings 层（LEARNINGS.md）是唯一可写区；本模块不拦截它。
4. 这是一道"逻辑 + 事件"的双重闸：抛 ContractWriteRejected 让调用方确定性
   失败，同时写事件让审计能证明"曾有人试图越界"。

文件系统权限（只读 chattr / 提交校验）属于部署层，由 CI 的预提交钩子复用
check_staged_contract_paths() 实现，不在此模块内做 OS 级 chmod（跨平台不稳）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, List, Optional
import time

from quant_swarm.core import events as flow_events
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

# 冻结的契约层文件名（basename 匹配，不依赖具体 skill 目录）
CONTRACT_FILENAMES = frozenset({"SKILL.md", "spec.yaml", "golden_cases.yaml"})
# 唯一被允许写契约的 actor（人工 ADR）
HUMAN_ADR_ACTOR = "human_adr"


class ContractWriteRejected(PermissionError):
    """自动机制试图写契约层——确定性拒绝。"""


class ContractGuard:
    """契约写入守卫。

    用法：
        guard = ContractGuard(event_log)
        guard.assert_contract_writable("skills/codegen/SKILL.md", actor="reflector")
        # → 抛 ContractWriteRejected + 写 contract_write_rejected
    """

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG

    @staticmethod
    def is_contract_path(path: str) -> bool:
        """路径 basename 是否命中冻结契约文件。"""
        return Path(str(path)).name in CONTRACT_FILENAMES

    def assert_contract_writable(
            self, path: str, *, actor: str,
            adr_ref: str = "", reason: str = "") -> None:
        """断言某 actor 可写契约路径。

        - 非契约文件（如 LEARNINGS.md）：直接放行。
        - 契约文件 + actor=human_adr + 非空 adr_ref：放行（人工 ADR 通道）。
        - 其余：写拒绝事件 + 抛 ContractWriteRejected。
        """
        if not self.is_contract_path(path):
            return
        human_ok = (actor == HUMAN_ADR_ACTOR and bool(adr_ref))
        if human_ok:
            return
        payload = {
            "path": str(path),
            "basename": Path(str(path)).name,
            "actor": str(actor),
            "adr_ref": adr_ref,
            "reason": reason or "自动机制不得写契约层",
            "rejected_at": time.time(),
        }
        self.event_log.append(flow_events.CONTRACT_WRITE_REJECTED, payload)
        raise ContractWriteRejected(
            f"契约文件 {path} 不允许由 actor={actor} 写入"
            f"（需 {HUMAN_ADR_ACTOR} + adr_ref）"
        )

    def log_hash_mismatch(self, skill_id: str, *, expected: str,
                          actual: str, source: str = "spec.yaml") -> None:
        """记录契约哈希不匹配（registry 侧也会抛 SpecError，这里补一条审计）。"""
        self.event_log.append(flow_events.CONTRACT_HASH_MISMATCH, {
            "skill_id": skill_id,
            "expected": expected,
            "actual": actual,
            "source": source,
            "detected_at": time.time(),
        })


def check_staged_contract_paths(
        paths: Iterable[str], *, allowed_adr_refs: Optional[Iterable[str]] = None
) -> List[str]:
    """提交校验（供 CI 预提交钩子复用）。

    返回需要人工复核的契约路径列表；空列表表示可提交。
    逻辑：任何契约文件变更都必须有对应 ADR；本函数做静态检查，不写事件
    （CI 环境未必有运行时 EventLog）。
    """
    adr_refs = set(allowed_adr_refs or [])
    flagged: List[str] = []
    for path in paths:
        if ContractGuard.is_contract_path(path) and not adr_refs:
            flagged.append(str(path))
    return flagged
