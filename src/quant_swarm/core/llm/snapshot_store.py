"""快照存储（v5.2：append-only，本地文件实现）。

关键设计：
1. append-only：只追加，不修改。
2. 本地文件实现，生产替换为对象存储（S3/MinIO）。
3. 事件流只记引用路径，不记完整内容。
"""
import json
from pathlib import Path
from typing import Any, Dict, Optional
import time
import uuid


class SnapshotStore:
    """快照存储（append-only）。"""

    def __init__(self, base_dir: str = ".snapshots"):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def put_request(self, fingerprint: str,
                    request: Dict[str, Any]) -> str:
        """保存请求快照，返回引用路径。"""
        ref = self._write(fingerprint, "req", request)
        return ref

    def put_response(self, fingerprint: str,
                     response: Dict[str, Any]) -> str:
        """保存响应快照，返回引用路径。"""
        ref = self._write(fingerprint, "resp", response)
        return ref

    def _write(self, fingerprint: str, kind: str,
               payload: Dict[str, Any]) -> str:
        """追加写入（不修改已有文件）。"""
        ts = int(time.time() * 1000)
        unique = uuid.uuid4().hex[:8]
        path = self.base_dir / f"{fingerprint}_{kind}_{ts}_{unique}.json"
        with open(path, "x", encoding="utf-8") as f:   # "x" 模式：不存在才创建
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return str(path)

    def load(self, ref: str) -> Dict[str, Any]:
        """加载快照。"""
        with open(ref, "r", encoding="utf-8") as f:
            return json.load(f)