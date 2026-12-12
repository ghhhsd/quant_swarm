"""激活口径视图（v2 §3 分歧 3 深化）——口径切换是一等显式事件，而非隐式环境状态。

v2 §3 原话：物理上每个「口径组合」独立存，逻辑上通过「当前激活口径」的**视图**
对外暴露；「切到 hfq」=「切换视图指向」，而非重写主表。且视图指向属于「数据版本」
的一部分——切换视图必须派生新 `experiment_id` 并切评分段，切换本身是显式事件。

本模块把这条语义收敛为一个冻结值对象 `CaliberView`：

- `CaliberView` = 当前激活的口径组合（`Tuple[CaliberField, ...]` 的冻结快照），
  与 `DataContract.caliber_fields` 对齐——契约声明「有哪些口径维度」，视图声明
  「这些维度此刻激活的是什么值」。
- `data_version()` = 口径组合的递归规范化哈希。它是 `ExperimentAnchor.data_version`
  的构成来源：切视图 → data_version 变 → experiment_id 变 → 评分切段，
  「切 hfq 后分数变好」不再被误读为进化信号。
- 切换 = 构造新 `CaliberView`（冻结不可变，不存在「原地改」），调用方据此写
  `CALIBER_VIEW_ACTIVATED` 显式事件（事件常量在 `quant_ingest.events`，
  因为事件写入方是生产侧）。

本模块属中立包 `quant_panel`：零 `quant_swarm` 依赖，只依赖 `contract.CaliberField`
与 `compute_hash` 同构的哈希（本地实现，不引主项目）。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Tuple

from quant_panel.contract import CaliberField


def _caliber_hash(caliber: Tuple[CaliberField, ...]) -> str:
    """口径组合的递归规范化哈希（与 contract.content_hash 同构，零主项目依赖）。"""
    payload = [c.to_dict() for c in sorted(caliber, key=lambda c: c.name)]
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


@dataclass(frozen=True)
class CaliberView:
    """激活口径视图：当前生效的口径组合（冻结不可变）。

    - `caliber`：激活口径字段快照（与 DataContract.caliber_fields 维度对齐）
    - 冻结（frozen）：切换 = 构造新实例，不存在「原地改口径」的静默漂移
    """

    caliber: Tuple[CaliberField, ...] = ()

    def __post_init__(self) -> None:
        names = [c.name for c in self.caliber]
        if len(names) != len(set(names)):
            raise ValueError(
                f"激活口径视图含重复维度: {names}（一个维度只能有一个激活值）"
            )

    def data_version(self) -> str:
        """由口径组合派生的数据版本（进 ExperimentAnchor.data_version）。

        切口径（adjust_mode qfq→hfq、换 source_id、换 coverage）→ data_version
        必变 → experiment_id 必变 → 评分切段。空口径（无口径维度）退化为稳定
        哨兵哈希，保证「无口径」也是一个可区分的 data_version。
        """
        if not self.caliber:
            return _caliber_hash((CaliberField(name="__none__", value="__none__"),))
        return _caliber_hash(self.caliber)

    def get(self, name: str):
        """取某口径维度的激活值；无此维度返回 None。"""
        for c in self.caliber:
            if c.name == name:
                return c.value
        return None

    def to_dict(self) -> dict:
        return {
            "caliber": [c.to_dict() for c in self.caliber],
            "data_version": self.data_version(),
        }


def activate_caliber(caliber: Tuple[CaliberField, ...]) -> CaliberView:
    """切换/激活口径视图：构造冻结快照。

    调用方在写入 `CALIBER_VIEW_ACTIVATED` 事件后，用返回视图的 `data_version()`
    作为 `ExperimentAnchor.data_version`——切口径即换锚点、切评分段。
    """
    return CaliberView(caliber=tuple(caliber))


__all__ = ["CaliberView", "activate_caliber"]
