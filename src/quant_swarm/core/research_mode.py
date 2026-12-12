"""研究模式派生（研究侧）：模式声明 → trial mode / 入口能力 / 模式事件。

模式声明的真相源在中立包 `quant_panel.ResearchMode`；本模块只做研究侧派生，
让调用方不必手写 trial mode 字符串——手写正是「拼错就静默不计入 N」的根源。
"""
from quant_panel import (
    Panel, ResearchMode, ResearchModeViolation, ResearchRun,
)

from quant_swarm.core.events import RESEARCH_MODE_ENTERED

TRIAL_MODE_FORMAL = "production"
TRIAL_MODE_EXPLORATORY = "exploratory"


def _require_enum(mode: ResearchMode) -> ResearchMode:
    if not isinstance(mode, ResearchMode):
        raise ResearchModeViolation(
            f"mode 必须是 ResearchMode 枚举，实际 {type(mode).__name__}；"
            "禁止用裸字符串隐式切换模式"
        )
    return mode


def trial_mode_for(mode: ResearchMode) -> str:
    """研究模式 → trial_counter 的 mode 值（由模式派生，调用方不手写）。"""
    return (TRIAL_MODE_FORMAL if _require_enum(mode) is ResearchMode.FORMAL
            else TRIAL_MODE_EXPLORATORY)


def assert_formal(mode: ResearchMode, what: str) -> None:
    """只允许正式态的入口硬拒探索态（消融 / 完整流程）。"""
    if _require_enum(mode) is not ResearchMode.FORMAL:
        raise ResearchModeViolation(
            f"{what}不得在探索态运行：其产出是可证伪基线与晋升决策，"
            "探索态结果不得进入基线 / 晋升"
        )


def enter_research_mode(mode: ResearchMode, panel: Panel, event_log,
                        entry: str) -> None:
    """把模式进入写成事件（含模式指纹与产物身份），任何一次运行可回放。"""
    run = ResearchRun(mode=_require_enum(mode))
    event_log.append(RESEARCH_MODE_ENTERED, {
        **run.to_dict(),
        "entry": entry,
        "artifact_id": panel.artifact_id,
        "provenance": panel.provenance.value,
    })


__all__ = [
    "TRIAL_MODE_FORMAL", "TRIAL_MODE_EXPLORATORY",
    "trial_mode_for", "assert_formal", "enter_research_mode",
]
