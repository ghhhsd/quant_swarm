"""数据契约测试。"""
import pytest

from quant_swarm.core.data import (
    DataContract, FieldSpec, DEFAULT_DATA_CONTRACT, DATA_CONTRACT,
    get_field_types, MISSING_POLICY_NAN,
)


def test_contract_fields():
    names = DEFAULT_DATA_CONTRACT.get_field_names()
    assert "date" in names
    assert "asset" in names
    assert "returns" in names


def test_contract_index_validation():
    with pytest.raises(ValueError):
        DataContract(
            contract_id="test", version="1.0",
            time_index_field="nonexistent",
            asset_id_field="asset",
            fields=(FieldSpec("asset", "string"),),
        )


def test_contract_duplicate_fields():
    with pytest.raises(ValueError):
        DataContract(
            contract_id="test", version="1.0",
            time_index_field="date", asset_id_field="asset",
            fields=(
                FieldSpec("date", "date"),
                FieldSpec("asset", "string"),
                FieldSpec("asset", "string"),
            ),
        )


def test_contract_content_hash():
    h1 = DEFAULT_DATA_CONTRACT.content_hash()
    h2 = DEFAULT_DATA_CONTRACT.content_hash()
    assert h1 == h2


def test_field_spec_validate():
    spec = FieldSpec("price", "float64", min_value=0.0)
    assert spec.validate_value(10.0)
    assert not spec.validate_value(-1.0)


def test_missing_policy_validation():
    with pytest.raises(ValueError):
        FieldSpec("x", "float64", missing_policy="unknown")


def test_compat_data_contract():
    assert "returns" in DATA_CONTRACT
    assert DATA_CONTRACT["returns"] == "float64"
    assert get_field_types() == DATA_CONTRACT