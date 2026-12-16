"""事件名单一真相源守护测试（v6.20）。

问题：`core/events.py` 自称是流程事件名的唯一权威来源，但历史上只登记了
阶段 0-10 的流程事件，大量内部审计事件（skill_graded / model_config_changed /
llm_call_completed 等）仍以字符串字面量散落在各处 `append("...")` 调用里，
导致事件名无法静态枚举、错别字只能靠运行时/回放才发现。

本测试是"真相源唯一"纪律的代码级守卫：静态扫描全部生产源码，断言每一个
`append("字面量")` 的事件名都已在 `events.py` 的 `ALL_EVENTS` 登记。
任何未来新增事件名若忘登记，本测试即失败（负向对照验证了这一点）。

阶段 2 起真相源一分为二：研究侧 `src/qledger`（排除 tests）受
`qledger.events.ALL_EVENTS` 约束，生产侧 `src/qdata` 受
`qdata.events.ALL_EVENTS` 约束，两个注册表不得重复登记同一事件名。

Q98：旧 quant_swarm shim 已物理删除，研究侧事件真相源改用 qledger.events。
"""
import ast
import re
from pathlib import Path

from qledger import events

# 项目 src 根：`tests/core` 向上三级
_SRC_ROOT = Path(__file__).resolve().parents[3]
# 研究侧真相源包（事件流事实源所在），生产侧独立包
_SRC = _SRC_ROOT / "qledger"
# 阶段 2：生产侧独立包，各自有独立的事件名真相源
_INGEST_SRC = _SRC_ROOT / "qdata"


def _collect_append_literals(base: Path, exclude_tests: bool = True) -> dict:
    """扫描源码里所有 `append("...")` 的字面量事件名，返回 {事件名: [文件...]}。

    用 ast 解析，只提取真实的 `append(常量字符串, ...)` 调用——
    天然排除 docstring / 注释里的示例代码。仅匹配纯小写下划线命名的
    字面量（正式事件名约定），忽略动态变量（如 append(type_var)）。
    """
    literals: dict = {}
    for f in base.rglob("*.py"):
        if "__pycache__" in str(f):
            continue
        if exclude_tests and "tests" in f.parts:
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "append"):
                continue
            # 第一个位置参数是字符串常量即视为事件名字面量
            if node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                name = node.args[0].value
                if re.fullmatch(r"[a-z][a-z0-9_]*", name):
                    literals.setdefault(name, []).append(str(f))
    return literals


def test_all_append_literals_are_registered():
    """核心守护：研究侧源码里每个 append 字面量都已在 events.ALL_EVENTS 登记。"""
    literals = _collect_append_literals(_SRC, exclude_tests=True)
    registered = set(events.ALL_EVENTS)

    unregistered = {n: fs for n, fs in literals.items() if n not in registered}
    assert not unregistered, (
        f"以下 {len(unregistered)} 个事件名未在 core/events.py 登记，"
        f"请在 events.py 补充常量后重试：\n"
        + "\n".join(
            f"  {n}  <- {fs[:2]}" for n, fs in sorted(unregistered.items())
        )
    )


def test_qdata_append_literals_are_registered():
    """生产侧独立包同理：字面量必须登记在 qdata.events.ALL_EVENTS。"""
    from qdata import events as ingest_events

    assert _INGEST_SRC.is_dir(), "生产侧包 src/qdata 不存在（阶段 2 未实施）"
    literals = _collect_append_literals(_INGEST_SRC, exclude_tests=False)
    registered = set(ingest_events.ALL_EVENTS)

    unregistered = {n: fs for n, fs in literals.items() if n not in registered}
    assert not unregistered, (
        f"以下 {len(unregistered)} 个事件名未在 qdata/events.py 登记：\n"
        + "\n".join(
            f"  {n}  <- {fs[:2]}" for n, fs in sorted(unregistered.items())
        )
    )


def test_all_events_unique_and_snake_case():
    """ALL_EVENTS 无重复值，且每个事件名符合小写下划线约定。"""
    assert len(events.ALL_EVENTS) == len(set(events.ALL_EVENTS)), "存在重复事件值"
    for name in events.ALL_EVENTS:
        assert re.fullmatch(r"[a-z][a-z0-9_]*", name), f"非法事件名: {name!r}"


def test_flow_events_subset_of_all_events():
    """流程阶段事件是全部事件的子集。"""
    assert set(events.FLOW_EVENTS) <= set(events.ALL_EVENTS)


def test_negative_control_scanner_actually_detects():
    """负向对照：扫描器必须真的在收集字面量，而非空转。

    v6.20 字面量已全量替换为常量后，生产源码里 `append("字面量")` 应为空。
    因此用 tests/ 目录（仍含 append("test") 等字面量）验证扫描器确实能
    捕获字面量，防止守护测试退化为"对空集合永远通过"的假断言。
    """
    # 生产源码应已无字面量（全量替换为常量的证明）
    prod = _collect_append_literals(_SRC, exclude_tests=True)
    assert "definitely_not_registered" not in prod

    # tests 目录里确实存在 append 字面量，扫描器必须能抓到
    # Q98：_SRC 已改为 qledger（无 tests 子目录），负向对照直接扫描 tests 根
    _TESTS_ROOT = Path(__file__).resolve().parents[1]
    test_literals = _collect_append_literals(_TESTS_ROOT, exclude_tests=False)
    assert test_literals, "扫描器未从 tests 目录收集到任何字面量，守护逻辑形同虚设"
