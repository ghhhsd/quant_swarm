# ADR-0006：版本口径单一真相源

- 状态：已采纳（Accepted）
- 日期：2026-12-12

## 上下文

项目版本口径曾三分开：README 设计版本 v6.24 / 主设计文档最新 §53 v6.23 / 包版本 6.24.0，且 README 引用主设计文档时滞后（主设计已推进到 §56，README 仍引 §53）。版本漂移导致文档互相矛盾、测试基线口径混乱。

## 决策

- **`docs/version_truth.json` 是版本口径单一真相源**：`package_version`（唯一包版本真相源，由 `pyproject.toml` version 派生）+ `latest_section`（主设计文档最大章节号）+ `design_version`（README 设计版本，与 package_version 大版本对齐）。
- README 头部引用主设计文档的章节号/版本，必须与 `latest_section`/`design_version` 一致。
- 由 `tests/core/test_version_truth.py` 断言防漂移。
- 测试基线数字由 `docs/test_baseline.json` 单一真相源统一，README/各文档的 `CURRENT_BASELINE:` 标记由 `tests/core/test_doc_baseline.py` 断言防漂移。

## 后果

- 正面：版本/基线不再漂移，文档口径可机器校验。
- 负面：任何版本变更必须同步更新 `version_truth.json` 与 README 头部标记，否则护栏测试失败。
