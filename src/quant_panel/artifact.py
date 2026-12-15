"""兼容 shim：转发到目标包 qpanel.artifact（Q89 G1b；旧路径保留零行为变更）。"""
from qpanel.artifact import *  # noqa: F401,F403
