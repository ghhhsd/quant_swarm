"""顶层运行身份（一次顶层 run 一条声明）。

为什么需要：此前 `RESEARCH_MODE_ENTERED` 由每次 `run_min_kernel` 写入，而
一次 `run_full` 会调用三次 kernel（自身一次 + shadow 一次 + ablation 一次），
于是"每 run 一条声明"不成立，下游无法用 `query_latest` 定位本次运行的身份。

本模块把"一次顶层运行"提升为一等公民：

- `run_id` 由本模块生成（uuid4 hex），**不用事件 id / content_hash**——
  `Event` 没有 event_id，content_hash 在写入前算不出来（Q40 坏处②）；
- 声明粒度 = 顶层 run，不是 kernel 调用；同一 run_id 重复声明幂等；
- mode 仍是统计身份的真相源（Q17 双态门控不动），`provenance` 由 mode
  派生而非单独存储（Q39②）；
- 窗口 / 数据指纹 / 构建器版本 / 过滤口径统一进声明（Q32/Q35/Q39，
  当前 `data_fingerprint` 取 panel.artifact_id，A′ 切主链路后改由 fused
  指纹填充，字段名不变）。

`run_id` 同时作为事件的 scope（`Event.SCOPE_FIELDS` 已含 run_id，进哈希链），
无需改 Event 结构或哈希链。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional

from quant_panel import ResearchMode, ResearchModeViolation
from quant_panel.artifact import Provenance


def _require_mode(mode: ResearchMode) -> ResearchMode:
    if not isinstance(mode, ResearchMode):
        raise ResearchModeViolation(
            f"mode 必须是 ResearchMode 枚举，实际 {type(mode).__name__}；"
            "禁止用裸字符串隐式切换模式"
        )
    return mode


@dataclass(frozen=True)
class RunIdentity:
    """冻结的顶层运行身份：一次顶层 run 一个，全链路下传。"""

    run_id: str
    mode: ResearchMode
    note: str = ""
    window_start: str = ""
    window_end: str = ""
    data_fingerprint: str = ""
    builder_version: str = ""
    drop_st: bool = True
    universe: str = ""

    def __post_init__(self) -> None:
        _require_mode(self.mode)
        if not str(self.run_id or "").strip():
            raise ValueError("run_id 不得为空：顶层运行身份必须有稳定 id")

    @property
    def provenance(self) -> str:
        """由 mode 派生（Q39②）：正式态=published，探索态=exploratory。"""
        return (Provenance.PUBLISHED.value if self.mode is ResearchMode.FORMAL
                else Provenance.EXPLORATORY.value)

    def _base_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "mode": self.mode.value,
            "note": self.note,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "data_fingerprint": self.data_fingerprint,
            "builder_version": self.builder_version,
            "drop_st": self.drop_st,
            "universe": self.universe,
            "provenance": self.provenance,
        }

    def identity_fingerprint(self) -> str:
        """整条声明的指纹（16 字符），与 ResearchRun.fingerprint 区分命名。

        覆盖全部维度（含 run_id）：声明本身是一次运行的身份，改动任一字段
        即新身份；进哈希链后不可事后抵赖。
        """
        return hashlib.sha256(
            json.dumps(self._base_dict(), sort_keys=True,
                       ensure_ascii=False).encode()
        ).hexdigest()[:16]

    def to_dict(self) -> Dict[str, Any]:
        return {**self._base_dict(),
                "identity_fingerprint": self.identity_fingerprint()}

    def scope(self) -> Dict[str, str]:
        """事件作用域（进哈希链，可 query(scope=...) 定位本次运行）。"""
        return {"run_id": self.run_id}

    @classmethod
    def create(
        cls,
        mode: ResearchMode,
        *,
        note: str = "",
        window_start: str = "",
        window_end: str = "",
        data_fingerprint: str = "",
        builder_version: str = "",
        drop_st: bool = True,
        universe: str = "",
        run_id: Optional[str] = None,
    ) -> "RunIdentity":
        """创建顶层身份；run_id 缺省由 uuid4 生成，调用方可显式钉 id。"""
        return cls(
            run_id=str(run_id or uuid.uuid4().hex),
            mode=mode,
            note=note,
            window_start=window_start,
            window_end=window_end,
            data_fingerprint=data_fingerprint,
            builder_version=builder_version,
            drop_st=drop_st,
            universe=universe,
        )


__all__ = ["RunIdentity"]
