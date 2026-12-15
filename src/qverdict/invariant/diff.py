"""
递归 diff（含列表）。
"""
from typing import Any, Dict


class DiffResult:
    """Diff 结果。"""

    def __init__(self):
        self.missing: list = []
        self.extra: list = []
        self.changed: Dict[str, dict] = {}
        self.type_mismatch: Dict[str, dict] = {}

    def is_empty(self) -> bool:
        return (not self.missing and not self.extra
                and not self.changed and not self.type_mismatch)

    def to_dict(self) -> dict:
        return {
            "missing": self.missing,
            "extra": self.extra,
            "changed": self.changed,
            "type_mismatch": self.type_mismatch,
        }

    def __str__(self):
        parts = []
        if self.missing:
            parts.append(f"missing={self.missing}")
        if self.extra:
            parts.append(f"extra={self.extra}")
        if self.changed:
            parts.append(f"changed={list(self.changed.keys())}")
        if self.type_mismatch:
            parts.append(f"type_mismatch={list(self.type_mismatch.keys())}")
        return "; ".join(parts) if parts else "no diff"


def diff(expected: Any, actual: Any,
         prefix: str = "") -> DiffResult:
    result = DiffResult()
    _diff_recursive(expected, actual, prefix, result)
    return result


def _diff_recursive(expected: Any, actual: Any,
                    prefix: str, result: DiffResult) -> None:
    path = prefix or "<root>"

    if type(expected) != type(actual):
        if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
            pass
        else:
            result.type_mismatch[path] = {
                "expected_type": type(expected).__name__,
                "actual_type": type(actual).__name__,
                "expected_value": expected,
                "actual_value": actual,
            }
            return

    if isinstance(expected, dict):
        expected_keys = set(expected.keys())
        actual_keys = set(actual.keys())
        for k in expected_keys - actual_keys:
            result.missing.append(f"{prefix}.{k}" if prefix else k)
        for k in actual_keys - expected_keys:
            result.extra.append(f"{prefix}.{k}" if prefix else k)
        for k in expected_keys & actual_keys:
            _diff_recursive(
                expected[k], actual[k],
                f"{prefix}.{k}" if prefix else k,
                result,
            )
        return

    if isinstance(expected, (list, tuple)):
        if len(expected) != len(actual):
            result.changed[path] = {
                "reason": "length_mismatch",
                "expected_len": len(expected),
                "actual_len": len(actual),
                "missing": [e for e in expected if e not in actual],
                "extra": [a for a in actual if a not in expected],
            }
            return
        for i, (e, a) in enumerate(zip(expected, actual)):
            _diff_recursive(e, a, f"{prefix}[{i}]", result)
        return

    if expected != actual:
        result.changed[path] = {
            "expected": expected,
            "actual": actual,
        }