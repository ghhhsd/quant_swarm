"""兼容 shim：转发到目标包 qpanel.guard（Q89 G1b；旧路径保留零行为变更）。"""
from qpanel.guard import *  # noqa: F401,F403
