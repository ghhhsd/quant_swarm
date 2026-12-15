"""兼容 shim：转发到目标包 qpanel.errors（Q89 G1b；旧路径保留零行为变更）。"""
from qpanel.errors import *  # noqa: F401,F403
