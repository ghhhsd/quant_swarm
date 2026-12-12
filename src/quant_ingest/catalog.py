"""产物 catalog 与保留/回收（生产侧）。

产物 write-once 落盘后需要两件事：能被完整枚举（口径 / 规模 / 体积 / 创建时间 /
provenance），以及探索态堆积物有受审计的回收路径。已发布产物**永不进自动回收
计划**——正式研究结果的可复现性不能被 GC 破坏。

零 `quant_swarm` 依赖；事件经 `EventSink` 显式注入（缺注入即 `TypeError`）。
"""
import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional, Tuple

from quant_panel import (
    ArtifactNotFound, ArtifactPinned, DataArtifact, Provenance,
)
from quant_ingest.event_sink import EventSink
from quant_ingest.events import ARTIFACT_RETIRED
from quant_ingest.layout import DataLayout

ARTIFACT_DIRNAME = "artifacts"
_META_FILE = "artifact.json"


@dataclass(frozen=True)
class CatalogEntry:
    """catalog 的一行：产物元数据 + 物理规模（不含路径）。"""

    name: str
    version: str
    provenance: Provenance
    caliber: Tuple[Tuple[str, str], ...]
    contract_hash: str
    content_hash: str
    builder_version: str
    n_rows: int
    n_dates: int
    n_assets: int
    date_range: Tuple[str, str]
    size_bytes: int
    created_at: str

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"


@dataclass(frozen=True)
class ReclaimCandidate:
    name: str
    version: str
    provenance: Provenance
    created_at: str
    age_days: float
    reason: str

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"


@dataclass(frozen=True)
class ReclaimPlan:
    candidates: Tuple[ReclaimCandidate, ...]
    policy_days: int
    generated_at: str


@dataclass(frozen=True)
class ArtifactRetentionPolicy:
    """探索态产物保留期（天）。已发布产物不受此策略影响。"""

    exploratory_days: int = 30


def _parse_created_at(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class ArtifactCatalog:
    """枚举产物并按保留策略回收探索态产物。"""

    def __init__(self, layout: DataLayout, *, event_log: EventSink):
        self.layout = layout
        self.event_log = event_log
        self._root = Path(layout.root) / ARTIFACT_DIRNAME

    # ---------------- 枚举 ----------------
    def scan(self) -> Tuple[CatalogEntry, ...]:
        if not self._root.is_dir():
            return ()
        entries = []
        for name_dir in sorted(self._root.iterdir()):
            if not name_dir.is_dir():
                continue
            for version_dir in sorted(name_dir.iterdir()):
                if not (version_dir.is_dir()
                        and (version_dir / _META_FILE).exists()):
                    continue
                entries.append(self._entry(name_dir.name, version_dir))
        return tuple(entries)

    def entries(self, name: str) -> Tuple[CatalogEntry, ...]:
        return tuple(e for e in self.scan() if e.name == name)

    def get(self, name: str, version: str) -> CatalogEntry:
        version_dir = self._root / name / version
        if not (version_dir / _META_FILE).exists():
            raise ArtifactNotFound(f"产物不存在：{name}@{version}")
        return self._entry(name, version_dir)

    def _entry(self, name: str, version_dir: Path) -> CatalogEntry:
        artifact = DataArtifact.from_dict(
            json.loads((version_dir / _META_FILE).read_text(encoding="utf-8"))
        )
        size = sum(p.stat().st_size for p in version_dir.rglob("*")
                   if p.is_file())
        return CatalogEntry(
            name=artifact.name or name,
            version=artifact.version,
            provenance=artifact.provenance,
            caliber=artifact.caliber,
            contract_hash=artifact.contract_hash,
            content_hash=artifact.content_hash,
            builder_version=artifact.builder_version,
            n_rows=artifact.n_rows,
            n_dates=artifact.n_dates,
            n_assets=artifact.n_assets,
            date_range=artifact.date_range,
            size_bytes=size,
            created_at=artifact.created_at,
        )

    # ---------------- 保留 / 回收 ----------------
    def plan_reclaim(
        self, policy: ArtifactRetentionPolicy, *,
        pinned: Iterable[Tuple[str, str]] = (),
        now: Optional[datetime] = None,
    ) -> ReclaimPlan:
        """生成回收计划：只含超期的探索态产物。

        - 已发布产物永不进计划；
        - 缺 `created_at`（历史产物）不进计划——宁可不删，不猜时间；
        - `pinned` 中的候选版本硬拒（`ArtifactPinned`），不做静默跳过。
        """
        now_dt = now or datetime.now(timezone.utc)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        pinned_set = {(str(n), str(v)) for n, v in pinned}

        candidates = []
        for entry in self.scan():
            if entry.provenance != Provenance.EXPLORATORY:
                continue
            created = _parse_created_at(entry.created_at)
            if created is None:
                continue
            age_days = (now_dt - created).total_seconds() / 86400
            if age_days <= policy.exploratory_days:
                continue
            if (entry.name, entry.version) in pinned_set:
                raise ArtifactPinned(
                    f"产物 {entry.ref} 被钉住，不得回收"
                )
            candidates.append(ReclaimCandidate(
                name=entry.name,
                version=entry.version,
                provenance=entry.provenance,
                created_at=entry.created_at,
                age_days=round(age_days, 6),
                reason=f"exploratory_retention_{policy.exploratory_days}d",
            ))
        return ReclaimPlan(
            candidates=tuple(candidates),
            policy_days=policy.exploratory_days,
            generated_at=now_dt.isoformat(),
        )

    def apply(self, plan: ReclaimPlan, *,
              dry_run: bool = True) -> Tuple[str, ...]:
        """执行回收计划。dry_run=True（默认）只读计划，不删、不写事件。

        返回**实际回收**的 `name@version`；回收后打开即 `ArtifactNotFound`
        （无 tombstone、无软删除、无回退）。
        """
        if dry_run:
            return ()
        reclaimed = []
        for candidate in plan.candidates:
            target = self._root / candidate.name / candidate.version
            shutil.rmtree(target)
            self.event_log.append(ARTIFACT_RETIRED, {
                "name": candidate.name,
                "version": candidate.version,
                "provenance": candidate.provenance.value,
                "created_at": candidate.created_at,
                "age_days": candidate.age_days,
                "reason": candidate.reason,
                "policy_days": plan.policy_days,
            })
            reclaimed.append(candidate.ref)
        return tuple(reclaimed)
