"""一次性迁移脚本：把 append("字面量") 替换为 append(常量)，并加 import。

用法：python scripts/migrate_event_literals.py [--apply]
默认 dry-run 只打印改动；--apply 才真正写文件。
"""
import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, "src")
import quant_swarm.core.events as E  # noqa: E402

val2const = {
    getattr(E, n): n
    for n in dir(E)
    if n.isupper() and isinstance(getattr(E, n), str)
    and n not in ("FLOW_EVENTS", "ALL_EVENTS")
}

SRC = Path("src/quant_swarm")  # 遍历的生产源码根（相对项目根）
APPLY = "--apply" in sys.argv


def process_file(f: Path):
    text = f.read_text(encoding="utf-8")
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None

    # 收集该文件 append 字面量 -> 常量名
    needs = {}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "append"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            v = node.args[0].value
            if v in val2const and re.fullmatch(r"[a-z][a-z0-9_]*", v):
                needs[v] = val2const[v]

    if not needs:
        return None

    # 检查已有 import
    already = set()
    as_alias = None
    for line in text.splitlines():
        m = re.match(r"from\s+core\.events\s+import\s+(.+)", line)
        if m:
            for name in re.split(r"[,\s]+", m.group(1)):
                name = name.strip()
                if name:
                    already.add(name)
        m2 = re.match(r"(?:import\s+core\.events|from\s+core\s+import\s+events)\s+as\s+(\w+)", line)
        if m2:
            # 已有别名导入（如 import core.events as E / from core import events as flow_events）
            as_alias = m2.group(1)
        m3 = re.match(r"from\s+core\s+import\s+events\b(?!\s+as)", line)
        if m3:
            # from core import events（无别名），后续用 events.常量
            as_alias = "events"

    # 常量名已在模块内定义（本地定义）则无需 import
    module_names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name):
                    module_names.add(t.id)
        elif isinstance(node, (ast.ImportFrom, ast.Import)):
            for a in node.names:
                module_names.add(a.asname or a.name.split(".")[-1])

    to_import = sorted(
        c for c in needs.values()
        if c not in already and c not in module_names
    )
    if as_alias:
        # 通过别名引用，无需逐个 import
        to_import = []

    # 替换 append 字面量
    # 用正则替换：append("xxx") 或 append('xxx')
    def repl(m):
        v = m.group(2)
        if v in needs:
            c = needs[v]
            if as_alias:
                return f"append({as_alias}.{c}"
            return f"append({c}"
        return m.group(0)

    new_text = re.sub(
        r'append\(\s*(["\'])([a-z][a-z0-9_]*)\1',
        repl,
        text,
    )

    if to_import and as_alias is None:
        # 找插入点：最后一个 import 语句之后
        lines = new_text.splitlines(keepends=True)
        insert_idx = 0
        for i, line in enumerate(lines):
            if re.match(r"^(import|from)\s", line):
                insert_idx = i + 1
        imp_line = f"from core.events import {', '.join(to_import)}\n"
        # 避免重复空行
        if insert_idx < len(lines) and lines[insert_idx].strip() == "":
            insert_idx += 1
        lines.insert(insert_idx, imp_line)
        new_text = "".join(lines)

    return (f, len(needs), to_import, new_text)


def main():
    results = []
    for f in SRC.rglob("*.py"):
        if "__pycache__" in str(f) or "tests" in f.parts:
            continue
        r = process_file(f)
        if r:
            results.append(r)

    for f, n, to_import, new_text in results:
        if not to_import and not APPLY:
            pass
        print(f"{f.relative_to(SRC)}: {n} 处字面量, 需 import {len(to_import)} 个常量")
        for c in to_import:
            print(f"    + {c}")
        if APPLY:
            f.write_text(new_text, encoding="utf-8")

    print(f"\n共 {len(results)} 个文件需要处理")
    if not APPLY:
        print("（dry-run 模式，未写文件；加 --apply 执行）")


if __name__ == "__main__":
    main()
