#!/usr/bin/env python3
"""
导出消融报告。

用法：
    python scripts/export_report.py --output report.md

从事件流读取消融结果，输出 Markdown 报告。
"""
import argparse
import json
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if _SRC.exists() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


def _format_baseline(baseline: dict) -> str:
    lines = ["## 可证伪基准", ""]
    lines.append(f"- 轮数: {baseline['n_rounds']}")
    lines.append(f"- 整体 Sharpe: {baseline['overall_sharpe_mean']:.3f} "
                 f"± {baseline['overall_sharpe_std']:.3f}")
    lines.append("")
    lines.append("### 分市场状态")
    lines.append("")
    lines.append("| Regime | Sharpe 均值 | Sharpe 标准差 | 样本数 |")
    lines.append("|---|---|---|---|")
    for regime, rb in baseline.get("by_regime", {}).items():
        lines.append(
            f"| {regime} | {rb['sharpe_mean']:.3f} | "
            f"{rb['sharpe_std']:.3f} | {rb['n_samples']} |"
        )
    return "\n".join(lines)


def _format_layer_reports(layer_reports: list) -> str:
    lines = ["## 层消融结果", ""]
    if not layer_reports:
        lines.append("（无层消融结果）")
        return "\n".join(lines)

    lines.append("| 层 | 证据强度 | 效应量 | 决策 | 理由 |")
    lines.append("|---|---|---|---|---|")
    for r in layer_reports:
        ablation = r["ablation"]
        promotion = r["promotion"]
        lines.append(
            f"| {r['layer']} | {ablation['evidence_strength']} | "
            f"{ablation['overall_power']['observed_effect']:.3f} | "
            f"{promotion['action']} | {promotion['reason']} |"
        )
    return "\n".join(lines)


def _format_final_states(final_states: dict) -> str:
    lines = ["## 最终状态", ""]
    lines.append("| 层 | 状态 |")
    lines.append("|---|---|")
    for layer, state in final_states.items():
        lines.append(f"| {layer} | {state} |")
    return "\n".join(lines)


def _md(value) -> str:
    """把事件 payload 值安全放进 Markdown 表格单元格。"""
    if value is None:
        return "-"
    text = str(value).replace("|", "\\|").replace("\n", "<br>")
    return text


def _num(value, digits: int = 6) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{float(value):.{digits}f}"
    return "-"


def _fallback_lines(log) -> list:
    """事件流中没有 cross_cutting_report 时，按真实事件 payload 降级出报告。

    主链只写 ablation_done 摘要（summary_only），不跑消融编排器，因此不会
    产出 cross_cutting_report。此处不伪造缺失事件，只把已有事实按表列出；
    完全没有可报告事件时返回 None，由调用方显式报错。
    """
    ablation = log.query("ablation_done")
    gates = log.query("gate_decision")
    backs = log.query("backtested")
    grades = log.query("skill_graded")
    trials = log.query("trial_recorded")
    if not any((ablation, gates, backs, grades, trials)):
        return None

    lines = [
        "# 消融报告（事件流降级）",
        "",
        "> 事件流中无 cross_cutting_report；以下数字全部取自真实事件 payload，"
        "未推断补全。",
        "",
        "## 消融摘要",
        "",
        f"- 消融事件数: {len(ablation)}",
    ]
    if ablation:
        last = dict(ablation[-1].payload)
        lines.append(
            f"- 最近一次: n_evaluated={_md(last.get('n_evaluated'))}, "
            f"n_admitted={_md(last.get('n_admitted'))}, "
            f"skipped={_md(last.get('skipped'))}, "
            f"summary_only={_md(last.get('summary_only'))}"
        )

    lines += ["", "## 门控裁决", "", "| 因子 | 准入 | 失败阶段 | 理由 |",
              "|---|---|---|---|"]
    if gates:
        for e in gates:
            p = dict(e.payload)
            lines.append(
                f"| {_md(p.get('fid'))} | {_md(p.get('admitted'))} | "
                f"{_md(p.get('failure_stage'))} | {_md(p.get('reasons'))} |"
            )
    else:
        lines.append("| （无） | - | - | - |")

    lines += ["", "## 因子求值", "",
              "| 因子 | 表达式 | IC | Sharpe |", "|---|---|---|---|"]
    if backs:
        for e in backs:
            p = dict(e.payload)
            lines.append(
                f"| {_md(p.get('hid'))} | {_md(p.get('expression'))} | "
                f"{_num(p.get('ic'))} | {_num(p.get('sharpe'))} |"
            )
    else:
        lines.append("| （无） | - | - | - |")

    lines += ["", "## 评分与计数", "",
              "| 因子 | 技能 | skill_score | 已实现 Sharpe |", "|---|---|---|---|"]
    if grades:
        for e in grades:
            p = dict(e.payload)
            lines.append(
                f"| {_md(p.get('fid'))} | {_md(p.get('target_skill'))} | "
                f"{_num(p.get('skill_score'))} | "
                f"{_num(p.get('realized_sharpe_raw'))} |"
            )
    else:
        lines.append("| （无） | - | - | - |")

    counted = sum(
        1 for e in trials
        if dict(e.payload).get("counted_in_n") is True
    )
    modes = {}
    for e in trials:
        mode = str(dict(e.payload).get("mode", "unknown"))
        modes[mode] = modes.get(mode, 0) + 1
    lines += ["", f"- trial 记录数: {len(trials)}；计入 N: {counted}",
              f"- trial 模式分布: {_md(modes)}", ""]
    return lines


def main():
    parser = argparse.ArgumentParser(description="导出消融报告")
    parser.add_argument("--path", default="events.db",
                        help="SQLite 事实源路径（旧 .jsonl 仅作兼容读取）")
    parser.add_argument("--output", default="report.md",
                        help="输出 Markdown 文件路径")
    args = parser.parse_args()

    path = Path(args.path)
    if not path.exists():
        print(f"[ERROR] 事件流文件不存在: {path}")
        return 1

    from qledger.event_log import EventLog, SqliteEventLog
    # 生产默认只读 SQLite 事实源；.jsonl 分支仅用于读取历史备份，不是 DI 回退。
    log = SqliteEventLog(str(path)) if path.suffix == ".db" else EventLog(str(path))

    # 查找最新的 cross_cutting_report；主链不跑消融编排器，故允许按真实事件降级。
    reports = log.query("cross_cutting_report")
    if not reports:
        lines = _fallback_lines(log)
        if lines is None:
            print("[ERROR] 事件流中既无 cross_cutting_report，也无可用事实事件")
            return 1
        output = Path(args.output)
        output.write_text("\n".join(lines), encoding="utf-8")
        print(f"[OK] 报告已导出（事件流降级）: {output}")
        return 0

    report = reports[-1].payload

    lines = [
        "# 消融报告",
        "",
        f"- 生成时间: {reports[-1].timestamp}",
        f"- 事件哈希: {reports[-1].content_hash[:16]}",
        "",
        _format_baseline(report.get("baseline", {})),
        "",
        _format_layer_reports(report.get("layer_reports", [])),
        "",
        _format_final_states(report.get("final_states", {})),
        "",
    ]

    output = Path(args.output)
    output.write_text("\n".join(lines), encoding="utf-8")
    print(f"[OK] 报告已导出: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())