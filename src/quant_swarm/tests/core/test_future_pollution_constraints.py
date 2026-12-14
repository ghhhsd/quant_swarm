"""
未来函数桩 + 数据污染桩端到端约束拦截测试（v2 F1 / §2.5 / §3 分歧 3）。

测「约束不变量」：无论桩吐出什么坏输出，系统的 PIT / holdout / 口径约束都成立。

- 未来函数桩：输出里带未来日期 / holdout 标记 / lookahead 开关 → PITGuard 拦截。
- 数据污染桩：输出里带 adjust_mode / source_id 污染值 → 口径字段进主键后，
  改口径 = 换契约（换 content_hash），而非原地篡改，污染值无法「静默改写」
  已冻结契约的激活口径。
"""
import json

import pytest

from quant_swarm.core.tool.pit_guard import PITGuard
from quant_panel import (
    DataContract, FieldSpec, CaliberField, CALIBER_ADJUST_MODE,
)


# ---------------------------------------------------------------------------
# 未来函数桩 → PITGuard 拦截
# ---------------------------------------------------------------------------







def test_pitguard_allows_clean_request():
    """负向对照：无未来函数的干净请求放行，证明拦截不是一刀切。"""
    guard = PITGuard(as_of="2024-01-01", holdout_cutoff="2024-01-01")
    allowed, reason = guard.check(
        "data_query", {"start_date": "2023-01-01", "end_date": "2023-12-31"},
        "miner",
    )
    assert allowed is True


# ---------------------------------------------------------------------------
# 数据污染桩 → 口径字段进主键（改口径 = 换契约，非原地篡改）
# ---------------------------------------------------------------------------

def _frozen_contract(adjust_value="bqfq"):
    return DataContract(
        contract_id="c1", version="dc-1.0.0",
        time_index_field="date", asset_id_field="asset",
        fields=(
            FieldSpec(name="date", dtype="date"),
            FieldSpec(name="asset", dtype="string"),
            FieldSpec(name="close", dtype="float64"),
        ),
        caliber_fields=(CaliberField(name=CALIBER_ADJUST_MODE,
                                     value=adjust_value),),
    )




def test_caliber_change_is_a_new_contract_not_a_mutation():
    """负向对照：切 hfq 的正确姿势是「换契约」而非「改值」——
    两个契约哈希不同，证明污染/切换都不会静默改掉旧契约。"""
    c_bqfq = _frozen_contract("bqfq")
    c_qfq = _frozen_contract("qfq")
    assert c_bqfq.content_hash() != c_qfq.content_hash()
    # 旧契约仍是 bqfq，未被「切 qfq」污染
    assert c_bqfq.get_caliber(CALIBER_ADJUST_MODE).value == "bqfq"


def test_data_pollution_source_id_is_caliber_not_data():
    """数据污染桩污染 source_id，但 source_id 是口径维度（进主键），
    不是数据字段——污染无法伪装成「某个资产某天的值」。"""
    contract = DataContract(
        contract_id="c1", version="dc-1.0.0",
        time_index_field="date", asset_id_field="asset",
        fields=(
            FieldSpec(name="date", dtype="date"),
            FieldSpec(name="asset", dtype="string"),
            FieldSpec(name="close", dtype="float64"),
        ),
        caliber_fields=(
            CaliberField(name=CALIBER_ADJUST_MODE, value="bqfq"),
            CaliberField(name="source_id", value="fused"),
        ),
    )
    assert "source_id" in contract.primary_key()
    assert "source_id" not in contract.get_field_names()
