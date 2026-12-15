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

from qledger.hash import compute_hash
from qverdict.invariant.diff import diff, DiffResult
from qverdict.invariant.violation import InvariantViolation
from qverdict.invariant.version import InvariantVersion, create_version
from qledger.event_log import SqliteEventLog

from qledger.events import INVARIANT_ACCESSED, INVARIANT_VIOLATION

class InvariantRegistry:
    """不变核心注册表。"""

    def __init__(self,
                 core: Optional[dict] = None,
                 *,
                 event_log: SqliteEventLog):
        # Q90 G3：模块级 import core.config 会经 quant_swarm/__init__ →
        # core.__init__ → core.invariant shim 回到本模块，构成 import 时循环
        # （与 judge_lineage 同类；core.config 自身也用函数内延迟 import hash）。
        # 仅在缺省 core 时取冻结常量，保持既有语义与零副作用。
        if core is None:
            from quant_swarm.core.config import INVARIANT_CORE
            core = INVARIANT_CORE
        self._core = copy.deepcopy(core)
        self._version = create_version(self._core)
        self._hash = self._version.content_hash
        self.event_log = event_log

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