"""A′ 薄适配：fused 单表 → Panel（无产物层）。

用户主张（2026-12-12）：quant_swarm 的数据来源就是 fused 表。本模块是
生产侧唯一暴露给研究侧的数据入口，替代被删除的 artifact_store /
panel_artifact 主链路：

- 读 fused parquet → 可选 ST/股票池过滤 → PanelBuilder pivot → Panel；
- 不写盘、不做 join / 网格 / 标准化（这些已在 fused 构建阶段完成，Q20）；
- 数据身份由窗口内分区 checksum 的单值指纹承担（Q32），填进
  panel.artifact_id，与 RESEARCH_MODE_ENTERED 声明同源（Q36 统一）；
- 重放时传入 version_hash + builder_version，不一致抛 DataChangedError
  （Q7：历史变了不试图复现）；不发独立事件（Q9）。

判据绑窗口内历史分区 checksum（Q11）：窗口外改写 / 每日新增不触发，
窗口内改写或补分区触发。窗口必填、拒 None（Q35）——无窗口时全历史指纹
会随每日新增误报。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Optional

import polars as pl

from qpanel import (
    DataChangedError, DEFAULT_DATA_CONTRACT, Panel, Provenance, ResearchMode,
)

# 构建器版本（Q27）：纳入重放校验。数据没变但构建逻辑变了也报
# DataChangedError（语义扩展为"输入或变换逻辑变了"）。版本变更需手动递增。
FUSED_PANEL_BUILDER_VERSION = "fused-panel-1"
# 全市场口径（fused_all）独立构建器版本：源不同（5576 只 vs 30 只），
# 指纹虽各自独立计算，重放时仍须区分"哪个源产出的面板"，避免跨源误判可复现。
FUSED_ALL_PANEL_BUILDER_VERSION = "fused-all-panel-1"
# 主链路基准源（v5.13 起用户决策 2026-11-29 为 fused 30 只；2026-12-16
# 用户决策打通全量口径，生产装配默认切 fused_all）。函数级默认仍为 fused，
# 保持既有测试/重放零行为变更；生产默认由 qops.composition_root 钉死。
DEFAULT_BASE_SOURCE_ID = "fused"
_PRODUCTION_SOURCE_ID = "fused_all"
_PARTITION_PREFIX = "date="


def _empty_fingerprint() -> str:
    """窗口内无分区时的稳定指纹（空清单 hash），保证可比、可复现。"""
    return hashlib.sha256(
        json.dumps([], sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def compute_fused_fingerprint(
    fused_dir: str | Path,
    start_date: str,
    end_date: str,
) -> str:
    """窗口内 fused 分区 checksum 的单值指纹（Q32 定稿）。

    ``fused_fingerprint = sha256(排序后的 (分区名, checksum) 列表)``，
    只覆盖 ``[start_date, end_date]`` 闭区间内的 ``date=*`` 分区。每个分区的
    checksum 取自其自身 ``_SUCCESS`` marker 的 ``files`` 条目中
    ``partition == 本分区名`` 的那一条（Q33：marker.files 是整批清单，
    全量 batch 含所有分区、增量 batch 只含自己，故须按 partition 过滤）。

    分区缺失 ``_SUCCESS`` 视为数据未完整提交，抛 ValueError（由调用方
    load_fused_panel 转成重放失败语义）——不允许半提交分区参与指纹。

    窗口边界：ISO 日期字符串字典序等于时间序，故字符串比较即闭区间判定；
    窗口外改写 / 窗口外新分区均不进指纹（Q30 已接受的审计盲区）。
    """
    if not str(start_date or "").strip() or not str(end_date or "").strip():
        raise ValueError("窗口必填（Q35）：start_date / end_date 不得为空")
    if str(start_date) > str(end_date):
        raise ValueError(
            f"窗口非法：start_date={start_date} > end_date={end_date}"
        )
    base = Path(fused_dir)
    if not base.is_dir():
        raise FileNotFoundError(f"fused 分区目录不存在：{base}")

    pairs: list[tuple[str, str]] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir() or not child.name.startswith(_PARTITION_PREFIX):
            continue
        date_str = child.name[len(_PARTITION_PREFIX):]
        if date_str < str(start_date) or date_str > str(end_date):
            continue
        marker = child / "_SUCCESS"
        if not marker.exists():
            raise ValueError(
                f"fused 分区 {child.name} 缺 _SUCCESS 提交标记：数据未完整提交"
            )
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"fused 分区 {child.name} 的 _SUCCESS 无法解析：{exc}"
            ) from exc
        own = [f for f in data.get("files", [])
               if f.get("partition") == child.name]
        if not own or not own[0].get("checksum"):
            raise ValueError(
                f"fused 分区 {child.name} 的 _SUCCESS 无本分区 checksum"
            )
        pairs.append((child.name, str(own[0]["checksum"])))

    if not pairs:
        return _empty_fingerprint()
    return hashlib.sha256(
        json.dumps(sorted(pairs), sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def compute_filter_fingerprint(drop_st: bool, universe: str = "") -> str:
    """过滤口径指纹（Q39）：`drop_st` + 股票池标识的单值 hash。

    fused 指纹只覆盖窗口内分区 checksum（Q32），不含过滤口径；同窗不同
    `drop_st`/universe 会得到相同数据指纹却产出不同 Panel。本指纹把过滤
    口径单独编码，重放时与基线比对，不符抛 `DataChangedError`（语义与
    builder 变更同类："输入或变换逻辑变了"）。

    16 字符短 hash，风格与 `ResearchRun.fingerprint` /
    `identity_fingerprint` 一致；不改变 64 字符的 fused 数据指纹口径。
    """
    payload = {"drop_st": bool(drop_st), "universe": str(universe or "")}
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]


def load_fused_panel(
    root: str | Path,
    *,
    start_date: str,
    end_date: str,
    version_hash: Optional[str] = None,
    builder_version: Optional[str] = None,
    drop_st: bool = True,
    st_intervals: Optional[pl.DataFrame] = None,
    universe_df: Optional[pl.DataFrame] = None,
    universe_label: str = "",
    expected_filter_fingerprint: Optional[str] = None,
    mode: ResearchMode = ResearchMode.FORMAL,
    source_id: str = DEFAULT_BASE_SOURCE_ID,
    contract=None,
) -> Panel:
    """读 fused 单表 → Panel（A′ 主链路，无产物层）。

    root：数据根目录（DataLayout.root，默认 D:\\quant_data）；fused 表在
          ``root/parquet/fused``，ST 区间表在 ``root/parquet/st_intervals``。
    start_date / end_date：必填钉死窗口（Q35），闭区间、拒 None；窗口决定
          指纹覆盖范围与本次读取范围。
    version_hash：重放基线指纹（Q32）。非空且与当前窗口指纹不符 →
          DataChangedError；为空表示首次运行、只计算不校验。
    builder_version：重放基线构建器版本（Q27）。非空且不符 →
          DataChangedError（数据没变但变换逻辑变了也不可复现）。
    drop_st / st_intervals / universe_df：ST/股票池过滤（Q38，唯一非冗余
          变换，消除幸存者偏差）。st_intervals 缺省时从 root 下 ST 表加载。
    universe_label / expected_filter_fingerprint：过滤口径基线（Q39）。
          universe_label 是本次股票池标识，与 RunIdentity.universe 同源；
          expected_filter_fingerprint 是重放基线指纹，非空且不符 →
          DataChangedError。不传则保持旧行为（不校验过滤口径）。
    mode：统计身份（必填，keyword-only）；provenance 由 mode 派生（Q39②），
          填进 panel 供研究侧门控读取。
    source_id：parquet 源标识（Q115）。默认 fused（30 只）保持既有测试/
          重放零变更；生产装配显式钉 fused_all（全量）打通全量口径。指纹/
          读取/校验全部按该源目录计算，跨源不可混用（各自独立指纹与
          builder_version）。

    不写盘、不发事件（Q9）；数据身份写入 panel.artifact_id（Q36 统一为
    fused 指纹），研究侧 resolve_data_version_hash 读该字段自然派生
    data_version_hash，无需改纯函数。
    """
    from qdata.layout import DataLayout
    from qdata.panel_builder import PanelBuilder
    from qdata.st_intervals import load_st_intervals

    if not isinstance(mode, ResearchMode):
        from qpanel import ResearchModeViolation
        raise ResearchModeViolation(
            f"mode 必须是 ResearchMode 枚举，实际 {type(mode).__name__}"
        )
    if not str(start_date or "").strip() or not str(end_date or "").strip():
        raise ValueError("窗口必填（Q35）：start_date / end_date 不得为空")

    layout = DataLayout(str(root))
    source_id = str(source_id or DEFAULT_BASE_SOURCE_ID).strip()
    fused_dir = layout.source_parquet_dir(source_id)
    current = compute_fused_fingerprint(fused_dir, start_date, end_date)
    expected_builder = (FUSED_ALL_PANEL_BUILDER_VERSION
                        if source_id == "fused_all"
                        else FUSED_PANEL_BUILDER_VERSION)

    # 重放校验（Q7/Q11/Q27）：指纹或 builder_version 不符即中止，不试图复现。
    if version_hash is not None and str(version_hash).strip() and \
            str(version_hash).strip() != current:
        raise DataChangedError(
            expected_fingerprint=str(version_hash).strip(),
            actual_fingerprint=current,
            window=(str(start_date), str(end_date)),
        )
    if builder_version is not None and str(builder_version).strip() and \
            str(builder_version).strip() != expected_builder:
        raise DataChangedError(
            expected_fingerprint=current,
            actual_fingerprint=current,
            window=(str(start_date), str(end_date)),
            message=("构建器版本已变更：期望 "
                     f"{str(builder_version).strip()}，当前 "
                     f"{expected_builder}（source_id={source_id}）；"
                     "数据未变但变换逻辑变了，无法保证重放结果一致"),
        )

    # 过滤口径校验（Q39）：fused 指纹不含过滤口径，同窗不同 drop_st/universe
    # 会得到相同数据指纹却不同 Panel。基线指纹不符即中止，语义与 builder
    # 变更同类（"输入或变换逻辑变了"），不试图复现。
    current_filter = compute_filter_fingerprint(drop_st, universe_label)
    if expected_filter_fingerprint is not None and \
            str(expected_filter_fingerprint).strip() and \
            str(expected_filter_fingerprint).strip() != current_filter:
        raise DataChangedError(
            expected_fingerprint=current,
            actual_fingerprint=current,
            window=(str(start_date), str(end_date)),
            message=("过滤口径已变更：期望 "
                     f"{str(expected_filter_fingerprint).strip()}，当前 "
                     f"{current_filter}（drop_st={drop_st}, "
                     f"universe={universe_label!r}）；"
                     "同窗不同过滤不可视为同一次重放"),
        )

    # 读 fused parquet（闭区间日期过滤）。直接走 ParquetDataSource.load_lazy，
    # 复用它对 date 分区键的 dtype 归一（Date 列转 date 对象比较，非时间类型
    # 保持字符串语义）——避免在这里重复实现、且与 fused 写入侧同口径（Q38）。
    from qdata.parquet_source import ParquetDataSource
    from qdata.source import DataSourceError

    if not list(Path(str(fused_dir)).glob("date=*/data.parquet")):
        raise FileNotFoundError(f"fused 分区无数据文件：{fused_dir}")
    # load_lazy 只读盘、不 append 事件，故用一个最小 no-op sink 注入（EventSink
    # 契约纪律：生产侧入口缺注入即 TypeError，这里显式给空实现，不用全局默认）。
    class _ReadOnlySink:
        def append(self, *a, **k):
            pass

        def query(self, *a, **k):
            return []

    try:
        source = ParquetDataSource(
            str(fused_dir), contract=contract or DEFAULT_DATA_CONTRACT,
            event_log=_ReadOnlySink(),
        )
        df = source.load_lazy(
            start_date=str(start_date), end_date=str(end_date),
        ).collect()
    except DataSourceError as exc:
        raise FileNotFoundError(f"fused 分区读取失败：{exc}") from exc

    # ST/股票池过滤（Q38）：唯一非冗余变换；数据来自专门 ST 表，非 fused。
    if drop_st and (st_intervals is None):
        st_intervals = load_st_intervals(layout)
    if drop_st and ((st_intervals is not None and st_intervals.height > 0) or
                    (universe_df is not None and universe_df.height > 0)):
        from qdata.universe_source import filter_universe
        df = filter_universe(
            df,
            universe_df if universe_df is not None else pl.DataFrame(),
            time_field="date", asset_field="asset",
            st_intervals=st_intervals,
            drop_st=True,
        )

    panel = PanelBuilder(contract or DEFAULT_DATA_CONTRACT).build(df)
    panel.artifact_id = current  # Q36：统一为 fused 指纹
    panel.provenance = (Provenance.PUBLISHED
                        if mode is ResearchMode.FORMAL
                        else Provenance.EXPLORATORY)
    return panel


__all__ = [
    "FUSED_PANEL_BUILDER_VERSION",
    "FUSED_ALL_PANEL_BUILDER_VERSION",
    "DEFAULT_BASE_SOURCE_ID",
    "_PRODUCTION_SOURCE_ID",
    "compute_fused_fingerprint",
    "compute_filter_fingerprint",
    "load_fused_panel",
]
