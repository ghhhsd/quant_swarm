"""产物身份与元数据（中立包）。

产物 = 研究侧唯一的输入。身份由 (name, caliber, content_hash, builder_version)
派生，version 不可手写——因此口径/内容/构建器任一变化必然产生新版本，
不存在「同版本内容不同」的静默漂移。
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Tuple
import hashlib
import json


class Provenance(str, Enum):
    """产物来源性质。探索态不得计入 N / 进基线 / 晋升。"""

    PUBLISHED = "published"
    EXPLORATORY = "exploratory"


@dataclass(frozen=True)
class QualityManifest:
    """随产物交付的质量声明：研究侧只消费声明，不自行校验数据源。"""

    field_coverage: Dict[str, float] = field(default_factory=dict)
    known_gaps: Tuple[str, ...] = ()
    notes: str = ""

    def to_dict(self) -> dict:
        return {
            "field_coverage": dict(self.field_coverage),
            "known_gaps": list(self.known_gaps),
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "QualityManifest":
        return cls(
            field_coverage=dict(data.get("field_coverage", {})),
            known_gaps=tuple(data.get("known_gaps", ())),
            notes=data.get("notes", ""),
        )


@dataclass(frozen=True)
class DataArtifact:
    """数据产物元数据（不含任何路径/布局信息）。"""

    name: str
    version: str
    caliber: Tuple[Tuple[str, str], ...]
    contract_hash: str
    content_hash: str
    builder_version: str
    n_rows: int
    n_dates: int
    n_assets: int
    date_range: Tuple[str, str]
    pit_columns: Tuple[str, ...] = ()
    provenance: Provenance = Provenance.PUBLISHED
    quality: QualityManifest = field(default_factory=QualityManifest)
    created_at: str = ""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "caliber": [list(kv) for kv in self.caliber],
            "contract_hash": self.contract_hash,
            "content_hash": self.content_hash,
            "builder_version": self.builder_version,
            "n_rows": self.n_rows,
            "n_dates": self.n_dates,
            "n_assets": self.n_assets,
            "date_range": list(self.date_range),
            "pit_columns": list(self.pit_columns),
            "provenance": self.provenance.value,
            "quality": self.quality.to_dict(),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "DataArtifact":
        return cls(
            name=data["name"],
            version=data["version"],
            caliber=tuple((k, v) for k, v in data.get("caliber", [])),
            contract_hash=data["contract_hash"],
            content_hash=data["content_hash"],
            builder_version=data["builder_version"],
            n_rows=int(data["n_rows"]),
            n_dates=int(data["n_dates"]),
            n_assets=int(data["n_assets"]),
            date_range=tuple(data.get("date_range", ("", ""))),
            pit_columns=tuple(data.get("pit_columns", ())),
            provenance=Provenance(data.get("provenance", Provenance.PUBLISHED.value)),
            quality=QualityManifest.from_dict(data.get("quality", {})),
            created_at=data.get("created_at", ""),
        )


def derive_version(name: str, caliber: Tuple[Tuple[str, str], ...],
                   content_hash: str, builder_version: str,
                   provenance: Provenance) -> str:
    """由身份派生版本号（不可手写、不可复用）。

    provenance 进身份：探索态与正式态不可能共享版本号，探索态产物无法原地转正。
    """
    payload = {
        "name": name,
        "caliber": sorted([list(kv) for kv in caliber]),
        "content_hash": content_hash,
        "builder_version": builder_version,
        "provenance": Provenance(provenance).value,
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]
    return f"v-{digest}"
