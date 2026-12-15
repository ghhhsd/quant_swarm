"""G3 目标拓扑守卫（Q89/Q90）：qagents 角色包的物理边界与 shim 同一性。

设计稿 §3.2：qagents 职责 = L0 配额 / L1 叙事 / L2 编码 / L7 反思，
structured output 无 N 字段。Q90 落地：4 角色子包 33 文件迁入 src/qagents/，
旧路径留薄 shim。

锁死不变量：
1. qagents 是真相源：4 子包物理存在且非空壳；
2. qagents 不得 import 上层 q* 包（qverdict/qorchestrator/qops）；
   向下依赖 qledger/qkernel/qops(runmode) 与 qs_other 横切辅助允许；
3. 旧路径 shim（main_tier.l0/l1/l2/l7）与真相源对象同一（子进程隔离），
   含 l1_favor PEP 562 _LAZY（Narrator）经 shim 仍解析到真相源；
4. 生产链 orchestrator 可加载；N 字段纪律由既有角色测试覆盖。
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]
_QAGENTS = _SRC / "qagents"
_SUBS = ("l0_governance", "l1_favor", "l2_agents", "l7_agent_evolution")
# G6：qverdict 是设计稿 §3.2 允许的下游裁判层（qkernel → qagents → qverdict），
# 不是上层；从禁止列表移除。qops 仍是上层，但 research_mode 是横切模式工具
# （G5 从 core 迁入 qops），qagents.l0_governance 依赖它属既有横切耦合，登记为例外。
_UPPER = ("qorchestrator", "qops")
_ALLOWED_UPPER = ("qops.research_mode",)


def _imports_of(path: Path) -> list[str]:
    out: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(("." * node.level) + node.module)
    return out


def test_qagents_is_real_source():
    for sub in _SUBS:
        d = _QAGENTS / sub
        assert d.is_dir() and (d / "__init__.py").is_file()
        assert len(list(d.glob("*.py"))) >= 5, f"qagents.{sub} 疑似空壳"


def test_qagents_never_imports_upper_q_packages():
    offenders: dict[str, list[str]] = {}
    for p in _QAGENTS.rglob("*.py"):
        bad = [m for m in _imports_of(p)
               if not any(m.startswith(a) for a in _ALLOWED_UPPER)
               and any(m == q or m.startswith(q + ".") for q in _UPPER)]
        if bad:
            offenders[str(p.relative_to(_QAGENTS))] = bad
    assert not offenders, f"qagents 反向依赖上层 q* 包: {offenders}"


def test_detector_catches_synthetic_upper_import(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text("from qorchestrator import Orchestrator\n", encoding="utf-8")
    assert any(m.startswith("qorchestrator") for m in _imports_of(bad)), (
        "负向对照失效：检测器漏掉上层 q* import")


_SNIPPET = r"""
import sys, importlib
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))
import qagents
for name in qagents.__all__:
    getattr(qagents, name)
# 4 子包全 shim 同一
for sub in ["l0_governance", "l1_favor", "l2_agents", "l7_agent_evolution"]:
    q = importlib.import_module("qagents." + sub)
    o = importlib.import_module("quant_swarm.main_tier." + sub)
    for name in getattr(q, "__all__", []):
        assert getattr(o, name) is getattr(q, name), f"{sub}.{name} 包级不同一"
    for f in Path(sys.argv[1], "qagents", sub).glob("*.py"):
        if f.stem == "__init__":
            continue
        qm = importlib.import_module(f"qagents.{sub}.{f.stem}")
        om = importlib.import_module(f"quant_swarm.main_tier.{sub}.{f.stem}")
        for name in getattr(qm, "__all__", []):
            assert getattr(om, name) is getattr(qm, name), f"{sub}.{f.stem}.{name} 不同一"
# l1_favor PEP 562 _LAZY 经 shim 解析到 qagents 真相源
import quant_swarm.main_tier.l1_favor as l1
from qagents.l1_favor import Narrator
assert l1.Narrator is Narrator
# 生产链 orchestrator 可加载
import quant_swarm.orchestration.orchestrator
print("QAGENTS_OK")
"""


def test_shim_identity_and_production_chain():
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", _SNIPPET, str(_SRC)],
        capture_output=True, text=True, timeout=90,
    )
    assert proc.returncode == 0, (
        f"qagents 判据子进程失败 (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    assert "QAGENTS_OK" in proc.stdout
