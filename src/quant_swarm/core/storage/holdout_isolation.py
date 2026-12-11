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

    安全边界（v6.24 明确）：
    - `allowed_requesters` 是**应用层**防线（进程内字符串白名单），
      防的是"业务代码误传 requester"，不防"恶意进程伪造 requester"。
    - 真正的物理隔离（主链进程读不到 holdout 目录）是**部署层**职责，
      见 `setup_physical_isolation`。二者叠加才构成完整隔离。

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

        # 空/非字符串 requester 一律拒绝（不进入白名单判断）
        granted = (
            isinstance(requester, str)
            and bool(requester)
            and requester in self.allowed_requesters
        )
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
    设置 holdout 目录的物理隔离。

    诚实边界（v6.24 补）：真正的进程级隔离依赖操作系统用户/组权限
    （chown + chmod 700），这是**部署层**职责，无法在纯 Python 库内强制，
    且本项目当前运行于 Windows（win32），`os.chmod` 的 POSIX 语义不可用。

    - POSIX 平台：尝试用 os.chmod 把目录权限收紧到 700（仅属主可读）。
      是否真的"主进程用户读不到"取决于部署时是否按不同用户运行主链
      与 holdout 进程——这一步必须由部署脚本完成，本函数只落地目录权限。
    - Windows / 权限不足：返回 `enforced=False` + 明确的未落地说明，
      而不是假装已隔离。调用方据此决定是否阻止进入生产。

    返回：配置说明与执行结果（含 enforced 标志）。
    """
    result: Dict[str, str] = {
        "holdout_dir": holdout_dir,
        "main_process_user": main_process_user,
        "holdout_user": holdout_user,
        "enforced": "false",
    }
    path = Path(holdout_dir)
    try:
        if not path.exists():
            path.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            result["note"] = (
                "Windows 不支持 POSIX chmod 语义；物理隔离需在部署层用"
                "独立凭证/独立挂载实现，本函数不落地。"
            )
            return result
        # POSIX：收紧到 700（仅属主可读写执行）。
        os.chmod(path, 0o700)
        result["enforced"] = "true"
        result["mode"] = "700"
        result["note"] = (
            "目录权限已收紧为 700；真正的跨用户隔离仍需部署层以不同用户"
            "运行主链与 holdout 进程（chown holdout:holdout）。"
        )
    except OSError as e:
        result["enforced"] = "false"
        result["note"] = f"权限落地失败: {e}"
    return result