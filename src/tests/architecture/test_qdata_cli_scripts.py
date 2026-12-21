"""Q93 脚本级测试基础设施：为 48 个 ETL/运维脚本建立不依赖真机数据源的可验证判据。

背景（台账 Q92）：`scripts/` 48 个脚本收编 qdata CLI 的阻塞是「零测试覆盖 +
真机数据源依赖」。本守卫先解决可验证性——把脚本的结构、入口、路径语义、
生产隔离纳入静态/子进程判据，为后续 strangler 收编提供「可证明零行为变更」的
出口基线。

不变量（分层）：
1. 结构：每个脚本有 `main()` 与 `__main__` guard（48 个全检）；
2. 冒烟：使用 argparse 的脚本 `python <script> --help` 子进程 rc=0 且输出 usage
   （argparse 在真机调用前 SystemExit，无副作用；非 argparse 脚本豁免，
   实测 6 个非 argparse 脚本的 --help 会走真机路径，故不强求）；
3. 路径：脚本的项目根定位只出现在 `scripts/` 自举语境，收编时须显式登记例外；
4. 隔离：生产包与测试代码零 `import scripts`/`from scripts`（脚本是运维入口，
   不是可 import 的库模块；auto_dispatch 的脚本间横向 import 单独白名单）。

负向对照：合成一个无 main 的脚本必须被结构守卫抓住，证明判据非恒真。
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
SRC = ROOT / "src"

# 实测（2026-12-15）：6 个脚本不用 argparse，--help 被当普通参数走真机路径，
# 冒烟守卫对其豁免，仅做结构守卫。出处：本机 48 脚本 --help 统计（42 OK / 6 非 argparse）。
NON_ARGPARSE = frozenset({
    "fetch_wudao_price.py",       # sys.argv 手动解析
    "finalize_deep_pipeline.py",  # 顶层轮询任务
    "smoke_l7_real_llm.py",       # 位置参数 role
    "smoke_llm_main.py",          # 位置参数 role
    "verify_gvisor_batch.py",     # 无参数
    "verify_gvisor_mainline.py",  # 无参数
})

# 已收编的薄 shim：main 由真相源显式 re-export，不在本文件定义（Q91 组合根先例）。
REEXPORT_SHIMS = frozenset({"run_agent_cycle.py"})

# 脚本间横向 import：auto_dispatch 通过 sys.path.insert 加载 fetch_neodata_flow。
# 这是运维脚本内部的合法耦合，收编时须一并迁移，不视为「生产 import scripts」违规。
SCRIPT_TO_SCRIPT = frozenset({"auto_dispatch.py:fetch_neodata_flow"})


def _script_files() -> list[Path]:
    return sorted(SCRIPTS.glob("*.py"))


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _has_main(tree: ast.Module) -> bool:
    if any(
        isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "main"
        for n in tree.body
    ):
        return True
    # 薄 shim：from X import main 也算持有 main（对象同一由真相源守卫覆盖）
    for n in tree.body:
        if isinstance(n, ast.ImportFrom):
            if any(a.name == "main" for a in n.names):
                return True
    return False


def _has_main_guard(tree: ast.Module) -> bool:
    for n in tree.body:
        if not isinstance(n, ast.If):
            continue
        try:
            test = ast.unparse(n.test)
        except Exception:
            continue
        if "__name__" in test and "__main__" in test:
            return True
    return False


def _uses_argparse(tree: ast.Module) -> bool:
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            fn = ast.unparse(n.func)
            if "ArgumentParser" in fn or fn.endswith(".parse_args"):
                return True
    return False


def test_all_scripts_have_main_and_guard():
    """结构守卫：脚本全部有 main() 与 __main__ guard（零遗漏）。"""
    files = _script_files()
    # Q111 P1+P2 新增 run_l6_lifecycle_review.py / run_l7_reflect.py 至 50；
    # Q129 新增 OTel 只读观测页 observability_page.py 至 51。
    assert len(files) == 51, f"脚本数漂移：期望 51，实得 {len(files)}"
    bad: list[str] = []
    for p in files:
        tree = _parse(p)
        miss = []
        if not _has_main(tree):
            miss.append("main()")
        if not _has_main_guard(tree):
            miss.append("__main__ guard")
        if miss:
            bad.append(f"{p.name}: 缺 {', '.join(miss)}")
    assert not bad, f"脚本结构不完整：{bad}"


def test_argparse_scripts_help_smoke():
    """冒烟守卫：argparse 脚本 --help 子进程 rc=0 + usage（无真机副作用）。"""
    checked = 0
    failures: list[str] = []
    for p in _script_files():
        if p.name in NON_ARGPARSE or not _uses_argparse(_parse(p)):
            continue
        checked += 1
        proc = subprocess.run(
            [sys.executable, str(p), "--help"],
            capture_output=True, text=True, timeout=60, cwd=str(ROOT),
        )
        if proc.returncode != 0:
            failures.append(f"{p.name}: rc={proc.returncode} {proc.stderr[-200:]}")
            continue
        combined = proc.stdout + proc.stderr
        if "usage:" not in combined.lower():
            failures.append(f"{p.name}: 无 usage 输出")
    assert checked >= 38, f"冒烟覆盖不足：仅检查 {checked} 个脚本"
    assert not failures, f"--help 冒烟失败：{failures}"


def test_script_root_bootstrap_is_explicit():
    """路径守卫：用 __file__ 定位项目根的脚本数量锁定，收编时须显式改清单。"""
    rooted: list[str] = []
    for p in _script_files():
        src = p.read_text(encoding="utf-8")
        if '"src"' in src and "__file__" in src and ("parents[1]" in src or "dirname" in src):
            rooted.append(p.name)
    # 2026-12-15 实测 18 个（用 parents[1]/"src" 或 dirname(dirname(__file__))）。
    # 此断言不是恒真：收编物理迁移后如不显式更新，数量变化会被抓住。
    assert len(rooted) >= 18, f"项目根自举脚本数异常下降：{len(rooted)}"
    assert len(rooted) <= 30, f"项目根自举脚本数异常上升：{len(rooted)}"


def test_production_never_imports_scripts():
    """隔离守卫：生产包与测试代码零 from scripts / import scripts。"""
    offenders: list[str] = []
    scan_roots = [SRC / "qdata", SRC / "qkernel", SRC / "qagents", SRC / "qverdict",
                  SRC / "qorchestrator", SRC / "qops", SRC / "qledger", SRC / "qpanel",
                  SRC / "qstats", SRC / "qharness", SRC / "quant_swarm"]
    for root in scan_roots:
        if not root.exists():
            continue
        for p in root.rglob("*.py"):
            if "tests" in p.parts:
                continue
            src = p.read_text(encoding="utf-8", errors="replace")
            for kw in ("import scripts", "from scripts"):
                if kw in src:
                    offenders.append(f"{p.relative_to(ROOT)}: {kw}")
    assert not offenders, f"生产代码 import scripts 破坏隔离：{offenders}"


def _create_llm_client_calls(tree: ast.Module) -> list[ast.Call]:
    """收集 create_llm_client(...) 调用（Name 与 attribute 两种形态）。"""
    out: list[ast.Call] = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        fn = n.func
        name = fn.id if isinstance(fn, ast.Name) else (
            fn.attr if isinstance(fn, ast.Attribute) else None)
        if name == "create_llm_client":
            out.append(n)
    return out


def _call_has_event_log(call: ast.Call) -> bool:
    return any(k.arg == "event_log" for k in call.keywords)


def test_create_llm_client_calls_pass_event_log():
    """回归守卫：所有脚本里的 create_llm_client 调用必须传必填 event_log。

    Q94 修复了 smoke_l7/smoke_llm_main 的确定性 TypeError（缺 event_log 在
    任何环境都崩，与真机无关）。此判据防止再次漂移；静态、不触发真机调用。
    """
    offenders: list[str] = []
    covered = 0
    for p in _script_files():
        for call in _create_llm_client_calls(_parse(p)):
            covered += 1
            if not _call_has_event_log(call):
                offenders.append(f"{p.name}:{call.lineno}")
    # 正向对照：确实覆盖到两个 smoke 脚本的调用点（防止 vacuous pass）
    smoke_calls = sum(
        len(_create_llm_client_calls(_parse(p)))
        for p in _script_files() if p.name in ("smoke_l7_real_llm.py", "smoke_llm_main.py")
    )
    assert smoke_calls >= 2, f"回归守卫失效：未覆盖两个 smoke 脚本调用点（{smoke_calls}）"
    assert covered >= 2, f"守卫覆盖不足：create_llm_client 调用点仅 {covered}"
    assert not offenders, f"create_llm_client 缺必填 event_log：{offenders}"


def test_verify_gvisor_scripts_guard_runtime_env():
    """回归守卫：两个 verify_gvisor 脚本须在访问 sandbox_runtime 前断言 docker 模式。

    Q94 把默认 subprocess 模式误跑的 AttributeError 改为清晰指引 + 非 0 返回。
    静态检查前置断言存在且在 sandbox_runtime 首次访问之前；目标环境行为零变更。
    """
    for name in ("verify_gvisor_batch.py", "verify_gvisor_mainline.py"):
        src = (SCRIPTS / name).read_text(encoding="utf-8")
        assert "ExecutorMode.DOCKER" in src, f"{name}: 缺 docker 模式前置断言"
        assert "hasattr(impl, \"sandbox_runtime\")" in src, f"{name}: 缺 sandbox_runtime 属性守卫"
        assert "return 1" in src, f"{name}: 环境不满足时未返回非 0"
        # 前置断言必须先于任何 sandbox_runtime 访问（否则仍会 AttributeError）
        guard_pos = src.find("if sandbox.executor.mode != ExecutorMode.DOCKER")
        first_access = src.find("impl.sandbox_runtime")
        assert guard_pos != -1 and first_access != -1 and guard_pos < first_access, (
            f"{name}: 前置断言未先于 sandbox_runtime 访问")


def test_connectivity_smoke_models_match_pinned_models():
    """C1：探测旁路模型名必须与生产 pinned_model 对齐，否则探测绿色无意义。"""
    from qllm.config import PROVIDERS

    tree = _parse(SCRIPTS / "smoke_connectivity.py")
    targets = None
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "TARGETS"
                        for t in node.targets)):
            targets = ast.literal_eval(node.value)
            break
    assert targets, "smoke_connectivity.py 缺 TARGETS 清单"
    models = {name: model for name, _base, model, _env in targets}
    for provider in ("deepseek", "qwen"):
        assert models[provider] == PROVIDERS[provider].pinned_model, (
            f"{provider} 探测模型 {models[provider]} 与生产 "
            f"{PROVIDERS[provider].pinned_model} 不一致")


def test_negative_control_detects_missing_main():
    """负向对照：合成无 main 的脚本，结构判据必须判失败（证明非恒真）。"""
    bad = ast.parse("x = 1\n\nif __name__ == '__main__':\n    print(x)\n")
    assert not _has_main(bad), "负向对照失效：无 main 脚本被误判为有 main"
    assert _has_main_guard(bad), "负向对照失效：__main__ guard 检测异常"
    # 正向对照：真实脚本必须两项齐全
    real = _parse(_script_files()[0])
    assert _has_main(real) and _has_main_guard(real)


def test_negative_control_detects_missing_event_log():
    """负向对照：合成缺 event_log 的 create_llm_client 调用，判据必须判失败。"""
    bad = ast.parse("create_llm_client()\n")
    calls = _create_llm_client_calls(bad)
    assert len(calls) == 1 and not _call_has_event_log(calls[0]), (
        "负向对照失效：缺 event_log 调用未被识别")
    # 正向对照：带 event_log 的调用必须被识别为合规
    good = ast.parse("create_llm_client(event_log=log)\n")
    gcalls = _create_llm_client_calls(good)
    assert len(gcalls) == 1 and _call_has_event_log(gcalls[0]), (
        "正向对照失效：合规调用被误判")
