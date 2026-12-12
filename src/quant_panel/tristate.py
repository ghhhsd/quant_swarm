"""
三态语义类型（白纸设计 v2 §2.5）——中立包版本（v6.25 续·任务 4 下沉）。

本模块是 `quant_panel` 中立包内自洽的三态值语义，零 `quant_swarm` 依赖
（只依赖 dataclass + typing）。主项目 `quant_swarm.core.tristate` 是它的
薄 shim 转发（向后兼容既有 `from quant_swarm.core.tristate import ...`）。
下沉动机：三态是「数据/值」的通用语义，数据面（Panel 列读取）与评测路径
都要用，放中立包才能被生产侧 `quant_ingest` 与研究侧共同依赖。

把「静默失效」从「事后断言一个个补」变成「类型层不可错误表达」。项目数据面
是 polars / numpy，缺失是 null / NaN；真正的失效链是「空结果或 NaN 被当作合法
返回值继续参与计算，且没有覆盖度断言」。共同点是返回值类型里没有「缺失 /
不可用」这一态，调用方无从区分「合法零」与「没取到」。

三态（§2.5 表）：

| 态       | 类型表达                 | 语义                                   |
|----------|--------------------------|----------------------------------------|
| 值       | `Some(T)`                | 有值                                   |
| 缺失+原因 | `Missing(reason)`        | 为什么缺（数据源没字段 vs 源返回空壳） |
| 不可用   | `Unavailable(reason)`    | 降级 / 未接入 / 桩而非真机              |

配套纪律（§2.5）：「降级 ≠ 成功」——降级必须是显式类型，而非「返回空结果但
状态码 OK」。因此本模块不提供任何「把三态悄悄压成 T 并吞掉原因」的隐式路径：
取值的唯一入口 `unwrap` / `value_or` 都必须显式处理缺失/不可用态。

四个铁证（来自既有代码坑，见 v2 §2.5 引用）：
- `is_st` 用今日快照 → 全历史恒 False；
- FTShare valuation 静默返回空壳；
- `volume/100×均价` 错误近似；
- DockerExecutor 丢结果只打印 EXEC_OK。

实现约束：项目未引入 pydantic，用 `dataclass` + `typing` 实现，零额外依赖。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, Optional, TypeVar, Union

T = TypeVar("T")


@dataclass(frozen=True)
class Some(Generic[T]):
    """有值态。"""
    value: T

    def __bool__(self) -> bool:
        return True


@dataclass(frozen=True)
class Missing:
    """缺失态：为什么缺（数据源没字段 vs 源返回空壳，是两种缺失）。"""
    reason: str

    def __bool__(self) -> bool:
        return False


@dataclass(frozen=True)
class Unavailable:
    """不可用态：降级 / 未接入 / 桩而非真机。"""
    reason: str

    def __bool__(self) -> bool:
        return False


# 三态联合：Some(T) | Missing | Unavailable
TriState = Union[Some[T], Missing, Unavailable]


def some(value: T) -> Some[T]:
    """构造有值态。"""
    return Some(value)


def missing(reason: str) -> Missing:
    """构造缺失态（必须带原因，缺失不说明原因 = 又回到静默失效）。"""
    if not reason:
        raise ValueError("Missing 必须携带原因，否则重新引入静默失效")
    return Missing(reason)


def unavailable(reason: str) -> Unavailable:
    """构造不可用态（必须带原因，降级必须显式）。"""
    if not reason:
        raise ValueError("Unavailable 必须携带原因，降级必须显式")
    return Unavailable(reason)


def is_some(x: TriState) -> bool:
    return isinstance(x, Some)


def is_missing(x: TriState) -> bool:
    return isinstance(x, Missing)


def is_unavailable(x: TriState) -> bool:
    return isinstance(x, Unavailable)


class TriStateError(RuntimeError):
    """在缺失 / 不可用态上强行取值时抛出。"""
    def __init__(self, state: Union[Missing, Unavailable]):
        kind = "Missing" if isinstance(state, Missing) else "Unavailable"
        super().__init__(f"{kind}: {state.reason}")
        self.state = state


def unwrap(x: TriState[T]) -> T:
    """取值：Some → value；Missing/Unavailable → 抛 TriStateError。

    这是「不可错误表达」的核心：调用方若不显式处理缺失/不可用态，就会得到
    一个带原因的异常，而不是悄悄拿到 None/0/NaN 继续算。
    """
    if isinstance(x, Some):
        return x.value
    if isinstance(x, (Missing, Unavailable)):
        raise TriStateError(x)
    raise TypeError(f"期望 TriState，得到 {type(x)}")


def value_or(x: TriState[T], default: T) -> T:
    """取值，缺失/不可用态回退到显式 default（调用方显式决定的降级）。"""
    if isinstance(x, Some):
        return x.value
    return default


def map_value(x: TriState[T], fn) -> TriState:
    """对 Some 内的值应用 fn；Missing/Unavailable 原样透传（不吞原因）。"""
    if isinstance(x, Some):
        return Some(fn(x.value))
    return x
