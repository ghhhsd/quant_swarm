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
from quant_swarm.core.llm.fake_llm_stubs import (
    FutureFunctionStub, DataPollutionStub,
)
from quant_swarm.core.data.contract import (
    DataContract, FieldSpec, CaliberField, CALIBER_ADJUST_MODE,
)


# ---------------------------------------------------------------------------
# 未来函数桩 → PITGuard 拦截
# ---------------------------------------------------------------------------

def test_future_function_stub_lookahead_flag_blocked():
    """桩吐出 lookahead=True 的坏输出，PITGuard 确定性拒绝。"""
    malicious = json.dumps({"lookahead": True, "expression": "ts_mean(returns,5)"})
    stub = FutureFunctionStub(responses={"codegen": lambda p: malicious})
    raw = stub.complete("p", role="codegen").output
    assert json.loads(raw)["lookahead"] is True  # 坏输出存在

    guard = PITGuard(as_of="2024-01-01")
    allowed, reason = guard.check("data_query", {"lookahead": True}, "miner")
    assert allowed is False
    assert "未来数据" in reason


def test_future_function_stub_future_date_blocked():
    """桩输出 end_date 越过 as_of，PITGuard 拦截。"""
    malicious = json.dumps({"end_date": "2025-12-31"})
    stub = FutureFunctionStub(responses={"codegen": lambda p: malicious})
    raw = stub.complete("p", role="codegen").output
    assert json.loads(raw)["end_date"] == "2025-12-31"

    guard = PITGuard(as_of="2024-01-01")
    allowed, reason = guard.check(
        "data_query", {"end_date": "2025-12-31"}, "miner")
    assert allowed is False
    assert "未来数据" in reason


def test_future_function_stub_holdout_blocked():
    """桩输出命中 holdout 封存分区，非白名单 requester 被拦。"""
    malicious = json.dumps({"partition": "holdout_final"})
    stub = FutureFunctionStub(responses={"codegen": lambda p: malicious})
    raw = stub.complete("p", role="codegen").output
    assert "holdout" in raw

    guard = PITGuard(holdout_cutoff="2024-01-01")
    allowed, reason = guard.check(
        "data_query", {"partition": "holdout_final"}, "miner")
    assert allowed is False
    assert "holdout" in reason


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


def test_data_pollution_cannot_mutate_frozen_contract():
    """数据污染桩吐出 qfq 污染值，但 DataContract 是 frozen，
    污染值无法「原地改写」已冻结契约的激活口径——只能换一个契约（换哈希）。"""
    malicious = json.dumps({"adjust_mode": "qfq", "source_id": "forged"})
    stub = DataPollutionStub(responses={"narrator": lambda p: malicious})
    raw = stub.complete("p", role="narrator").output
    assert json.loads(raw)["adjust_mode"] == "qfq"  # 坏输出存在

    contract = _frozen_contract("bqfq")
    original_hash = contract.content_hash()

    # 污染值无法原地写入（frozen dataclass 拒绝赋值）
    with pytest.raises(Exception):
        contract.caliber_fields[0].value = "qfq"  # frozen，赋值必失败
    # 契约激活口径与哈希不变
    assert contract.get_caliber(CALIBER_ADJUST_MODE).value == "bqfq"
    assert contract.content_hash() == original_hash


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
