"""快照存储（v5.1：本地文件实现，生产替换为对象存储）。"""
import json
import os
from pathlib import Path
from typing import Any, Dict


class SnapshotStore:
    """快照存储。"""

    def __init__(self, base_dir: str = ".snapshots"):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def save(self, fingerprint: str, request: Dict, response: Dict) -> str:
        """保存快照，返回引用路径。"""
        path = self.base_dir / f"{fingerprint}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"request": request, "response": response},
                      f, ensure_ascii=False, indent=2)
        return str(path)

    def load(self, ref: str) -> Dict:
        with open(ref, "r", encoding="utf-8") as f:
            return json.load(f)