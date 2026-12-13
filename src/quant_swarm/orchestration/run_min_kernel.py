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


def _kernel_summary(result) -> dict:
    """把 KernelResult 压成 JSON 可序列化的 effect 摘要。

    journal 只存摘要，不存 numpy 数组；摘要里的字段足以让只读重建展示
    决策链与结果（Q58/Q61 定义），也足以让读回路径重建下游接口。
    """
    d = result.to_dict()
    return {
        **d,
        "candidates": list(getattr(result, "candidates", [])),
    }


class _ReplayedPortfolio:
    """读回摘要重建的组合接口（只含下游需要的标量）。"""
    def __init__(self, sharpe, mdd, total):
        self.net_sharpe = sharpe
        self.max_drawdown = mdd
        self.total_return = total


class _ReplayedKernelResult:
    """从摘要重建的最小内核结果，接口对齐 KernelResult 的下游消费点。"""
    def __init__(self, summary: dict):
        self.round_idx = summary.get("round_idx", 0)
        self.n_tested = summary.get("n_tested", 0)
        self.n_admitted = summary.get("n_admitted", 0)
        self.candidates = list(summary.get("candidates", []))
        self.admitted_codes = list(summary.get("admitted_codes", []))
        self.portfolio = _ReplayedPortfolio(
            summary.get("portfolio_sharpe", 0.0),
            summary.get("portfolio_mdd", 0.0),
            summary.get("portfolio_total", 0.0),
        )
        self.portfolio_stress = {
            k: _ReplayedPortfolio(v, 0.0, 0.0)
            for k, v in (summary.get("stress") or {}).items()
        }
        self._summary = dict(summary)

    def to_dict(self):
        return dict(self._summary)


def _run_kernel_fresh(panel, mode, event_log, verbose=True) -> tuple:
    """真实跑一遍内核，返回 (KernelResult, 可序列化摘要, gov, gate)。"""
    _assert_panel_has_returns(panel)
    panel_masked = ensure_tradable_mask(panel)

    gov = GovernanceLayer(GLOBAL_KERNEL, GLOBAL_THRESHOLDS,
                          event_log=event_log, research_mode=mode)
    gov.start_round(budget_n=20, triggered_by="run_min_kernel")

    def portfolio_sharpe_fn(codes):
        if not codes:
            return 0.0
        config = PortfolioConfig(weighting="equal", cost_scenario="base")
        builder = PortfolioBuilder(panel_masked, config)
        return builder.build(codes).net_sharpe

    gate = VaGGate(gov, portfolio_sharpe_fn, event_log=event_log)

    from quant_swarm.ablation.minimal_kernel import MinimalKernel
    kernel = MinimalKernel(panel_masked, GLOBAL_KERNEL, event_log=event_log)
    kernel.attach_gate(gate)
    result = kernel.run(round_idx=1)

    if verbose:
        print("=== 最小内核 ===")
        print(f"测试: {result.n_tested}, 准入: {result.n_admitted}")
        print(f"组合 Sharpe: {result.portfolio.net_sharpe:.3f}")
        print(f"最大回撤: {result.portfolio.max_drawdown:.3f}")
        print(f"总收益: {result.portfolio.total_return:.3f}")
        for k, v in result.portfolio_stress.items():
            print(f"  [{k}] Sharpe: {v.net_sharpe:.3f}")

    return result, _kernel_summary(result), gov, gate


def run_min_kernel(panel: Panel, verbose: bool = True, *,
                   mode: ResearchMode, event_log: SqliteEventLog,
                   identity: RunIdentity | None = None,
                   journal=None) -> dict:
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
    journal：effect 级执行日志（可选，v6.26/Q61）。传入时内核运行段经
    journal.call 走幂等协议——命中快照读回摘要、不重跑内核；不传保持旧行为。
    """
    assert_mode_consistent(mode, panel)
    enter_research_mode(mode, panel, event_log, "run_min_kernel",
                        identity=identity)

    # v6.26/Q61 effect 级续跑：命中快照时读回摘要，不重跑内核。
    # step_key 内容寻址——入口+数据身份+mode+规模，数据/口径变了键就变。
    if journal is not None:
        inputs = {
            "artifact_id": panel.artifact_id,
            "mode": mode.value if hasattr(mode, "value") else str(mode),
        }
        holder: dict = {}

        def action():
            result, summary, gov, gate = _run_kernel_fresh(
                panel, mode, event_log, verbose=verbose)
            holder["result"] = result
            holder["gov"] = gov
            holder["gate"] = gate
            return summary

        summary, replayed = journal.call(
            "run_min_kernel", "kernel_run", inputs, action)
        if replayed:
            # 读回是审计视图：不重跑 governance，故 gov/gate 不可用（显式 None）。
            result = _ReplayedKernelResult(summary)
            gov = gate = None
        else:
            result = holder["result"]
            gov, gate = holder["gov"], holder["gate"]
        return {
            "kernel_result": result,
            "panel": panel,
            "gov": gov,
            "gate": gate,
            "artifact_id": panel.artifact_id,
            "candidates": list(getattr(result, "candidates", [])),
            "replayed": replayed,
        }

    # 旧路径（不传 journal）：完全保持原有行为（含真实 gov/gate）。
    result, _, gov, gate = _run_kernel_fresh(panel, mode, event_log,
                                             verbose=verbose)
    return {
        "kernel_result": result,
        "panel": panel,
        "gov": gov,
        "gate": gate,
        "artifact_id": panel.artifact_id,
        "candidates": list(getattr(result, "candidates", [])),
    }
