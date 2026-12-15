"""兼容 shim：转发到目标包 qstats.bh_fdr（Q89 G1a；旧路径保留零行为变更）。"""
from qstats.bh_fdr import *  # noqa: F401,F403
