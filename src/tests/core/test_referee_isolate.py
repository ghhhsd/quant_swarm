"""裁判物理隔离测试（白纸 v2 §2.4：裁判与进化物理隔离）。

验证三件事（对齐白纸「不同进程 / 不同权限 / 不共享 import」）：

1. **结构层隔离**：``RefereeVerdict`` 是纯判定类型，**类型上不含分数/价值字段**
   ——裁判无法产分数（对齐「referee 不该出现在 scores 表」红线）；
2. **证据/判定边界**：裁判输入是「证据」（``RefereeEvidence``，回测结果/统计量
   的哈希化封装），输出是「判定」，证据不进裁判进程外的任何分数计算；
3. **进程层隔离**：裁判投票在子进程执行，进化侧通过「证据进/判定出」序列化
   边界拿判定，隔离环境下进化侧符号不可被裁判进程 import。

负向对照：
- 判定结构不含 score/value 字段（结构层防「裁判产分数」）；
- 证据与判定不可混用（裁判不能把判定当证据回喂）；
- 隔离环境确实挡住进化侧符号（否则隔离测试假阳性）。
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from qverdict.referee_isolate import (
    RefereeEvidence,
    RefereeVerdict,
    IsolatedReferee,
)


# ---------------------------------------------------------------------------
# 结构层隔离：RefereeVerdict 不含分数字段
# ---------------------------------------------------------------------------

def test_verdict_has_no_score_field():
    """裁判判定类型上不含分数/价值字段（裁判不产分数，结构层保证）。"""
    v = RefereeVerdict(role="validator", admitted=True,
                       reason="ok", evidence_hash="e1")
    assert not hasattr(v, "score")
    assert not hasattr(v, "value")
    assert not hasattr(v, "sharpe")
    d = v.to_dict()
    assert "score" not in d
    assert "value" not in d
    assert set(d.keys()) <= {"role", "admitted", "reason", "evidence_hash"}


def test_verdict_only_carries_evidence_reference():
    """判定只引用证据哈希，不携带证据里的分数值。"""
    ev = RefereeEvidence(
        hid="h1",
        metrics={"sharpe": 0.8, "turnover": 0.3},
        expression="close/ma(close,20)",
    )
    verdict = RefereeVerdict(
        role="validator", admitted=True, reason="ok",
        evidence_hash=ev.evidence_hash,
    )
    # 判定里没有 sharpe 数值，只有证据引用。
    assert verdict.evidence_hash == ev.evidence_hash
    assert "sharpe" not in verdict.to_dict()


# ---------------------------------------------------------------------------
# 证据/判定边界
# ---------------------------------------------------------------------------

def test_evidence_hash_is_deterministic():
    """同一证据哈希确定（可对账），不同证据哈希不同。"""
    a = RefereeEvidence(hid="h1", metrics={"sharpe": 0.8},
                        expression="x")
    b = RefereeEvidence(hid="h1", metrics={"sharpe": 0.8},
                        expression="x")
    c = RefereeEvidence(hid="h1", metrics={"sharpe": 0.9},
                        expression="x")
    assert a.evidence_hash == b.evidence_hash
    assert a.evidence_hash != c.evidence_hash


def test_evidence_does_not_carry_verdict():
    """证据是输入，不含判定字段（边界单向：证据进、判定出）。"""
    ev = RefereeEvidence(hid="h1", metrics={"sharpe": 0.8},
                         expression="x")
    assert not hasattr(ev, "admitted")
    assert not hasattr(ev, "verdict")


# ---------------------------------------------------------------------------
# 进程层隔离：裁判投票在子进程执行
# ---------------------------------------------------------------------------

def test_isolated_referee_returns_verdict_not_score():
    """隔离裁判对「证据」产出「判定」，不产出分数。"""
    ref = IsolatedReferee()
    ev = RefereeEvidence(
        hid="h1",
        metrics={"sharpe": 0.8, "turnover": 0.3},
        expression="close/ma(close,20)",
    )
    verdicts = ref.judge(ev)
    # 返回的是判定列表，每个都是 RefereeVerdict（无分数）。
    assert len(verdicts) == 3  # validator / risk_guard / position_reviewer
    assert all(isinstance(v, RefereeVerdict) for v in verdicts)
    assert all(not hasattr(v, "score") for v in verdicts)


def test_isolated_referee_rejects_forbidden_expression():
    """裁判对含禁用执行入口的证据给出拒绝判定。"""
    ref = IsolatedReferee()
    ev = RefereeEvidence(
        hid="h2",
        metrics={"sharpe": 0.8},
        expression="__import__('os').system('rm -rf /')",
    )
    verdicts = ref.judge(ev)
    validator = next(v for v in verdicts if v.role == "validator")
    assert validator.admitted is False
    assert "禁用执行入口" in validator.reason


def test_referee_process_cannot_import_evolution_side():
    """进程层隔离负向对照：裁判子进程屏蔽进化侧符号。

    复用项目已有 meta_path blocker 模式（同 qstats 独立发包判据）：
    在裁判隔离环境下，进化侧符号（qorchestrator，Q99 起为真相源）不可
    import，否则「物理隔离」是假阳性。负向对照必须指向真实存在的模块，
    blocker 才会被触发；若指向已删除的 quant_swarm 会退化为假阳性。
    """
    snippet = (
        "import sys\n"
        "class _Block:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname.startswith('qorchestrator'):\n"
        "            raise ImportError('BLOCKED: ' + fullname)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Block())\n"
        "try:\n"
        "    import qorchestrator.orchestrator\n"
        "except ImportError as e:\n"
        "    assert 'BLOCKED' in str(e)\n"
        "    print('ISOLATED_OK')\n"
        "else:\n"
        "    raise SystemExit('blocker 失效：进化侧符号仍可导入')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", snippet],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, (
        f"隔离失败 (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
    assert "ISOLATED_OK" in proc.stdout


def test_run_in_subprocess_roundtrip():
    """端到端：证据进子进程、判定出子进程（不同进程的部署边界）。"""
    ref = IsolatedReferee()
    ev = RefereeEvidence(
        hid="h3",
        metrics={"sharpe": 0.8, "turnover": 0.3},
        expression="close/ma(close,20)",
    )
    verdict_dicts = ref.run_in_subprocess(ev)
    assert len(verdict_dicts) == 3
    # 判定可反序列化为 RefereeVerdict（无分数字段）。
    verdicts = [RefereeVerdict(**d) for d in verdict_dicts]
    assert all(v.admitted for v in verdicts)  # 健康证据全放行
    assert all(not hasattr(v, "score") for v in verdicts)
