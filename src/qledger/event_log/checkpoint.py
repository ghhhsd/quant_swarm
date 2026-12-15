"""EventLog 检查点与增量投影（v5.8 P1）。

背景：EventLog 是 append-only + 哈希链，FactorMemory / SessionManager /
SkillStateTracker 全部从事件流全量 rebuild()。事件量增长后重启成本线性上升。
本模块提供"快照 + 从位点增量回放"能力：

1. 检查点绑定写入时的事件总数 last_seq 与链尾哈希 last_hash；
2. 恢复时先对账（版本 / 位点 / 链哈希），任一不符确定性拒绝并留痕；
3. 对账通过后才 restore_state()，随后只把 events[last_seq:] 喂给 apply_event()；
4. 原事件日志与 append-only 语义完全不变，检查点只是可丢弃的加速结构。

设计纪律：检查点不可作为真相源，真相源永远是事件流；任何检查点损坏都
退化为全量 rebuild，而不是带着错误状态继续运行。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

CHECKPOINT_VERSION = 1
DEFAULT_CHECKPOINT_DIR = ".checkpoints"


class CheckpointError(RuntimeError):
    """检查点缺失、版本不符或位点/哈希对账失败。"""


@runtime_checkable
class Projection(Protocol):
    """可被检查点恢复的投影需实现这三个方法。"""
    def export_state(self) -> Dict[str, Any]: ...
    def restore_state(self, state: Dict[str, Any]) -> None: ...
    def apply_event(self, event) -> None: ...


@dataclass
class Checkpoint:
    version: int
    last_seq: int
    last_hash: str
    created_at: float
    projections: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    source_path: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "last_seq": self.last_seq,
            "last_hash": self.last_hash,
            "created_at": self.created_at,
            "projections": self.projections,
            "source_path": self.source_path,
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "Checkpoint":
        return cls(
            version=int(raw["version"]),
            last_seq=int(raw["last_seq"]),
            last_hash=str(raw["last_hash"]),
            created_at=float(raw.get("created_at", 0.0)),
            projections=dict(raw.get("projections") or {}),
            source_path=str(raw.get("source_path", "")),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> "Checkpoint":
        return cls.from_dict(json.loads(text))


class CheckpointStore:
    """检查点文件存储（每个 name 一个 JSON 文件）。"""

    def __init__(self, base_dir: str | Path):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, name: str) -> Path:
        if not name or "/" in name or "\\" in name or ".." in name:
            raise CheckpointError(f"非法检查点名称: {name!r}")
        return self.base_dir / f"{name}.json"

    def save(self, name: str, checkpoint: Checkpoint) -> Path:
        path = self.path_for(name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(checkpoint.to_json(), encoding="utf-8")
        tmp.replace(path)
        return path

    def load(self, name: str) -> Checkpoint:
        path = self.path_for(name)
        if not path.exists():
            raise CheckpointError(f"检查点不存在: {name}")
        try:
            return Checkpoint.from_json(path.read_text(encoding="utf-8"))
        except (ValueError, KeyError, TypeError) as e:
            raise CheckpointError(f"检查点损坏: {name}: {e}") from e

    def list_checkpoints(self) -> List["StoredCheckpoint"]:
        """列出所有已落盘检查点，按 last_seq 升序（旧→新）。"""
        result: List["StoredCheckpoint"] = []
        for path in self.base_dir.glob("*.json"):
            if path.name.startswith(".") or path.suffix != ".json":
                continue
            try:
                cp = Checkpoint.from_json(path.read_text(encoding="utf-8"))
            except (ValueError, KeyError, TypeError):
                # 损坏的检查点跳过（交给 load 时显式报错）
                continue
            result.append(StoredCheckpoint(
                name=path.stem, checkpoint=cp, path=path))
        result.sort(key=lambda s: (s.checkpoint.last_seq, s.checkpoint.created_at))
        return result

    def prune(self, keep: int) -> List[str]:
        """回收旧检查点，只保留最近 `keep` 个（按 last_seq），返回被删除的名字。

        红线纪律：只删检查点（可丢弃的加速结构），绝不触碰事件流。
        保留最近 keep 个是为了允许回滚到较新的位点；keep<=0 时保留 0 个（全删）。
        """
        if keep < 0:
            raise CheckpointError(f"keep 不能为负: {keep}")
        stored = self.list_checkpoints()
        removed: List[str] = []
        if len(stored) <= keep:
            return removed
        for item in stored[: len(stored) - keep]:
            try:
                item.path.unlink()
            except OSError:
                continue
            removed.append(item.name)
        return removed


@dataclass
class StoredCheckpoint:
    """检查点文件的元信息（名字 + 反序列化后的检查点 + 路径）。"""
    name: str
    checkpoint: Checkpoint
    path: Path


@dataclass
class AutoCheckpoint:
    """自动检查点调度器：事件数跨过阈值即落检查点，并回收旧快照。

    设计纪律（与 checkpoint 模块一致）：
    - 检查点只是可丢弃的加速结构，真相源永远是 append-only 事件流；
    - 触发是"惰性"的——调用方在 append 后调用 maybe_checkpoint()，由
      本调度器决定是否真正落盘（事件数未跨过 interval 阈值则不动作）；
    - 回收只删旧检查点文件，绝不改写事件流；保留最近 keep 个以便回滚。

    interval：相邻两次自动检查点之间的最小事件增量（条）。
    keep：检查点目录中最多保留的检查点数量（含刚写入的）。
    prefix：检查点命名前缀，实际名字为 {prefix}-{seq:06d}。
    """

    event_log: Any
    projections: Dict[str, Any] = field(default_factory=dict)
    interval: int = 100_000
    keep: int = 3
    prefix: str = "auto"
    _last_seq: int = field(default=0, init=False, repr=False)
    _counter: int = field(default=0, init=False, repr=False)

    def maybe_checkpoint(self) -> Optional[Checkpoint]:
        """若事件数跨过 interval 阈值，则写一个检查点并回收旧快照。

        返回本次写入的 Checkpoint；未到阈值返回 None。
        """
        current_seq = self.event_log.size()
        if current_seq - self._last_seq < self.interval:
            return None
        # 先推进位点再落检查点：create_checkpoint 内部会 append 一条
        # checkpoint_created 事件，若位点不先推进，该事件再触发本方法
        # 会造成无限递归（每次 append 都判定"跨阈值"）。
        self._last_seq = current_seq
        self._counter += 1
        name = f"{self.prefix}-{self._counter:06d}"
        cp = self.event_log.create_checkpoint(name, self.projections)
        self.event_log.checkpoint_store.prune(self.keep)
        return cp

    def reset(self) -> None:
        """重置位点（例如手动 create_checkpoint 后避免重复触发）。"""
        self._last_seq = self.event_log.size()


def default_checkpoint_dir(event_log_path: str) -> Path:
    """默认把检查点放在事件日志同级的 .checkpoints/ 目录。"""
    path = Path(event_log_path)
    if str(event_log_path) == ":memory:":
        return Path.cwd() / DEFAULT_CHECKPOINT_DIR
    return path.resolve().parent / DEFAULT_CHECKPOINT_DIR


def verify_checkpoint(checkpoint: Checkpoint, events: List[Any],
                      genesis_hash: str = "GENESIS") -> None:
    """对账检查点与当前事件流；失败抛 CheckpointError。"""
    if checkpoint.version != CHECKPOINT_VERSION:
        raise CheckpointError(
            f"检查点版本 {checkpoint.version} 不支持（需 {CHECKPOINT_VERSION}）")
    if checkpoint.last_seq < 0 or checkpoint.last_seq > len(events):
        raise CheckpointError(
            f"检查点位点 {checkpoint.last_seq} 越界（当前 {len(events)} 条事件）")
    expected = (events[checkpoint.last_seq - 1].content_hash
                if checkpoint.last_seq > 0 else genesis_hash)
    if checkpoint.last_hash != expected:
        raise CheckpointError(
            f"检查点链哈希不匹配: 记录 {checkpoint.last_hash}，"
            f"事件流 {expected}（可能被重写）")


def replay_from(checkpoint: Checkpoint, events: List[Any],
                projections: Dict[str, Projection]) -> int:
    """恢复投影状态并只回放 checkpoint 之后的事件，返回回放条数。"""
    missing = sorted(set(projections) - set(checkpoint.projections))
    if missing:
        raise CheckpointError(f"检查点缺少投影状态: {missing}")
    for name, projection in projections.items():
        projection.restore_state(checkpoint.projections[name])
        setter = getattr(projection, "set_replay_position", None)
        if callable(setter):
            setter(checkpoint.last_seq)
        for event in events[checkpoint.last_seq:]:
            projection.apply_event(event)
    return max(0, len(events) - checkpoint.last_seq)


__all__ = [
    "CHECKPOINT_VERSION", "DEFAULT_CHECKPOINT_DIR", "CheckpointError",
    "Projection", "Checkpoint", "CheckpointStore", "default_checkpoint_dir",
    "verify_checkpoint", "replay_from",
]
