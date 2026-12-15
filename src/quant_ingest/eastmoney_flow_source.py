"""兼容 shim：转发到目标包 qdata.eastmoney_flow_source（Q89 G1c；旧路径保留零行为变更）。

用模块级 __getattr__ 动态转发，兼顾下划线私有符号（测试直接 import 的
_safe_float / _to_bs_code / _to_asset 等），保证对象同一而非副本。"""
import sys as _qdata_shim_sys
from qdata import eastmoney_flow_source as _qdata_shim_src
_RESERVED = {"__getattr__", "_qdata_shim_sys", "_qdata_shim_src", "_RESERVED"}

def __getattr__(name):
    return getattr(_qdata_shim_src, name)

# 镜像真相源符号到本模块字典，使 `from ... import *` 与静态导入器可见；
# 排除 shim 自身保留键，避免覆盖转发目标引用。
_qdata_shim_sys.modules[__name__].__dict__.update(
    {k: v for k, v in vars(_qdata_shim_src).items()
      if not k.startswith("__") and k not in _RESERVED})
