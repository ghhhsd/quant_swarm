"""P1 治理入口可运行命令守卫（Q111）。

覆盖：
1. run_review 纯编排：真实数据源 → 治理，产出 ReviewRunResult（含 run_id）；
2. run_id / panel_fingerprint 空值拒绝（不可无身份观察）；
3. 同 run 重复跑：第二次全部去重（窗口 key 幂等）；
4. 脚本结构：main + __main__ guard + argparse --help 冒烟 rc=0。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from qledger import events as flow_events
from qledger.event_log import create_event_log
from qpanel import Panel
from qpanel.artifact import Provenance

from qagents.l6_skillstore.lifecycle_review import ReviewRunResult, run_review


ROOT = Path(__file__).resolve().parents[3]


def _panel_with_momentum():
    T, A = 700, 6
    rng = np.random.default_rng(5)
    drift = np.linspace(0.0003, 0.0011, A)
    eps = rng.normal(0, 0.008, size=(T, A))
    fwd = np.zeros((T, A))
    fwd[0] = drift + eps[0]
    for t in range(1, T):
        fwd[t] = drift + 0.6 * (fwd[t - 1] - drift) + eps[t]
    close = np.zeros((T, A))
    close[0] = 10.0
    for t in range(1, T):
        close[t] = close[t - 1] * (1 + fwd[t - 1])
    factor = np.zeros((T, A))
    factor[1:] = fwd[:-1]
    return Panel(
        fields={"close": close, "momentum": factor},
        dates=[f"d{i}" for i in range(T)],
        assets=[f"A{a}" for a in range(A)],
        contract_hash="cli-test", artifact_id="fp-cli-001",
        provenance=Provenance.PUBLISHED,
    )


def _seed(log):
    log.append(flow_events.FACTOR_STATE_TRANSITION, {
        "fid": "h-cli", "from_state": "shadow", "to_state": "active",
        "oos_sharpe": 0.9, "oos_ic": 0.1, "reason": "seed",
    })
    log.append(flow_events.PROMOTED, {
        "fid": "h-cli", "hid": "h-cli", "expression": "momentum",
        "round_idx": 0,
    })


def test_run_review_end_to_end(tmp_path):
    from qagents.l6_skillstore.factor_lifecycle import FactorLifecycleManager

    log = create_event_log(str(tmp_path / "e.db"))
    _seed(log)
    manager = FactorLifecycleManager(log)
    result = run_review(
        manager=manager, event_log=log, panel=_panel_with_momentum(),
        panel_fingerprint="fp-cli-001", run_id="run-cli-1",
        train_window=300, oos_window=200, step=50,
    )
    assert isinstance(result, ReviewRunResult)
    assert result.run_id == "run-cli-1"
    assert len(result.source.observations) == 1
    obs = result.source.observations[0]
    assert obs.oos_ic is not None, "真实面板下 IC 必须算出"
    # 观察事件落库，IC 可用性标志为真
    evs = log.query(flow_events.FACTOR_OOS_OBSERVATION)
    assert len(evs) == 1
    assert evs[0].payload["oos_ic_available"] is True


def test_run_review_rejects_blank_identity(tmp_path):
    from qagents.l6_skillstore.factor_lifecycle import FactorLifecycleManager

    log = create_event_log(str(tmp_path / "e.db"))
    manager = FactorLifecycleManager(log)
    with pytest.raises(ValueError, match="run_id"):
        run_review(manager=manager, event_log=log, panel=_panel_with_momentum(),
                   panel_fingerprint="fp", run_id="")
    with pytest.raises(ValueError, match="panel_fingerprint"):
        run_review(manager=manager, event_log=log, panel=_panel_with_momentum(),
                   panel_fingerprint="", run_id="r")


def test_run_review_idempotent_second_run(tmp_path):
    """同窗口 key 第二次跑 → 去重（skipped_duplicate 命中）。"""
    from qagents.l6_skillstore.factor_lifecycle import FactorLifecycleManager

    log = create_event_log(str(tmp_path / "e.db"))
    _seed(log)
    manager = FactorLifecycleManager(log)
    kw = dict(manager=manager, event_log=log, panel=_panel_with_momentum(),
              panel_fingerprint="fp-cli-001",
              train_window=300, oos_window=200, step=50)
    first = run_review(run_id="run-cli-1", **kw)
    second = run_review(run_id="run-cli-2", **kw)
    # 第二次数据源仍产出观察（数据源不查重），但 review_cycle 去重
    assert len(second.source.observations) == 1
    assert len(second.review["skipped_duplicate"]) == 1, \
        "跨 run 同窗口必须被 observation_ref 去重"
    # 观察事件只写一次（Q111：从 OBSERVATION 事件重建去重锚点，
    # 即便状态未变不写 transition，同窗口也不重复写观察）
    obs_events = log.query(flow_events.FACTOR_OOS_OBSERVATION)
    assert len(obs_events) == 1, \
        "同窗口第二次跑不得再写观察事件（去重锚点在 OBSERVATION 上）"


def test_script_structure_and_help_smoke():
    script = ROOT / "scripts" / "run_l6_lifecycle_review.py"
    assert script.exists()
    src = script.read_text(encoding="utf-8")
    assert "def main(" in src
    assert "__main__" in src
    proc = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT),
    )
    assert proc.returncode == 0, proc.stderr[-300:]
    assert "usage:" in (proc.stdout + proc.stderr).lower()
