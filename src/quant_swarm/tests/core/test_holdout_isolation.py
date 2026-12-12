"""Holdout 隔离测试。"""
import pytest
import polars as pl
from quant_swarm.core.storage import HoldoutVault, setup_physical_isolation
from quant_swarm.core.event_log import SqliteEventLog


def _make_df():
    return pl.DataFrame({"a": [1, 2, 3]})


def test_authorized_access(tmp_path):
    """授权访问。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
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
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    vault = HoldoutVault(str(tmp_path / "holdout"),
                         allowed_requesters=["final_eval"],
                         event_log=log)
    df = vault.read("date=2025-01-01", requester="unknown")
    assert df is None


def test_empty_requester_rejected(tmp_path):
    """空/非字符串 requester 被拒（v6.24：防伪造）。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    vault = HoldoutVault(str(tmp_path / "holdout"),
                         allowed_requesters=["final_eval"],
                         event_log=log)
    assert vault.read("date=2025-01-01", requester="") is None
    assert vault.read("date=2025-01-01", requester=None) is None


def test_access_logged(tmp_path):
    """访问写事件。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    vault = HoldoutVault(str(tmp_path / "holdout"),
                         allowed_requesters=["final_eval"],
                         event_log=log)
    vault.read("date=2025-01-01", requester="final_eval")
    vault.read("date=2025-01-01", requester="unknown")

    access_log = vault.get_access_log()
    assert len(access_log) == 2


def test_physical_isolation_honest_report(tmp_path):
    """物理隔离：不假装强制，诚实返回 enforced 标志。

    Windows（win32）上必须返回 enforced=false + 说明，POSIX 上才可能 true。
    这条测试锁定「不假装隔离」的契约——避免调用方误以为已经隔离。
    """
    import os
    result = setup_physical_isolation(str(tmp_path / "holdout"))
    assert "enforced" in result
    if os.name == "nt":
        assert result["enforced"] == "false"
        assert "note" in result
    # POSIX 上若 enforced=true，则 mode 应为 700
    if result["enforced"] == "true":
        assert result.get("mode") == "700"