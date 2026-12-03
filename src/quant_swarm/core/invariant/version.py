"""
版本锚定（版本号 + 哈希）。
"""
from dataclasses import dataclass
from quant_swarm.core.invariant.hash import compute_hash


@dataclass(frozen=True)
class InvariantVersion:
    """不变核心版本锚定。"""
    version: str
    content_hash: str

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "content_hash": self.content_hash,
        }

    def verify(self, core: dict) -> bool:
        if core.get("version") != self.version:
            return False
        actual_hash = compute_hash(core)
        return actual_hash == self.content_hash


def create_version(core: dict) -> InvariantVersion:
    return InvariantVersion(
        version=core.get("version", "unknown"),
        content_hash=compute_hash(core),
    )