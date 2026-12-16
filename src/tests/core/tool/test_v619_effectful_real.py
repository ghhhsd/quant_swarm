"""effectful 工具真实外部源端到端（v6.19）。

背景：v6.1 的 effectful 工具框架（purity 二分 + 三选一重放语义 + 事件化 +
PIT + 系统派生 N）已就绪，但 test_v61_tool_lineage.py 的 handler 全是
内存桩（lambda），"真实写 Parquet / 外部文件副作用"的幂等键与隐状态从未
端到端验证。本测试注册真实写磁盘的 effectful 工具，验证：

1. IDEMPOTENT_KEY：真实文件副作用下，重放重复执行但幂等键保证外部安全
   （同 key 覆盖写，不产生重复记录）；
2. EXECUTED_RECORD：重放读回事件流固化的结果，handler 不再次执行——
   真实副作用（磁盘写次数）只发生一次；
3. UNREPLAYABLE：真实副作用工具在重放路径被拒绝，不重复写盘；
4. 负向对照：effectful 工具写盘失败（磁盘异常）走 TOOL_INFRA，不计 N、
   不污染固化结果。

用 tmp_path 作为真实磁盘，handler 真的写文件（polys 无关，纯文件 IO）。
"""
import json
from pathlib import Path

import pytest

from qledger.event_log import SqliteEventLog
from qledger.trial_counter import SearchBatchCounter
from qagents.tool.contract import ToolContract, ToolPermission, ToolPurity, ToolReplayPolicy
from qagents.tool.executor import ToolExecutor
from qagents.tool.registry import ToolRegistry
from qagents.l1_favor.failure import FailureType


def _setup(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    return log, ToolRegistry(log), SearchBatchCounter(log)


def _write_parquet_tool(tmp_path, side_effect_log):
    """构造一个真实写 Parquet 的 effectful 工具。

    handler 把 args 序列化成 parquet 文件（这里用 JSON 落盘模拟 parquet
    的"真实磁盘副作用"，避免引入 pyarrow 运行时依赖）。side_effect_log
    记录 handler 实际执行次数，用于断言副作用只发生一次/多次。
    """
    out_dir = tmp_path / "parquet"

    def handler(**args):
        out_dir.mkdir(parents=True, exist_ok=True)
        key = args.get("idempotency_key", "default")
        payload = {"asset": args.get("asset"), "close": args.get("close")}
        # 幂等键决定文件路径：同 key 覆盖写，不同 key 不同文件
        fpath = out_dir / f"{key}.json"
        fpath.write_text(json.dumps(payload), encoding="utf-8")
        side_effect_log.append(fpath.name)
        return {"wrote": fpath.name, "rows": 1}

    return handler, out_dir


# ----------------------------------------------------------------------
# 正向：真实副作用下的三种重放语义
# ----------------------------------------------------------------------
def test_idempotent_key_real_write_safe_on_replay(tmp_path):
    log, registry, counter = _setup(tmp_path)
    side_effect = []
    handler, out_dir = _write_parquet_tool(tmp_path, side_effect)

    registry.register(ToolContract(
        name="write_parquet", description="写 Parquet 分区",
        input_schema={"required": ["idempotency_key", "asset"]},
        output_schema={"type": "object"},
        permission=ToolPermission.WRITE,
        handler=handler,
        purity=ToolPurity.EFFECTFUL,
        replay_policy=ToolReplayPolicy.IDEMPOTENT_KEY,
    ))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)

    args = {"idempotency_key": "date=2026-12-03", "asset": "600519"}
    first = ex.execute("write_parquet", args, trace_id="a")
    replayed = ex.execute("write_parquet", args, trace_id="b", replay=True)

    assert first.ok and replayed.ok
    # 幂等键：重放重复执行，但同 key 覆盖写 → 磁盘上只有 1 个文件
    files = list(out_dir.glob("*.json"))
    assert len(files) == 1, f"幂等键应保证同 key 只落 1 个文件，实际 {files}"
    assert len(side_effect) == 2, "幂等键语义下重放应再次执行（仍写完整审计）"
    # 内容一致（覆盖写无重复）
    data = json.loads(files[0].read_text())
    assert data["asset"] == "600519"


def test_executed_record_real_write_only_once(tmp_path):
    log, registry, counter = _setup(tmp_path)
    side_effect = []
    handler, out_dir = _write_parquet_tool(tmp_path, side_effect)

    registry.register(ToolContract(
        name="write_parquet", description="写 Parquet 分区",
        input_schema={"required": ["idempotency_key", "asset"]},
        output_schema={"type": "object"},
        permission=ToolPermission.WRITE,
        handler=handler,
        purity=ToolPurity.EFFECTFUL,
        replay_policy=ToolReplayPolicy.EXECUTED_RECORD,
    ))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)

    args = {"idempotency_key": "date=2026-12-03", "asset": "000001"}
    first = ex.execute("write_parquet", args, trace_id="a")
    replayed = ex.execute("write_parquet", args, trace_id="b", replay=True)

    assert first.ok and replayed.ok
    assert replayed.output == first.output, "应读回事件流固化的结果"
    assert len(side_effect) == 1, (
        "EXECUTED_RECORD 重放不得再次执行真实写盘副作用")
    assert len(list(out_dir.glob("*.json"))) == 1


def test_unreplayable_real_write_rejected(tmp_path):
    log, registry, counter = _setup(tmp_path)
    side_effect = []
    handler, out_dir = _write_parquet_tool(tmp_path, side_effect)

    registry.register(ToolContract(
        name="write_parquet", description="写 Parquet 分区",
        input_schema={"required": ["idempotency_key", "asset"]},
        output_schema={"type": "object"},
        permission=ToolPermission.WRITE,
        handler=handler,
        purity=ToolPurity.EFFECTFUL,
        replay_policy=ToolReplayPolicy.UNREPLAYABLE,
    ))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)

    args = {"idempotency_key": "date=2026-12-03", "asset": "000002"}
    first = ex.execute("write_parquet", args, trace_id="a")
    replayed = ex.execute("write_parquet", args, trace_id="b", replay=True)

    assert first.ok and not replayed.ok
    assert len(side_effect) == 1, "不可重放工具在重放路径不得二次写盘"


# ----------------------------------------------------------------------
# 负向对照：真实写盘失败 → TOOL_INFRA，不计 N、不固化
# ----------------------------------------------------------------------
def test_real_write_failure_is_tool_infra_not_counted(tmp_path):
    log, registry, counter = _setup(tmp_path)

    def boom_handler(**args):
        raise OSError("磁盘只读，写 Parquet 失败")

    registry.register(ToolContract(
        name="write_parquet", description="写 Parquet 分区",
        input_schema={"required": ["idempotency_key"]},
        output_schema={"type": "object"},
        permission=ToolPermission.WRITE,
        handler=boom_handler,
        purity=ToolPurity.EFFECTFUL,
        replay_policy=ToolReplayPolicy.IDEMPOTENT_KEY,
        internal_trials=2,
    ))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)

    result = ex.execute("write_parquet", {"idempotency_key": "k"}, trace_id="f")
    assert not result.ok
    assert result.failure_type == FailureType.TOOL_INFRA.value
    # 写盘失败不计 N（internal_trials=2 也不该派生）
    assert all(counter.get_n(b) == 0 for b in counter.get_batch_ids())
    # 未固化：无 tool_completed
    assert not any(e.event_type == "tool_completed" for e in log.events)
