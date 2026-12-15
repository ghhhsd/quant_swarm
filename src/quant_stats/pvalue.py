"""兼容 shim：转发到目标包 qstats.pvalue（Q89 G1a；旧路径保留零行为变更）。"""
from qstats.pvalue import *  # noqa: F401,F403
