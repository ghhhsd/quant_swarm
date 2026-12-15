# qstats

量化科研统计**纯函数层**（Q89 G1a 由 `quant-stats` 迁入，作为目标拓扑 `qstats` 真相源），从 `quant-swarm` 的 `core/stats/` 抽离而来（v2 §7 阶段 2「可独立发包」）。

提供：Deflated Sharpe Ratio、批次内 BH-FDR、PBO（CSCV）、Marchenko-Pastur 矩阵去噪、Newey-West HAC 检验、Sharpe→p 值。

## 独立性

- **零 `quant_swarm` 依赖**：本包只依赖 `numpy` + `scipy` + 标准库。
- 可脱离主项目单独安装、单独 import、单独测试：

```bash
pip install ./src/qstats
```

```python
from qstats import deflated_sharpe, compute_pbo, bh_fdr
```

## 与主项目的关系

`quant_swarm.core.stats.<mod>` 是转发到本包的薄 shim；旧顶层 `quant_stats` 也是转发到本包的兼容 shim（Q89 strangler），既有调用 `from quant_stats import X` 零改动。
独立不变量由 `quant_swarm/tests/core/test_quant_stats_independence.py` 断言防漂移：本包任一模块一旦反向 import `quant_swarm.*`，测试即失败。
