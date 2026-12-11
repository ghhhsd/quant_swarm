"""
数据契约（v3.1 修正⑥：唯一真相源）。

关键设计：
1. 结构化对象（DataContract dataclass），不是 Dict[str, str]。
2. 显式声明：字段名 + 类型 + 缺失策略 + 值域 + 时间索引 + 资产标识。
3. 契约带版本号 + 内容哈希，用于事件溯源锚定。
4. 所有下游层（DSL、回测、成本、组合）引用此契约，不重复定义。
"""
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Tuple
import hashlib
import json


# 缺失值处理策略
MISSING_POLICY_DROP = "drop"
MISSING_POLICY_FFILL = "ffill"
MISSING_POLICY_ZERO = "zero"
MISSING_POLICY_NAN = "nan"
MISSING_POLICY_INTERPOLATE = "interpolate"

ALL_MISSING_POLICIES = {
    MISSING_POLICY_DROP, MISSING_POLICY_FFILL, MISSING_POLICY_ZERO,
    MISSING_POLICY_NAN, MISSING_POLICY_INTERPOLATE,
}


@dataclass(frozen=True)
class FieldSpec:
    """
    单字段规格。

    - name：字段名
    - dtype：类型（"float64" / "int64" / "date" / "string"）
    - missing_policy：缺失值处理策略
    - min_value / max_value：值域（可选，用于校验）
    - required：是否为必需字段（False 表示多源扩展字段，数据源可缺）
    - description：字段描述
    """
    name: str
    dtype: str
    missing_policy: str = MISSING_POLICY_NAN
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    required: bool = True
    description: str = ""

    def __post_init__(self):
        if self.missing_policy not in ALL_MISSING_POLICIES:
            raise ValueError(
                f"未知缺失策略: {self.missing_policy}，"
                f"允许: {ALL_MISSING_POLICIES}"
            )
        if (self.min_value is not None and self.max_value is not None
                and self.min_value > self.max_value):
            raise ValueError(
                f"min_value ({self.min_value}) 不能大于 "
                f"max_value ({self.max_value})"
            )

    def to_dict(self):
        return asdict(self)

    def validate_value(self, value: float) -> bool:
        """校验单个值是否在值域内。"""
        if self.min_value is not None and value < self.min_value:
            return False
        if self.max_value is not None and value > self.max_value:
            return False
        return True


@dataclass(frozen=True)
class CaliberField:
    """口径字段（v2 §3 分歧 3）：决定一个值「是什么口径、什么时点、什么源」。

    白纸设计（`greenfield_architecture_layers_v2.md` §3 分歧 3 深化）：
    > 数据被识别成「某资产某日期的值」，但真正决定一个值「是什么」的，是
    > 「什么口径、什么时点、什么源」。若主键只是 (asset, date)，则
    > adjust_mode 一变，同一天就有两个「收盘价」，系统分不清。

    因此口径字段必须**升为一等列，并且进数据面板主键**。本 dataclass 表达
    单个口径维度（名 + 当前激活值）；「进主键」由 `DataContract.primary_key`
    实现（口径字段与 time/asset 索引共同构成逻辑主键）。
    """

    name: str
    value: str = ""
    description: str = ""

    def to_dict(self):
        return {"name": self.name, "value": self.value,
                "description": self.description}


# 标准口径字段名（v2 §3 分歧 3 列出的口径维度）。
CALIBER_ADJUST_MODE = "adjust_mode"   # 复权口径（qfq / bqfq / none）
CALIBER_SOURCE_ID = "source_id"       # 数据源标识
CALIBER_COVERAGE = "coverage"         # 覆盖度（截面宽度/标的数）
CALIBER_PIT_DATE = "pit_date"         # 时点（PIT 基准日）


@dataclass(frozen=True)
class DataContract:
    """
    数据契约。

    - contract_id：契约 ID
    - version：版本号（如 "dc-1.0.0"）
    - time_index_field：时间索引字段名
    - asset_id_field：资产标识字段名
    - fields：字段列表（Tuple[FieldSpec, ...]）
    - alignment_rule：对齐规则（"time_asset" / "time_only"）
    - caliber_fields：口径字段列表（Tuple[CaliberField, ...]，进主键）

    口径进主键（v2 §3 分歧 3）：逻辑主键 = (time_index_field, asset_id_field)
    + 全部 caliber_fields。任一口径字段的激活值变化（如切 hfq）→ 主键变化 →
    content_hash 变化 → 数据版本漂移，系统不再把「不同口径的同一天」误认成
    同一个值。切口径 = 换契约（换主键），而非重写主表。
    """
    contract_id: str
    version: str
    time_index_field: str
    asset_id_field: str
    fields: Tuple[FieldSpec, ...]
    alignment_rule: str = "time_asset"
    description: str = ""
    caliber_fields: Tuple[CaliberField, ...] = ()

    def __post_init__(self):
        field_names = [f.name for f in self.fields]
        if self.time_index_field not in field_names:
            raise ValueError(
                f"time_index_field '{self.time_index_field}' 不在 fields 中"
            )
        if self.asset_id_field not in field_names:
            raise ValueError(
                f"asset_id_field '{self.asset_id_field}' 不在 fields 中"
            )
        if len(field_names) != len(set(field_names)):
            raise ValueError("fields 中有重复字段名")
        if self.alignment_rule not in ("time_asset", "time_only"):
            raise ValueError(f"未知对齐规则: {self.alignment_rule}")
        # 口径字段名不得重复（同一维度只能有一个激活值）。
        caliber_names = [c.name for c in self.caliber_fields]
        if len(caliber_names) != len(set(caliber_names)):
            raise ValueError("caliber_fields 中有重复口径维度")

    def primary_key(self) -> Tuple[str, ...]:
        """逻辑主键：索引字段 + 口径字段（口径进主键，v2 §3 分歧 3）。"""
        return (
            (self.time_index_field, self.asset_id_field)
            + tuple(c.name for c in self.caliber_fields)
        )

    def get_caliber(self, name: str) -> Optional[CaliberField]:
        for c in self.caliber_fields:
            if c.name == name:
                return c
        return None

    def get_field(self, name: str) -> Optional[FieldSpec]:
        for f in self.fields:
            if f.name == name:
                return f
        return None

    def get_field_names(self) -> List[str]:
        return [f.name for f in self.fields]

    def get_data_fields(self) -> List[FieldSpec]:
        """返回非索引字段（即数据字段）。"""
        return [
            f for f in self.fields
            if f.name not in (self.time_index_field, self.asset_id_field)
        ]

    def content_hash(self) -> str:
        """契约内容哈希（用于事件溯源锚定）。含口径字段，切口径即换哈希。"""
        payload = {
            "contract_id": self.contract_id,
            "version": self.version,
            "time_index_field": self.time_index_field,
            "asset_id_field": self.asset_id_field,
            "fields": [f.to_dict() for f in self.fields],
            "alignment_rule": self.alignment_rule,
            "caliber_fields": [c.to_dict() for c in self.caliber_fields],
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()

    def to_dict(self):
        return {
            "contract_id": self.contract_id,
            "version": self.version,
            "time_index_field": self.time_index_field,
            "asset_id_field": self.asset_id_field,
            "fields": [f.to_dict() for f in self.fields],
            "alignment_rule": self.alignment_rule,
            "description": self.description,
            "caliber_fields": [c.to_dict() for c in self.caliber_fields],
            "content_hash": self.content_hash(),
        }


# =============================================================================
# 默认数据契约（系统内置）
# =============================================================================

DEFAULT_DATA_CONTRACT = DataContract(
    contract_id="default_equity_daily",
    version="dc-1.0.0",
    time_index_field="date",
    asset_id_field="asset",
    fields=(
        FieldSpec(
            name="date", dtype="date",
            description="交易日（时间索引）",
        ),
        FieldSpec(
            name="asset", dtype="string",
            description="资产标识（如 A001）",
        ),
        FieldSpec(
            name="returns", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            description="日收益率（小数，如 0.01 表示 1%）",
        ),
        FieldSpec(
            name="close", dtype="float64",
            missing_policy=MISSING_POLICY_FFILL,
            min_value=0.0,
            description="收盘价",
        ),
        # --- OHLC 扩展（v5.8 悟道 MCP 数据源接入） ---
        FieldSpec(
            name="open", dtype="float64",
            missing_policy=MISSING_POLICY_FFILL,
            min_value=0.0,
            required=False,
            description="开盘价",
        ),
        FieldSpec(
            name="high", dtype="float64",
            missing_policy=MISSING_POLICY_FFILL,
            min_value=0.0,
            required=False,
            description="最高价",
        ),
        FieldSpec(
            name="low", dtype="float64",
            missing_policy=MISSING_POLICY_FFILL,
            min_value=0.0,
            required=False,
            description="最低价",
        ),
        FieldSpec(
            name="pre_close", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            min_value=0.0,
            required=False,
            description="前收盘价（复权前）",
        ),
        FieldSpec(
            name="amount", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            min_value=0.0,
            required=False,
            description="成交额（元）",
        ),
        FieldSpec(
            name="volume", dtype="float64",
            missing_policy=MISSING_POLICY_ZERO,
            min_value=0.0,
            description="成交量（股）",
        ),
        FieldSpec(
            name="turnover", dtype="float64",
            missing_policy=MISSING_POLICY_ZERO,
            min_value=0.0,
            description="换手率（小数）",
        ),
        FieldSpec(
            name="pe_ratio", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            description="市盈率（可为负）",
        ),
        FieldSpec(
            name="market_cap", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            min_value=0.0,
            description="市值（元）",
        ),
        # --- 估值扩展（v3.x 多源特征） ---
        FieldSpec(
            name="pb_ratio", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            min_value=0.0,
            required=False,
            description="市净率（可为负，负值表示破净）",
        ),
        FieldSpec(
            name="ps_ratio", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            min_value=0.0,
            required=False,
            description="市销率",
        ),
        FieldSpec(
            name="ev_ebitda", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            required=False,
            description="企业价值/EBITDA（可为负）。【废弃】无数据源，永久为空",
        ),
        FieldSpec(
            name="dividend_yield", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            min_value=0.0,
            required=False,
            description="股息率（小数）。v6.23 M4 起由 baostock 分红数据源提供"
                        "（近 12 个月每股现金分红/股价），PIT 用除权日",
        ),
        # --- 财报扩展（低频点披露，必须带 announce_date 做 PIT） ---
        FieldSpec(
            name="announce_date", dtype="date",
            missing_policy=MISSING_POLICY_NAN,
            required=False,
            description="财报披露日（PIT 对齐用，非报告期）",
        ),
        FieldSpec(
            name="roe", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            required=False,
            description="净资产收益率（小数，可为负）",
        ),
        FieldSpec(
            name="gross_margin", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            required=False,
            description="毛利率（小数）",
        ),
        FieldSpec(
            name="yoy_revenue_growth", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            required=False,
            description="营收同比增速（小数，可为负）",
        ),
        # --- 资金流扩展 ---
        FieldSpec(
            name="northbound_net_flow", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            required=False,
            description="北向资金净流入（元，可为负）。【废弃】无个股级数据源，永久为空",
        ),
        FieldSpec(
            name="main_net_inflow", dtype="float64",
            missing_policy=MISSING_POLICY_NAN,
            required=False,
            description="主力资金净流入（元，可为负）",
        ),
    ),
    alignment_rule="time_asset",
    description="默认股票日频数据契约（含估值/财报/资金流多源字段）",
)


def get_field_types(contract: DataContract = DEFAULT_DATA_CONTRACT) -> Dict[str, str]:
    """返回 {字段名: 类型}，兼容旧 DATA_CONTRACT 接口。"""
    return {f.name: f.dtype for f in contract.fields}


# 兼容旧代码的 DATA_CONTRACT 常量
DATA_CONTRACT = get_field_types(DEFAULT_DATA_CONTRACT)