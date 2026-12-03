"""
事件流分段 + 链头（v4.0）。

关键设计：
1. 按 run 或时间窗切不可变段文件（segment_{start_seq:08d}_{end_seq:08d}.jsonl）。
2. 段内单写者、段间无锁。
3. 链头 _chain_head.json：最新段、末事件哈希、累计计数。
4. 验链默认只验"链头连续性 + 各段内部自洽"，全量深验降为定期任务。
5. 跨段事件顺序由 max_committed_seq 保证。

段文件命名：segment_{start_seq:08d}_{end_seq:08d}.jsonl
链头结构：
    {
        "max_committed_seq": 12345,
        "latest_segment": "segment_12300_12345.jsonl",
        "latest_event_hash": "abc...",
        "n_segments": 5,
        "updated_at": 1234567890.0
    }
"""
import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Optional, Dict, Any


@dataclass
class ChainHead:
    """链头。"""
    max_committed_seq: int
    latest_segment: str
    latest_event_hash: str
    n_segments: int
    updated_at: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ChainHead":
        return cls(**d)


class SegmentLog:
    """
    分段事件日志。

    用法：
        log = SegmentLog("events_dir/", segment_size=1000)
        event = log.append("test", {"a": 1})
    """

    def __init__(self, path: str = "events_dir",
                 segment_size: int = 1000,
                 memory_lock: Optional[threading.Lock] = None):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self.segment_size = segment_size
        self._lock = memory_lock or threading.Lock()
        self._chain_head = self._load_chain_head()
        self._current_segment_events = 0

    def _load_chain_head(self) -> ChainHead:
        """加载链头。"""
        head_path = self.path / "_chain_head.json"
        if not head_path.exists():
            return ChainHead(
                max_committed_seq=0,
                latest_segment="",
                latest_event_hash="GENESIS",
                n_segments=0,
                updated_at=0.0,
            )
        with open(head_path, "r", encoding="utf-8") as f:
            return ChainHead.from_dict(json.load(f))

    def _save_chain_head(self, head: ChainHead) -> None:
        """保存链头（原子写）。"""
        head_path = self.path / "_chain_head.json"
        tmp_path = head_path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(head.to_dict(), sort_keys=True),
            encoding="utf-8",
        )
        os.replace(tmp_path, head_path)

    def _next_segment_path(self, start_seq: int) -> Path:
        """下一个段文件路径。"""
        end_seq = start_seq + self.segment_size - 1
        return self.path / f"segment_{start_seq:08d}_{end_seq:08d}.jsonl"

    def append(self, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """追加事件。"""
        with self._lock:
            seq = self._chain_head.max_committed_seq + 1

            # 判断是否需要开新段
            need_new_segment = (
                    self._current_segment_events == 0
                    or self._current_segment_events >= self.segment_size
            )
            if need_new_segment:
                start_seq = seq
                segment_path = self._next_segment_path(start_seq)
                self._current_segment_events = 0
            else:
                segment_path = self.path / self._chain_head.latest_segment

            # 构造事件
            event = {
                "seq": seq,
                "event_type": event_type,
                "payload": payload,
                "timestamp": time.time(),
                "prev_hash": self._chain_head.latest_event_hash,
            }
            # v5.3 P1-3：content_hash 与 EventLog 的 ChainVerifier.compute_hash
            # 统一——只覆盖 {event_type, payload, timestamp, prev_hash}，
            # 不含 seq。这样两套事件流的事实源哈希可互相校验，消除
            # "SegmentLog 写的事件 EventLog 验不出来"的裂缝。
            from quant_swarm.core.event_log.chain_verifier import ChainVerifier
            from quant_swarm.core.event_log.event import Event
            _canonical = Event(
                event_type=event_type,
                payload=payload,
                timestamp=event["timestamp"],
                prev_hash=event["prev_hash"],
                content_hash="",
            )
            event["content_hash"] = ChainVerifier.compute_hash(_canonical)

            # 写入段文件
            with open(segment_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass

            self._current_segment_events += 1

            # 更新链头
            self._chain_head = ChainHead(
                max_committed_seq=seq,
                latest_segment=segment_path.name,
                latest_event_hash=event["content_hash"],
                n_segments=self._count_segments(),
                updated_at=time.time(),
            )
            self._save_chain_head(self._chain_head)
            return event

    def _count_segments(self) -> int:
        return len(list(self.path.glob("segment_*.jsonl")))

    def get_chain_head(self) -> ChainHead:
        return self._chain_head

    def query(self, event_type: Optional[str] = None) -> List[Dict[str, Any]]:
        """查询事件。"""
        events = []
        for segment_path in sorted(self.path.glob("segment_*.jsonl")):
            with open(segment_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    ev = json.loads(line)
                    if event_type is None or ev["event_type"] == event_type:
                        events.append(ev)
        return events

    def verify_chain(self, deep: bool = False) -> List[str]:
        """
        验链。

        - 浅验：链头连续性 + 各段内部自洽。
        - 深验：全量按 seq 排序，验证每条的 prev_hash 与 content_hash。
        """
        errors = []

        # 1) 链头连续性
        segments = sorted(self.path.glob("segment_*.jsonl"))
        if not segments:
            return errors

        # 验证段序号连续
        expected_start = 1
        for seg in segments:
            parts = seg.stem.split("_")
            if len(parts) != 3:
                errors.append(f"段文件名格式错误: {seg.name}")
                continue
            start_seq = int(parts[1])
            end_seq = int(parts[2])
            if start_seq != expected_start:
                errors.append(
                    f"段 {seg.name} 起始序号 {start_seq} "
                    f"不连续（期望 {expected_start}）"
                )
            expected_start = end_seq + 1

        # 2) 各段内部自洽
        for seg in segments:
            errors.extend(self._verify_segment(seg))

        # 3) 深验
        if deep:
            errors.extend(self._verify_deep(segments))

        return errors

    def _verify_segment(self, segment_path: Path) -> List[str]:
        """段内部自洽。"""
        from quant_swarm.core.event_log.chain_verifier import ChainVerifier
        from quant_swarm.core.event_log.event import Event
        errors = []
        prev_hash = None
        with open(segment_path, "r", encoding="utf-8") as f:
            for i, line in enumerate(f):
                line = line.strip()
                if not line:
                    continue
                ev = json.loads(line)
                # v5.3 P1-3：content_hash 校验与 append 统一走
                # ChainVerifier.compute_hash（只覆盖 event_type/payload/
                # timestamp/prev_hash，不含 seq）。
                _canonical = Event(
                    event_type=ev["event_type"],
                    payload=ev["payload"],
                    timestamp=ev["timestamp"],
                    prev_hash=ev["prev_hash"],
                    content_hash="",
                )
                expected_hash = ChainVerifier.compute_hash(_canonical)
                if expected_hash != ev["content_hash"]:
                    errors.append(
                        f"{segment_path.name} 第 {i} 行 content_hash 不匹配"
                    )
                # 验证 prev_hash 链
                if prev_hash is not None and ev["prev_hash"] != prev_hash:
                    errors.append(
                        f"{segment_path.name} 第 {i} 行 prev_hash 不匹配"
                    )
                prev_hash = ev["content_hash"]
        return errors

    def _verify_deep(self, segments: List[Path]) -> List[str]:
        """全量深验。"""
        errors = []
        all_events = []
        for seg in segments:
            with open(seg, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        all_events.append(json.loads(line))

        all_events.sort(key=lambda e: e["seq"])
        prev_hash = "GENESIS"
        for i, ev in enumerate(all_events):
            if ev["prev_hash"] != prev_hash:
                errors.append(
                    f"seq {ev['seq']} 的 prev_hash 不匹配"
                )
            prev_hash = ev["content_hash"]
        return errors

    def clean_staging(self) -> None:
        """清理残留 staging（如果有）。"""
        pass