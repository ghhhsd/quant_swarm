"""研究模式派生（研究侧）：模式声明 → trial mode / 入口能力 / 模式事件。

模式声明的真相源在中立包 `quant_panel.ResearchMode`；本模块只做研究侧派生，
让调用方不必手写 trial mode 字符串——手写正是「拼错就静默不计入 N」的根源。

顶层运行身份（Q40）由 `quant_swarm.core.run_identity.RunIdentity` 承载：
一次顶层 run 一条 `RESEARCH_MODE_ENTERED`，同一 run_id 重复进入幂等。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from quant_panel import (
    Panel, ResearchMode, ResearchModeViolation, ResearchRun,
)

from quant_swarm.core.events import RESEARCH_MODE_ENTERED

if TYPE_CHECKING:
    from quant_swarm.core.run_identity import RunIdentity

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
                        entry: str, *,
                        identity: "RunIdentity | None" = None) -> None:
    """把顶层运行身份写成事件（含模式指纹与产物身份），可回放。

    identity 为顶层 run 身份（Q40）：
    - 同一 run_id 只写一条声明——kernel/shadow/ablation 重复进入幂等，
      解决一次 full run 写 3 条声明、下游无法定位本次运行的问题；
    - 声明含窗口/数据指纹/过滤口径，provenance 由 mode 派生（Q39）；
    - run_id 进 event scope（哈希链），可按 scope 查询本次运行全部事件。

    identity=None 保持旧行为：每次入口调用写一条、无 scope（向后兼容既有
    直接调 run_min_kernel 的调用方与测试）。
    """
    run = ResearchRun(mode=_require_enum(mode))
    if identity is None:
        event_log.append(RESEARCH_MODE_ENTERED, {
            **run.to_dict(),
            "entry": entry,
            "artifact_id": panel.artifact_id,
            "provenance": panel.provenance.value,
        })
        return

    if identity.mode is not mode:
        raise ResearchModeViolation(
            f"顶层运行身份的 mode={identity.mode.value} 与入口声明 "
            f"{mode.value} 不一致：禁止同一 run 混用两种统计身份"
        )
    scope = identity.scope()
    if event_log.query(RESEARCH_MODE_ENTERED, scope=scope):
        return  # 幂等：顶层 run 已有声明，kernel 重入不再写

    event_log.append(RESEARCH_MODE_ENTERED, {
        **run.to_dict(),
        **identity.to_dict(),
        "entry": entry,
        "artifact_id": panel.artifact_id,
    }, scope=scope)


__all__ = [
    "TRIAL_MODE_FORMAL", "TRIAL_MODE_EXPLORATORY",
    "trial_mode_for", "assert_formal", "enter_research_mode",
]
