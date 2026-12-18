"""export_report 在缺少 cross_cutting_report 时的事件流降级路径（Q127）。

主链只写 ablation_done 摘要，不跑消融编排器，原先导出脚本对主链库恒失败。
本测试锁定：降级只列真实事件 payload，不编造缺失数字；原路径零行为变更；
空库显式失败。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "export_report.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("export_report_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _run(tmp_path, db, out_name="report.md"):
    mod = _load_script()
    out = tmp_path / out_name
    old = sys.argv
    sys.argv = ["export_report.py", "--path", str(db), "--output", str(out)]
    try:
        code = mod.main()
    finally:
        sys.argv = old
    return code, out


def test_fallback_renders_real_events_only(tmp_path):
    """降级报告必须逐项来自真实事件，不伪造 cross_cutting_report。"""
    from qledger.event_log import SqliteEventLog

    db = tmp_path / "real.db"
    log = SqliteEventLog(str(db))
    log.append("ablation_done", {"n_evaluated": 9, "n_admitted": 0,
                                 "skipped": False, "summary_only": True})
    log.append("backtested", {"hid": "h1", "expression": "ts_rank(returns, 5)",
                              "ic": 0.043779})
    log.append("gate_decision", {"fid": "h1", "admitted": False,
                                 "failure_stage": "statistical",
                                 "reasons": ["OOS Sharpe 0.000 < 0.3"]})
    log.append("skill_graded", {"fid": "h1", "target_skill": "codegen",
                                "skill_score": 0.04,
                                "realized_sharpe_raw": -0.17})
    log.append("trial_recorded", {"hid": "h1", "mode": "production",
                                  "counted_in_n": True})

    code, out = _run(tmp_path, db)
    text = out.read_text(encoding="utf-8")
    assert code == 0
    assert "事件流降级" in text
    assert "ts_rank(returns, 5)" in text
    assert "h1" in text and "statistical" in text
    assert "n_evaluated=9" in text
    assert "trial 记录数: 1；计入 N: 1" in text
    # 不得伪造原始事件中不存在的字段
    assert "可证伪基准" not in text
    assert "overall_sharpe_mean" not in text


def test_empty_log_still_fails_explicitly(tmp_path):
    """负向对照：没有任何可用事实时不能静默产出空报告。"""
    from qledger.event_log import SqliteEventLog

    db = tmp_path / "empty.db"
    SqliteEventLog(str(db))
    code, out = _run(tmp_path, db, "empty_report.md")
    assert code == 1
    assert not out.exists()


def test_existing_cross_cutting_report_path_unchanged(tmp_path):
    """原路径零行为变更：有 cross_cutting_report 时仍用原格式与哈希行。"""
    from qledger.event_log import SqliteEventLog

    db = tmp_path / "cross.db"
    log = SqliteEventLog(str(db))
    log.append("cross_cutting_report", {
        "baseline": {"n_rounds": 3, "overall_sharpe_mean": 0.8,
                     "overall_sharpe_std": 0.1, "by_regime": {}},
        "layer_reports": [],
        "final_states": {"L4": "active"},
    })
    code, out = _run(tmp_path, db, "cross.md")
    text = out.read_text(encoding="utf-8")
    assert code == 0
    assert "## 可证伪基准" in text
    assert "轮数: 3" in text
    assert "事件哈希:" in text
    assert "事件流降级" not in text
