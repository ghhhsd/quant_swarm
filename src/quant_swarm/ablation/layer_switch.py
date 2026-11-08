"""
开/关定义（显式化层开关语义）。
"""
from dataclasses import dataclass
from enum import Enum
from typing import Callable, List, Any


class SwitchState(str, Enum):
    ON = "on"
    OFF = "off"


@dataclass
class LayerSwitch:
    """层开关定义。"""
    layer_name: str
    on_filter: Callable[[List[Any]], List[Any]]
    off_filter: Callable[[List[Any]], List[Any]]

    def apply(self, candidates: List[Any],
              state: SwitchState) -> List[Any]:
        if state == SwitchState.ON:
            return self.on_filter(candidates)
        else:
            return self.off_filter(candidates)


def identity_filter(candidates: List[Any]) -> List[Any]:
    """恒等筛选（所有候选通过）。"""
    return list(candidates)