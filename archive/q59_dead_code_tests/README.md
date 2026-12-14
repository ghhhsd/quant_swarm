# Q59 死代码测试归档（2026-12-14）

本目录保存从 `src/quant_swarm/tests` 迁出的、依赖生产不可达模块的测试用例。
原始测试文件按原相对路径逐字保留；混合文件的归档版保留拆分前全文，
主套件只留下不依赖死模块的用例。

**默认不执行**：pytest 的 `testpaths` 仅含 `src/quant_swarm/tests`，本目录不在其中。
如需重跑这些用例，须先恢复对应生产模块（见 `docs/greenfield_refactor_design.md` §3.5）。
