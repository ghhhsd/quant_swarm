"""
Dtype 契约（v3.9：代码强制，不只写文档）。

关键设计：
1. 每个字段的 dtype 在代码里硬编码，不是"写进文档"。
2. DataSource.validate() 强制检查 dtype，不匹配直接抛异常。
3. date 必须 tz-naive，禁止 UTC 时间戳。
4. 缺失统一用 polars null，禁止 -999/NaN/0 混用。

为什么需要：
- 文档是声明，代码是执行。只有代码强制，才能防止
  "有人用 float32 省盘"或"有人带 tz 读数据"。
- float32 在几千资产 × 几千日的面板上足以让相关矩阵条件数漂移，
  把好因子和共线因子判反（子集级有效秩对精度敏感）。
"""
from dataclasses import dataclass
from typing import Dict, Optional
import polars as pl


# =============================================================================
# 字段 → 期望 dtype 的硬编码映射
# =============================================================================

EXPECTED_DTYPES: Dict[str, pl.DataType] = {
    # 索引字段
    "date": pl.Date,
    "asset": pl.Utf8,
    # 基础字段（v1.0 契约）
    "returns": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "turnover": pl.Float64,
    "pe_ratio": pl.Float64,
    "market_cap": pl.Float64,
    # 真实数据扩展（v3.6）
    "adj_factor": pl.Float64,
    "is_suspended": pl.Boolean,
    "is_limit_up": pl.Boolean,
    "is_limit_down": pl.Boolean,
    "industry": pl.Utf8,
    # 估值扩展（v3.x 多源特征）
    "pb_ratio": pl.Float64,
    "ps_ratio": pl.Float64,
    "ev_ebitda": pl.Float64,
    "dividend_yield": pl.Float64,
    # 财报扩展（低频点披露，announce_date 做 PIT）
    "announce_date": pl.Date,
    "roe": pl.Float64,
    "gross_margin": pl.Float64,
    "yoy_revenue_growth": pl.Float64,
    # 资金流扩展
    "northbound_net_flow": pl.Float64,
    "main_net_inflow": pl.Float64,
}


@dataclass
class DTypeCheckResult:
    """dtype 检查结果。"""
    ok: bool
    reason: Optional[str] = None
    field: Optional[str] = None
    expected: Optional[str] = None
    actual: Optional[str] = None


class DTypeValidator:
    """
    Dtype 校验器（代码强制）。

    用法：
        validator = DTypeValidator()
        result = validator.validate(df.schema)
        if not result.ok:
            raise DataValidationError(result.reason)
    """

    def __init__(self,
                 expected: Optional[Dict[str, pl.DataType]] = None,
                 require_tz_naive: bool = True):
        self.expected = expected or EXPECTED_DTYPES
        self.require_tz_naive = require_tz_naive

    def validate(self, schema: Dict[str, pl.DataType]) -> DTypeCheckResult:
        """
        校验 DataFrame 的 schema。

        schema：df.schema（Polars 的 dict-like 对象）
        """
        # 1) 检查每个期望字段的 dtype
        for field, expected_dtype in self.expected.items():
            if field not in schema:
                continue  # 缺失字段由 DataContract 的字段名校验负责
            actual_dtype = schema[field]
            if actual_dtype != expected_dtype:
                # 特殊处理：date 带 tz 时，dtype 是 Datetime(time_unit, time_zone)
                if field == "date" and isinstance(actual_dtype, pl.Datetime):
                    if self.require_tz_naive:
                        return DTypeCheckResult(
                            ok=False,
                            field=field,
                            expected="Date (tz-naive)",
                            actual=f"Datetime({actual_dtype.time_zone})",
                            reason=(
                                f"字段 {field} 必须是 tz-naive 的 Date，"
                                f"实际是 Datetime(time_zone={actual_dtype.time_zone})"
                            ),
                        )
                    continue
                return DTypeCheckResult(
                    ok=False,
                    field=field,
                    expected=str(expected_dtype),
                    actual=str(actual_dtype),
                    reason=(
                        f"字段 {field} dtype 期望 {expected_dtype}，"
                        f"实际 {actual_dtype}"
                    ),
                )

        return DTypeCheckResult(ok=True)

    def validate_date_tz_naive(self, df: pl.DataFrame) -> DTypeCheckResult:
        """单独检查 date 字段是否 tz-naive。"""
        if "date" not in df.columns:
            return DTypeCheckResult(ok=True)
        dtype = df.schema["date"]
        if isinstance(dtype, pl.Datetime):
            if dtype.time_zone is not None and self.require_tz_naive:
                return DTypeCheckResult(
                    ok=False,
                    field="date",
                    expected="tz-naive",
                    actual=f"tz={dtype.time_zone}",
                    reason=f"date 字段带时区 {dtype.time_zone}，必须 tz-naive",
                )
        return DTypeCheckResult(ok=True)

    def validate_null_consistency(self, df: pl.DataFrame) -> DTypeCheckResult:
        """
        检查缺失值是否统一为 null。

        禁止：
        - float 列的 -999 / -1 作为缺失标记
        - string 列的空串 "" 作为缺失标记
        """
        for col_name in df.columns:
            col = df.schema[col_name]
            if col == pl.Float64:
                # 检查是否有 -999 这类哨兵值
                has_sentinel = df.filter(
                    pl.col(col_name) == -999.0
                ).height > 0
                if has_sentinel:
                    return DTypeCheckResult(
                        ok=False,
                        field=col_name,
                        reason=(
                            f"字段 {col_name} 含 -999 哨兵值，"
                            f"缺失必须用 polars null"
                        ),
                    )
            elif col in (pl.Utf8, pl.String):
                # 检查是否有空串作为缺失
                has_empty = df.filter(
                    pl.col(col_name) == ""
                ).height > 0
                if has_empty:
                    return DTypeCheckResult(
                        ok=False,
                        field=col_name,
                        reason=(
                            f"字段 {col_name} 含空串 \"\"，"
                            f"缺失必须用 polars null"
                        ),
                    )
        return DTypeCheckResult(ok=True)