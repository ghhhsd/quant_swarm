"""
InvariantRegistry（只读访问 + 篡改检测）。

关键设计：
1. 深拷贝返回。
2. 版本号 + 内容哈希双重锚定。
3. assert_unchanged 先类型检查，再值检查。
4. diff 递归到列表。
5. 访问可审计（可选 governance_context）。
"""
import copy
from typing import Any, Dict, Optional

from quant_swarm.core.config import INVARIANT_CORE
from quant_swarm.core.invariant.hash import compute_hash
from quant_swarm.core.invariant.diff import diff, DiffResult
from quant_swarm.core.invariant.violation import InvariantViolation
from quant_swarm.core.invariant.version import InvariantVersion, create_version
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import INVARIANT_ACCESSED, INVARIANT_VIOLATION

class InvariantRegistry:
    """不变核心注册表。"""

    def __init__(self,
                 core: Optional[dict] = None,
                 event_log: Optional[EventLog] = None):
        # 兼容调用方 InvariantRegistry(event_log) 的单参数用法：
        # 若首个参数是事件日志对象（而非 core dict），视为 event_log。
        # v6.28：事件日志后端已从单一 EventLog 扩展为 EventLog / SqliteEventLog
        # / LazySqliteEventLog 三者，故不再用 isinstance(core, EventLog) 窄判，
        # 改为鸭子类型——有 append 方法且非 dict 即视为事件日志（dict 走 core）。
        if event_log is None and not isinstance(core, dict) \
                and hasattr(core, "append"):
            event_log = core
            core = None
        self._core = copy.deepcopy(core or INVARIANT_CORE)
        self._version = create_version(self._core)
        self._hash = self._version.content_hash
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def get(self, log_access: bool = True,
            governance_context: Optional[Dict[str, Any]] = None
            ) -> Dict[str, Any]:
        if log_access:
            payload = {
                "version": self._version.version,
                "hash": self._hash,
            }
            if governance_context:
                payload["governance_context"] = governance_context
            self.event_log.append(INVARIANT_ACCESSED, payload)
        return copy.deepcopy(self._core)

    def get_version(self) -> str:
        return self._version.version

    def get_hash(self) -> str:
        return self._hash

    def get_version_info(self) -> InvariantVersion:
        return self._version

    def get_section(self, section: str) -> Dict[str, Any]:
        if section not in self._core:
            raise KeyError(f"不变核心没有 section: {section}")
        return copy.deepcopy(self._core[section])

    def assert_unchanged(self, candidate: Dict[str, Any],
                         governance_context: Optional[Dict[str, Any]] = None
                         ) -> None:
        candidate_hash = compute_hash(candidate)
        if candidate_hash == self._hash:
            return

        diff_result = diff(self._core, candidate)
        violation = InvariantViolation(
            message=f"不变核心被篡改（期望哈希 {self._hash[:12]}，"
                    f"实际 {candidate_hash[:12]}）",
            expected_hash=self._hash,
            actual_hash=candidate_hash,
            diff_result=diff_result,
        )
        payload = violation.to_dict()
        if governance_context:
            payload["governance_context"] = governance_context
        self.event_log.append(INVARIANT_VIOLATION, payload)
        raise violation

    def is_unchanged(self, candidate: Dict[str, Any]) -> bool:
        return compute_hash(candidate) == self._hash

    def verify_version(self) -> bool:
        return self._version.verify(self._core)