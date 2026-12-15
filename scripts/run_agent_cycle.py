"""兼容 shim：链 B 生产组合根真相源已迁至 `qops.composition_root`（Q91）。

本文件只保留两件旧入口承诺：① 无安装环境下把 `src/` 放进 sys.path；② 公开
`build_llm` / `build_experiment_anchor` / `main` 等函数供既有测试与脚本调用。
装配逻辑全部在 qops 包内，任何修改都必须改真相源，shim 不承载行为。

显式 re-export 而非 PEP 562：与 `qorchestrator.run_single_round` 同类问题，
惰性属性会被 import machinery 写入的同名模块对象遮蔽，改变公开 API。
"""
from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))

from qops.composition_root import (  # noqa: E402
    _build_panel,
    _load_env,
    build_experiment_anchor,
    build_llm,
    main,
)

__all__ = [
    "_build_panel", "_load_env", "build_experiment_anchor", "build_llm", "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
