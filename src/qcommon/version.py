"""项目版本号唯一真相源。

Q99 起从 quant_swarm/__init__.py 迁入 qcommon（跨层中立包）。
qops.composition_root 用本模块声明 code_version（实验锚点字段），
不再依赖任何旧 quant_swarm 路径。版本号与 pyproject.toml 的
``[project].version`` 保持一致，由 test_doc_baseline/test_version 守卫。
"""
__version__ = "6.24.0"

__all__ = ["__version__"]
