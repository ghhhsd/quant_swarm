"""ExecutionJournal（v6.26）：effect 级幂等执行 + 只读重建视图。

执行协议（Q61 统一模型）：
    journal.call(entry, step_name, inputs, action) -> result, replayed
        key = step_key(entry, step_name, inputs)   # 内容寻址，非位置寻址
        if state.has(key):
            state.verify_result(key, ...)          # output_fp 校验，脏结果显式拒收
            append EXEC_STEP_REPLAYED              # 留痕：读回，未重做
            return snapshot.result, True
        result = action()                          # 真正执行（纯计算或 effect）
        append EXEC_STEP_STARTED
        append EXEC_STEP_SNAPSHOT(result=result, output_fp=fp)
        return result, False

崩溃窗口（用户 Q58 裁决"重做"）：
- 快照落盘后崩 → 命中读回，不重做 action（LLM response 场景：直接拿 response）
- action 未落快照就崩 → 无命中，重做（本批 run_min_kernel 是纯计算，重做安全）
- 纯函数任意点崩 → 重算/读回结果一致，两种都对

JournalRebuilder（只读重建）只接只读句柄：接口层不给 append，从类型上
杜绝副作用。它从同一批事件 + SnapshotStore fold 出 context/decisions/tool_results。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple, runtime_checkable

from quant_swarm.core import events as ev
from quant_swarm.core.replay.execution_state import (
    ExecutionState, canonical_fp, step_key,
)


@runtime_checkable
class ReadOnlyEventLog(Protocol):
    """只读事件源——重建视图只接这个接口，结构上没有 append。"""
    def get_events(self) -> List[Any]: ...
    def query(self, *args, **kwargs) -> List[Any]: ...


class ExecutionJournal:
    """带 run_id scope 的 effect 级执行日志（读写句柄，由生产链路持有）。"""
    def __init__(self, event_log: Any, *, run_id: str,
                 state: Optional[ExecutionState] = None):
        self.event_log = event_log
        self.run_id = run_id
        self.scope = {"run_id": run_id}
        self.state = state if state is not None else ExecutionState.from_events(
            event_log.get_events(), run_id=run_id)

    @classmethod
    def attach(cls, event_log: Any, identity: Any) -> "ExecutionJournal":
        """从 RunIdentity 装配（顶层 run 身份已声明的场景）。"""
        return cls(event_log, run_id=identity.run_id)

    def call(self, entry: str, step_name: str, inputs: Dict[str, Any],
             action: Callable[[], Any]) -> Tuple[Any, bool]:
        """执行一次 effect 步：命中读回，未命中执行+落快照。

        返回 (result, replayed)。replayed=True 表示从事件流读回、未重做 action。
        """
        key = step_key(entry, step_name, inputs)
        hit = self.state.get(key)
        if hit is not None:
            result = hit["result"]
            self.state.verify_result(key, result)
            self.event_log.append(ev.EXEC_STEP_REPLAYED, {
                "entry": entry, "step": step_name, "step_key": key,
                "output_fp": hit["output_fp"], "from_run": self.run_id,
            }, scope=self.scope)
            return result, True

        self.event_log.append(ev.EXEC_STEP_STARTED, {
            "entry": entry, "step": step_name, "step_key": key,
        }, scope=self.scope)
        result = action()
        fp = canonical_fp(result)
        self.event_log.append(ev.EXEC_STEP_SNAPSHOT, {
            "entry": entry, "step": step_name, "step_key": key,
            "output_fp": fp, "result": result,
        }, scope=self.scope)
        # 同步进内存 state，保证同进程内后续步命中
        self.state.effects[key] = {
            "step_name": step_name, "output_fp": fp, "result": result,
        }
        self.state.cursor = key
        self.state.progress[step_name] = result
        return result, False


class JournalRebuilder:
    """只读重建视图（事故取证 / 合规审计，零副作用）。

    关键：构造函数运行时校验句柄只读——传入带 append 的对象直接拒绝，
    这样"只读重建绝不写事实源"不是靠调用方自觉，而是结构性保证。
    """
    def __init__(self, event_source: ReadOnlyEventLog, *, run_id: str):
        if not isinstance(event_source, ReadOnlyEventLog):
            raise TypeError(
                "JournalRebuilder 只接受只读事件源（禁止 append），"
                f"实际传入 {type(event_source).__name__}")
        if hasattr(event_source, "append"):
            raise TypeError("JournalRebuilder 拒绝带 append 的句柄（零副作用红线）")
        self.source = event_source
        self.run_id = run_id

    def rebuild(self) -> ExecutionState:
        """从事件流只读 fold 出执行状态；不 append、不调用任何 action。"""
        return ExecutionState.from_events(
            self.source.get_events(), run_id=self.run_id)

    def report(self) -> Dict[str, Any]:
        """审计视图：context / decisions / tool_results / cursor。

        decisions 用 step_key（内容寻址键）标识；tool_results 用 step_name
        索引（人可读，与 progress 同源），便于事故取证直接定位某一步结果。
        """
        state = self.rebuild()
        return {
            "run_id": self.run_id,
            "context": dict(state.identity),
            "decisions": [
                {"step_key": k, "step": v["step_name"],
                 "output_fp": v["output_fp"]}
                for k, v in state.effects.items()
            ],
            "tool_results": dict(state.progress),
            "cursor": state.cursor,
        }


__all__ = ["ExecutionJournal", "JournalRebuilder", "ReadOnlyEventLog"]
