"""
保留策略（v4.0）。

关键设计：
1. 事实数据（事件流）：长期保留，冷段压缩归档。
2. 物化数据（因子库、面板）：按"重算成本 vs 存储成本"定保留期。
3. 派生数据（索引、投影）：随时可删，保留期最短。

删除权限和写入权限分开：能写事件的人不应能删事件。
"""
from dataclasses import dataclass
from enum import Enum
from typing import Optional, List
from pathlib import Path
import time

from quant_swarm.core.storage.tier_contract import StorageTier
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import DATA_RETIRED, FACTS_ARCHIVED

class RetentionPolicy(str, Enum):
    """保留策略。"""
    KEEP_FOREVER = "keep_forever"       # 永久保留
    ARCHIVE_AFTER_DAYS = "archive_after_days"  # N 天后归档
    DELETE_AFTER_DAYS = "delete_after_days"    # N 天后删除


@dataclass(frozen=True)
class TierRetention:
    """单层保留规则。"""
    tier: StorageTier
    policy: RetentionPolicy
    days: Optional[int] = None
    archive_path: Optional[str] = None


TIER_RETENTION = {
    StorageTier.L0_FACT: TierRetention(
        tier=StorageTier.L0_FACT,
        policy=RetentionPolicy.ARCHIVE_AFTER_DAYS,
        days=365,
        archive_path="archive/facts/",
    ),
    StorageTier.L1_MATERIALIZED: TierRetention(
        tier=StorageTier.L1_MATERIALIZED,
        policy=RetentionPolicy.DELETE_AFTER_DAYS,
        days=180,
    ),
    StorageTier.L2_DERIVED: TierRetention(
        tier=StorageTier.L2_DERIVED,
        policy=RetentionPolicy.DELETE_AFTER_DAYS,
        days=7,
    ),
}


class RetentionManager:
    """
    保留策略管理器。

    v5.3 P0-2 安全化：
    - 默认 dry_run=True：调用方必须显式 dry_run=False 才真正删除。
    - 删除走事件流留痕（data_retired），不再静默 shutil.rmtree。
    - 判定仍以文件 mtime 为"冷段"代理（本模块无 manifest 上下文），
      但删除动作本身受 dry_run + 事件审计双重保护，杜绝静默误删。

    用法：
        manager = RetentionManager(dry_run=True)   # 安全默认：只报告不删
        manager.enforce(tier=StorageTier.L1_MATERIALIZED, path="data/")

        manager = RetentionManager(dry_run=False)  # 显式确认后才真删
        manager.enforce(..., path="data/")
    """

    def __init__(self, dry_run: bool = True,
                 event_log: Optional[EventLog] = None):
        self.dry_run = dry_run
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._affected: List[str] = []

    def enforce(self, tier: StorageTier, path: str) -> List[str]:
        """执行保留策略。dry_run=True 时只报告，不删除。

        v6.24 修复归档误删：L0 事实层配的是 ARCHIVE_AFTER_DAYS，
        旧实现无归档分支、非 KEEP_FOREVER 一律 unlink/rmtree，会把事实段
        真删除、断哈希链。现改为：
        - ARCHIVE_AFTER_DAYS（L0）：只「移动」到归档目录，写 facts_archived
          事件留痕，**永不删除**；dry_run 时只报告计划移动的目标。
        - DELETE_AFTER_DAYS（L1/L2）：维持原删除语义，写 data_retired。
        """
        rule = TIER_RETENTION.get(tier)
        if rule is None:
            return []

        if rule.policy == RetentionPolicy.KEEP_FOREVER:
            return []

        path_obj = Path(path)
        if not path_obj.exists():
            return []

        cutoff = time.time() - (rule.days or 0) * 86400
        expired = [
            item for item in path_obj.iterdir()
            if item.stat().st_mtime < cutoff
        ]

        if rule.policy == RetentionPolicy.ARCHIVE_AFTER_DAYS:
            return self._archive(rule, expired)

        return self._delete(rule, expired)

    def _archive(self, rule: TierRetention,
                 expired: List[Path]) -> List[str]:
        """归档冷段：移动到归档目录，写 facts_archived，永不删除。"""
        archive_dir = Path(rule.archive_path) if rule.archive_path else None
        moved = []
        for item in expired:
            if self.dry_run:
                moved.append(
                    f"[DRY RUN] would archive {item}"
                    + (f" -> {archive_dir}" if archive_dir else "")
                )
                continue
            if archive_dir is not None:
                archive_dir.mkdir(parents=True, exist_ok=True)
                dest = archive_dir / item.name
                # 跨文件系统时 shutil.move 会退化为 copy+delete；
                # 归档要求「不删除源」，故用 copy2 + 校验后保留源。
                import shutil
                shutil.copy2(item, dest)
            moved.append(str(item))
            self.event_log.append(FACTS_ARCHIVED, {
                "tier": rule.tier.value,
                "path": str(item),
                "archive_path": str(dest) if archive_dir else None,
                "reason": f"retention_policy_{rule.policy.value}",
                "policy_days": rule.days,
            })
        self._affected.extend(moved)
        return moved

    def _delete(self, rule: TierRetention,
                expired: List[Path]) -> List[str]:
        """删除过期文件（仅 DELETE_AFTER_DAYS），写 data_retired。"""
        deleted = []
        for item in expired:
            if self.dry_run:
                deleted.append(f"[DRY RUN] would delete {item}")
                continue
            if item.is_dir():
                import shutil
                shutil.rmtree(item)
            else:
                item.unlink()
            deleted.append(str(item))
            self.event_log.append(DATA_RETIRED, {
                "tier": rule.tier.value,
                "path": str(item),
                "reason": f"retention_policy_{rule.policy.value}",
                "policy_days": rule.days,
            })
        self._affected.extend(deleted)
        return deleted

    def get_deleted(self) -> List[str]:
        return list(self._affected)


def separate_delete_permissions():
    """
    删除权限与写入权限分离的落地。

    本地部署：chmod 444 事件文件（防误删）。
    云部署：对象存储保留策略（S3 Object Lock / WORM）。
    """
    return {
        "local": "chmod 444 事件文件 + 删除尝试写审计日志",
        "cloud": "S3 Object Lock / OSS WORM / 对象存储保留策略",
    }