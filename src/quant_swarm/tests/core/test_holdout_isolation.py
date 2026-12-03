"""Holdout 隔离测试。"""
import pytest
import polars as pl
from quant_swarm.core.storage import HoldoutVault
from quant_swarm.core.event_log import EventLog


def _make_df():
    return pl.DataFrame({"a": [1, 2, 3]})


def test_authorized_access(tmp_path):
    """授权访问。"""
    log = EventLog(str(tmp_path / "events.jsonl"))
    vault = HoldoutVault(str(tmp_path / "holdout"),
                         allowed_requesters=["final_eval"],
                         event_log=log)
    # 写入数据
    partition_dir = tmp_path / "holdout" / "date=2025-01-01"
    partition_dir.mkdir(parents=True)
    _make_df().write_parquet(partition_dir / "data.parquet")

    df = vault.read("date=2025-01-01", requester="final_eval")
    assert df is not None
    assert df.height == 3


def test_unauthorized_access(tmp_path):
    """未授权访问被拒。"""
    log = EventLog(str(tmp_path / "events.jsonl"))
    vault = HoldoutVault(str(tmp_path / "holdout"),
                         allowed_requesters=["final_eval"],
                         event_log=log)
    df = vault.read("date=2025-01-01", requester="unknown")
    assert df is None


def test_access_logged(tmp_path):
    """访问写事件。"""
    log = EventLog(str(tmp_path / "events.jsonl"))
    vault = HoldoutVault(str(tmp_path / "holdout"),
                         allowed_requesters=["final_eval"],
                         event_log=log)
    vault.read("date=2025-01-01", requester="final_eval")
    vault.read("date=2025-01-01", requester="unknown")

    access_log = vault.get_access_log()
    assert len(access_log) == 2