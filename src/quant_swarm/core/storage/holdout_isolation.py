"""
Holdout 物理隔离（v4.0）。

关键设计：
1. holdout 数据放独立目录/独立存储桶，权限上对主链进程不可读。
2. 前向模拟盘的中间结果同样隔离。
3. 访问 holdout 的每一次读取都写事件（谁、何时、读了哪个分区）。
4. 防合谋与防泄漏在存储层的落点。
"""
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Dict, Any

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import HOLDOUT_ACCESS

@dataclass
class HoldoutAccessRecord:
    """holdout 访问记录。"""
    requester: str
    partition: str
    timestamp: float
    granted: bool
    reason: Optional[str] = None


class HoldoutVault:
    """
    Holdout 保险库。

    用法：
        vault = HoldoutVault("/secure/holdout/")
        df = vault.read("date=2025-01-01", requester="final_eval")
        # 每次读取都写事件
    """

    def __init__(self, holdout_dir: str,
                 allowed_requesters: Optional[list] = None,
                 event_log: Optional[EventLog] = None):
        self.holdout_dir = Path(holdout_dir)
        self.holdout_dir.mkdir(parents=True, exist_ok=True)
        self.allowed_requesters = set(
            allowed_requesters or ["final_eval", "audit"]
        )
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def read(self, partition: str, requester: str) -> Optional[Any]:
        """
        读取 holdout 分区。

        - 只有 allowed_requesters 中的 requester 能读。
        - 每次读取都写事件（谁、何时、读了哪个分区）。
        """
        import polars as pl

        granted = requester in self.allowed_requesters
        record = HoldoutAccessRecord(
            requester=requester,
            partition=partition,
            timestamp=time.time(),
            granted=granted,
            reason=None if granted else "requester_not_allowed",
        )
        self.event_log.append(HOLDOUT_ACCESS, {
            "requester": record.requester,
            "partition": record.partition,
            "timestamp": record.timestamp,
            "granted": record.granted,
            "reason": record.reason,
        })

        if not granted:
            return None

        path = self.holdout_dir / partition / "data.parquet"
        if not path.exists():
            return None
        return pl.read_parquet(path)

    def get_access_log(self) -> list:
        """获取所有访问记录。"""
        return self.event_log.query("holdout_access")


def setup_physical_isolation(holdout_dir: str,
                             main_process_user: str = "quant",
                             holdout_user: str = "holdout") -> Dict[str, str]:
    """
    设置物理隔离（Linux）。

    步骤：
    1. 创建独立用户 holdout。
    2. holdout 目录 owner = holdout_user，权限 700。
    3. 主进程用户 quant 不能读（不在 holdout 组，权限 700 下无读权限）。
    4. 容器部署时用独立挂载 + 独立凭证。

    返回：配置说明。
    """
    return {
        "holdout_dir": holdout_dir,
        "main_process_user": main_process_user,
        "holdout_user": holdout_user,
        "steps": [
            f"useradd {holdout_user}",
            f"chown {holdout_user}:{holdout_user} {holdout_dir}",
            f"chmod 700 {holdout_dir}",
            "# 主进程 quant 不在 holdout 组，无法读 700 目录",
        ],
    }