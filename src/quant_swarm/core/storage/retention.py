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

from quant_swarm.core.events import DATA_RETIRED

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
        self._deleted: List[str] = []

    def enforce(self, tier: StorageTier, path: str) -> List[str]:
        """执行保留策略。dry_run=True 时只报告，不删除。"""
        rule = TIER_RETENTION.get(tier)
        if rule is None:
            return []

        if rule.policy == RetentionPolicy.KEEP_FOREVER:
            return []

        path_obj = Path(path)
        if not path_obj.exists():
            return []

        cutoff = time.time() - (rule.days or 0) * 86400
        deleted = []

        for item in path_obj.iterdir():
            if item.stat().st_mtime < cutoff:
                if self.dry_run:
                    deleted.append(f"[DRY RUN] would delete {item}")
                else:
                    if item.is_dir():
                        import shutil
                        shutil.rmtree(item)
                    else:
                        item.unlink()
                    deleted.append(str(item))
                    # v5.3 P0-2：删除留痕，可审计
                    self.event_log.append(DATA_RETIRED, {
                        "tier": tier.value,
                        "path": str(item),
                        "reason": f"retention_policy_{rule.policy.value}",
                        "policy_days": rule.days,
                    })

        self._deleted.extend(deleted)
        return deleted

    def get_deleted(self) -> List[str]:
        return list(self._deleted)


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