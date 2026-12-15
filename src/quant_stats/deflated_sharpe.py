"""兼容 shim：转发到目标包 qstats.deflated_sharpe（Q89 G1a；旧路径保留零行为变更）。"""
from qstats.deflated_sharpe import *  # noqa: F401,F403
