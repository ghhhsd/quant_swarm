"""兼容 shim：转发到目标包 qstats.newey_west（Q89 G1a；旧路径保留零行为变更）。"""
from qstats.newey_west import *  # noqa: F401,F403
