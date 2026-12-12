"""
最小内核 + 组合层 PnL（研究侧入口）。

研究侧只接受 Panel：数据来源、口径、过滤、落盘路径全部由组合根在生产侧
决定并固化为产物；本入口对产物身份与探索态做门控，不做任何数据整形。
"""
from quant_panel import (
    Panel, ResearchMode, assert_mode_consistent, unwrap,
)

from quant_swarm.core.config import GLOBAL_KERNEL, GLOBAL_THRESHOLDS
from quant_swarm.core.backtest import ensure_tradable_mask
from quant_swarm.core.portfolio import PortfolioConfig, PortfolioBuilder
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.research_mode import enter_research_mode
from quant_swarm.core.run_identity import RunIdentity
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.main_tier.l5_vag import VaGGate


def _assert_panel_has_returns(panel: Panel) -> None:
    """三态覆盖度守卫（v2 §2.5）：关键字段 returns 缺失/空壳即显式拒绝。

    静默失效链是「空结果或 NaN 被当作合法返回值继续参与计算」——returns 全空壳
    时组合收益会算出 0 Sharpe 假结论。三态把「字段缺失」与「全空壳」显式化，
    研究入口在计算前拒收，而非让空结果继续参与计算。
    """
    unwrap(panel.get_tri("returns"))  # Missing/Unavailable → TriStateError 上抛


def run_min_kernel(panel: Panel, verbose: bool = True, *,
                   mode: ResearchMode, event_log: SqliteEventLog,
                   identity: RunIdentity | None = None) -> dict:
    """
    最小内核 + 组合层 PnL。

    mode：研究运行模式（必填，keyword-only，无默认）——
      - FORMAL：只吃已发布产物，结果计入 N；
      - EXPLORATORY：放行探索态产物，但结果不计入 N / 不进基线 / 不晋升。
    panel 必须由 `PanelReader.open(name, version)` 钉版本打开：
    无产物身份的面板在任何模式下都被拒（边界不可绕过）。
    可交易性掩码是研究侧的撮合假设，由本入口按需推导，产物不固化。
    identity：顶层 run 身份（可选）。传入时与顶层声明共用同一 run_id，
    重复进入写事件幂等；不传保持旧行为（每次入口一条声明）。
    """
    assert_mode_consistent(mode, panel)
    enter_research_mode(mode, panel, event_log, "run_min_kernel",
                        identity=identity)
    # v6.25 续·任务 4：三态覆盖度守卫——returns 缺失/空壳即显式拒绝，
    # 空结果不得静默参与组合计算（v2 §2.5 静默失效链）。
    _assert_panel_has_returns(panel)
    panel = ensure_tradable_mask(panel)

    # L0
    gov = GovernanceLayer(GLOBAL_KERNEL, GLOBAL_THRESHOLDS, event_log=event_log,
                          research_mode=mode)
    gov.start_round(budget_n=20, triggered_by="run_min_kernel")

    # 门控
    def portfolio_sharpe_fn(codes):
        if not codes:
            return 0.0
        config = PortfolioConfig(weighting="equal", cost_scenario="base")
        builder = PortfolioBuilder(panel, config)
        return builder.build(codes).net_sharpe

    gate = VaGGate(gov, portfolio_sharpe_fn, event_log=event_log)

    # 最小内核
    from quant_swarm.ablation.minimal_kernel import MinimalKernel
    kernel = MinimalKernel(panel, GLOBAL_KERNEL, event_log=event_log)
    kernel.attach_gate(gate)
    result = kernel.run(round_idx=1)

    if verbose:
        print(f"=== 最小内核 ===")
        print(f"测试: {result.n_tested}, 准入: {result.n_admitted}")
        print(f"组合 Sharpe: {result.portfolio.net_sharpe:.3f}")
        print(f"最大回撤: {result.portfolio.max_drawdown:.3f}")
        print(f"总收益: {result.portfolio.total_return:.3f}")
        for k, v in result.portfolio_stress.items():
            print(f"  [{k}] Sharpe: {v.net_sharpe:.3f}")

    return {
        "kernel_result": result,
        "panel": panel,
        "gov": gov,
        "gate": gate,
        "artifact_id": panel.artifact_id,
        # 把最小内核产出的候选因子向上游传递，
        # 让 shadow/ablation 消费真实候选而非硬编码占位。
        "candidates": list(getattr(result, "candidates", [])),
    }
