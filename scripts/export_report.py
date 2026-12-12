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

    from quant_swarm.core.event_log import EventLog, SqliteEventLog
    # 生产默认只读 SQLite 事实源；.jsonl 分支仅用于读取历史备份，不是 DI 回退。
    log = SqliteEventLog(str(path)) if path.suffix == ".db" else EventLog(str(path))

    # 查找最新的 cross_cutting_report
    reports = log.query("cross_cutting_report")
    if not reports:
        print("[ERROR] 事件流中没有 cross_cutting_report")
        return 1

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