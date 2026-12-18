"""P3：随仓库分发的样例事件库链完整性守卫（防跨段断裂回归）。"""
from pathlib import Path

from qledger.event_log import ChainVerifier


def _repo_root() -> Path:
    # tests/core/test_xxx.py -> 项目根
    return Path(__file__).resolve().parents[3]


def test_sample_jsonl_chain_intact():
    """样例库 scripts/events.jsonl 若存在则链必须完整（Q125/P3 修复后锁定）。

    注意：`events.jsonl` 被 .gitignore 忽略（本地历史产物，未入库），因此
    测试在文件缺省时跳过——不能要求干净 clone 的仓库必须有这个未跟踪文件。
    """
    sample = _repo_root() / "scripts" / "events.jsonl"
    if not sample.exists():
        import pytest
        pytest.skip("样例库 scripts/events.jsonl 不存在（gitignore 本地产物）")
    errors = ChainVerifier.verify_from_file(str(sample))
    assert errors == [], f"样例库链断裂: {errors[:3]}"
