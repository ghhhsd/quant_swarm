"""L7 进化闭环真实后端冒烟（v6.19）。

验证"真实 LLM 供应商下 L7 进化闭环"——此前 QuarterlyReflector.reflect()
的第 7 步（LLM 提案）只用 StubLLM 覆盖，从未在真实后端跑通。本脚本：

1. 用真实 EventLog + SkillRegistry + SkillStateTracker 构造反射器；
2. 用 NightlyGrader 塞 90 条 skill_graded 事件（满足 reflect 的样本门槛）；
3. QuarterlyReflector.reflect() 走真实 AuditedLLMClient（非 stub）完成第 7 步；
4. 验证：真实 LLM 产出的提案通过 REFLECTION_SCHEMA + evolvable 白名单 +
   作用域（scope）校验，且每个 justification 里的数字都能在 referenced_facts
   里找到出处（防 LLM 编造数字）。

用法：
  cd src/quant_swarm && PYTHONPATH=. ../../.venv/Scripts/python.exe ../../scripts/smoke_l7_real_llm.py
"""
from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))


def _load_env(path: str) -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


def main() -> int:
    _load_env(os.path.join(_ROOT, ".env"))

    from quant_swarm.core.event_log import SqliteEventLog
    from quant_swarm.core.llm import create_llm_client
    from quant_swarm.core.skill.registry import SkillRegistry
    from quant_swarm.core.skill.schema import Skill, SkillMetadata
    from quant_swarm.core.research.research_policy import ResearchPolicy
    from quant_swarm.main_tier.l7_agent_evolution.nightly_grader import NightlyGrader
    from quant_swarm.main_tier.l7_agent_evolution.quarterly_reflector import (
        QuarterlyReflector, EVOLVABLE_SKILLS,
    )
    from quant_swarm.main_tier.l7_agent_evolution.skill_state_tracker import SkillStateTracker

    # 1. 真实组件装配
    log = SqliteEventLog(":memory:")
    registry = SkillRegistry(event_log=log)
    for name in EVOLVABLE_SKILLS:
        registry.register(Skill(
            metadata=SkillMetadata(
                name=name, description=f"{name} skill",
                metadata={"layer": "evolvable", "version": "1.0"},
            ),
            body="base body",
        ))
    tracker = SkillStateTracker(log, registry)
    llm = create_llm_client(event_log=log)  # 真实后端（读 .env）；event_log 为工厂必填审计出口
    reflector = QuarterlyReflector(log, tracker, llm)

    # 2. 塞 90 条 skill_graded（覆盖多个 evolvable skill + 不同 regime/root_cause）
    grader = NightlyGrader(log, ResearchPolicy())
    targets = list(EVOLVABLE_SKILLS)
    for i in range(90):
        skill = targets[i % len(targets)]
        sharpe = -0.05 + (i % 5) * 0.04  # 混入负值触发损失尸检
        grader.grade(
            date=f"2026-11-{i % 28 + 1:02d}",
            fid=f"f{i:04d}",
            target_skill=skill,
            debate_divergence=0.10 + (i % 4) * 0.10,
            codegen_admitted=(i % 3 == 0),
            realized_sharpe_raw=sharpe,
            regime="calm" if i % 2 == 0 else "volatile",
            root_cause=("factor_decay" if sharpe < 0 else "regime_shift"),
        )

    # 3. 真实 LLM 驱动的季度反思
    print("[1] 已注入 90 条 skill_graded 事件，触发真实 LLM 反思...")
    result = reflector.reflect(round_idx=90)

    # 4. 验收：提案合法 + 数字有出处（防编造）
    print(f"[2] 反思完成：proposals={len(result.proposals)} "
          f"reasoning_len={len(result.reasoning)}")
    if not result.proposals:
        print("    ⚠ 真实 LLM 未产出任何合法提案（可能 schema 解析失败或全部被白名单/作用域过滤）")
        print("    reasoning 摘要:", result.reasoning[:200])
        return 1

    for p in result.proposals:
        assert p.target_skill in EVOLVABLE_SKILLS, f"白名单外 skill: {p.target_skill}"
        assert 20 <= len(p.content) <= 300, f"content 长度越界: {len(p.content)}"
        assert len(p.justification) >= 40, f"justification 过短: {len(p.justification)}"
        assert p.scope in ("skill_global", "family_scoped", "regime_scoped")
        if p.scope != "skill_global":
            assert p.scope_value, "非 skill_global 缺 scope_value"
        # 数字出处校验：justification 中的每个数字都能在 referenced_facts 找到
        import re
        fact_values = []
        for k, v in p.referenced_facts.items():
            fact_values.append((k, v))
            if isinstance(v, (dict, list)):
                fact_values.extend((f"{k}.{kk}", vv)
                                   for kk, vv in (v.items() if isinstance(v, dict)
                                                  else enumerate(v)))
        for num in re.findall(r"\d+\.?\d*", p.justification):
            matched = any(
                isinstance(v, (int, float)) and abs(float(v) - float(num)) < 1e-6
                for _, v in fact_values
            )
            matched = matched or any(num in str(v) for _, v in fact_values)
            if not matched:
                print(f"    ⚠ 数字 {num} 无出处；referenced_facts={p.referenced_facts}")
                print(f"      justification 全文: {p.justification}")
            assert matched, (
                f"justification 中的数字 {num} 无 referenced_facts 出处（疑似编造）"
            )
        print(f"    ✓ {p.proposal_id}")
        print(f"      target={p.target_skill} scope={p.scope}"
              + (f":{p.scope_value}" if p.scope_value else "")
              + f" confidence={p.confidence}")
        print(f"      content={p.content[:60]}...")
        print(f"      justification={p.justification[:60]}...")
        print(f"      referenced_facts={p.referenced_facts}")

    print("\n=== 结果：✅ L7 进化闭环真实后端跑通 ===")
    print(f"    合法提案 {len(result.proposals)} 条，全部通过 schema+白名单+作用域+数字出处校验")
    return 0


if __name__ == "__main__":
    sys.exit(main())
