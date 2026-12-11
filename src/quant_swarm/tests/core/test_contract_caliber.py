"""
口径字段进主键测试（v2 §3 分歧 3）。

约束不变量 + 负向对照：
1. 口径字段进逻辑主键：primary_key() 含 time/asset 索引 + 全部口径字段。
2. 切口径（adjust_mode qfq→bqfq）→ content_hash 必变（数据版本漂移）。
3. 同一口径维度重复声明被拒（一个维度只能有一个激活值）。
4. 口径字段不混进 fields（数据字段 ≠ 口径维度）。
5. 负向对照：只改 fields 不改口径、只改口径不改 fields，两者哈希都要各自漂移
   （证明口径是主键的一部分，不是可忽略的元数据）。
"""
import pytest

from quant_swarm.core.data.contract import (
    DataContract, FieldSpec, CaliberField,
    CALIBER_ADJUST_MODE, CALIBER_SOURCE_ID,
    DEFAULT_DATA_CONTRACT,
)


def _mk(calibers=(), **overrides):
    kw = dict(
        contract_id="c1",
        version="dc-1.0.0",
        time_index_field="date",
        asset_id_field="asset",
        fields=(
            FieldSpec(name="date", dtype="date"),
            FieldSpec(name="asset", dtype="string"),
            FieldSpec(name="close", dtype="float64"),
        ),
        caliber_fields=tuple(calibers),
    )
    kw.update(overrides)
    return DataContract(**kw)


def test_primary_key_includes_caliber_fields():
    c = _mk(calibers=[
        CaliberField(name=CALIBER_ADJUST_MODE, value="bqfq"),
        CaliberField(name=CALIBER_SOURCE_ID, value="fused"),
    ])
    assert c.primary_key() == (
        "date", "asset", "adjust_mode", "source_id",
    )


def test_default_contract_primary_key_is_index_only():
    # 默认契约无口径字段，主键退回 (time, asset)，向后兼容
    assert DEFAULT_DATA_CONTRACT.primary_key() == ("date", "asset")


def test_caliber_change_drifts_content_hash():
    c_qfq = _mk(calibers=[CaliberField(name=CALIBER_ADJUST_MODE, value="qfq")])
    c_bqfq = _mk(calibers=[CaliberField(name=CALIBER_ADJUST_MODE, value="bqfq")])
    # 值变化 → content_hash 必变（数据版本漂移，切口径即换契约）
    assert c_qfq.content_hash() != c_bqfq.content_hash()
    # 主键维度集合不变（都是 date/asset/adjust_mode），变的是「激活值」，
    # 激活值进 content_hash 而非主键字段名——主键维度回答「由哪些维度构成」，
    # content_hash 回答「这个具体口径组合是不是同一份数据」。
    assert c_qfq.primary_key() == c_bqfq.primary_key()
    assert c_qfq.get_caliber(CALIBER_ADJUST_MODE).value == "qfq"
    assert c_bqfq.get_caliber(CALIBER_ADJUST_MODE).value == "bqfq"


def test_duplicate_caliber_dimension_rejected():
    with pytest.raises(ValueError):
        _mk(calibers=[
            CaliberField(name=CALIBER_ADJUST_MODE, value="qfq"),
            CaliberField(name=CALIBER_ADJUST_MODE, value="bqfq"),
        ])


def test_caliber_not_mixed_into_fields():
    c = _mk(calibers=[CaliberField(name=CALIBER_ADJUST_MODE, value="bqfq")])
    # 口径字段是主键维度，不是数据字段（数据字段 = 值，口径 = 值是什么口径）
    assert "adjust_mode" not in c.get_field_names()
    assert c.get_caliber(CALIBER_ADJUST_MODE).value == "bqfq"


def test_field_change_also_drifts_hash_independently():
    """负向对照：改 fields（不加口径）与改口径（不动 fields）各自独立漂移，
    证明口径是主键一部分，而非可忽略元数据。"""
    base = _mk(calibers=[CaliberField(name=CALIBER_ADJUST_MODE, value="qfq")])
    # 改字段值域
    changed_field = _mk(
        calibers=[CaliberField(name=CALIBER_ADJUST_MODE, value="qfq")],
        fields=(
            FieldSpec(name="date", dtype="date"),
            FieldSpec(name="asset", dtype="string"),
            FieldSpec(name="close", dtype="float64", min_value=0.0),
        ),
    )
    # 改口径
    changed_caliber = _mk(
        calibers=[CaliberField(name=CALIBER_ADJUST_MODE, value="bqfq")],
    )
    assert changed_field.content_hash() != base.content_hash()
    assert changed_caliber.content_hash() != base.content_hash()


def test_caliber_without_value_hashes_distinctly():
    """口径字段声明但值为空，仍参与哈希（维度存在与否本身是口径的一部分）。"""
    empty = _mk(calibers=[CaliberField(name=CALIBER_ADJUST_MODE, value="")])
    filled = _mk(calibers=[CaliberField(name=CALIBER_ADJUST_MODE, value="qfq")])
    assert empty.content_hash() != filled.content_hash()
