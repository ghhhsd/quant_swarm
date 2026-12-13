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
from quant_swarm.core.event_log.checkpoint import (
    AutoCheckpoint, CheckpointError, replay_from, verify_checkpoint,
)
from quant_swarm.core.replay.execution_state import (
    EXECUTION_STATE_NAME, ExecutionState, canonical_fp, step_key,
)

# 生产阈值：默认不频繁落盘；由装配方按需调小（测试用）。
DEFAULT_AUTO_CHECKPOINT_INTERVAL = 100_000


@runtime_checkable
class ReadOnlyEventLog(Protocol):
    """只读事件源——重建视图只接这个接口，结构上没有 append。"""
    def get_events(self) -> List[Any]: ...
    def query(self, *args, **kwargs) -> List[Any]: ...


def _checkpoint_prefix(run_id: str) -> str:
    """由 run_id 生成合法检查点前缀（CheckpointStore 拒绝路径分隔符）。"""
    cleaned = "".join(
        c if (c.isalnum() or c in "-_") else "-" for c in str(run_id))
    return f"exec-{cleaned}"[:80] or "exec"


class ExecutionJournal:
    """带 run_id scope 的 effect 级执行日志（读写句柄，由生产链路持有）。

    auto_checkpoint_interval：给定则在 call() 末尾自动触发检查点（state 已
    fold 到最新之后）。刻意**不**走 event_log.install_auto_checkpoint()——后者
    在 append 内部触发，SNAPSHOT 落盘时内存 state 尚未更新，会存下"位点含该
    事件、状态却缺它"的检查点，恢复后该 effect 永久丢失。
    """
    def __init__(self, event_log: Any, *, run_id: str,
                 state: Optional[ExecutionState] = None,
                 auto_checkpoint_interval: Optional[int] = None,
                 auto_checkpoint_keep: int = 3,
                 checkpoint_prefix: Optional[str] = None):
        self.event_log = event_log
        self.run_id = run_id
        self.scope = {"run_id": run_id}
        self.state = state if state is not None else ExecutionState.from_events(
            event_log.get_events(), run_id=run_id)
        self.auto_checkpoint: Optional[AutoCheckpoint] = None
        if auto_checkpoint_interval is not None:
            self.enable_auto_checkpoint(
                interval=auto_checkpoint_interval,
                keep=auto_checkpoint_keep, prefix=checkpoint_prefix)

    @classmethod
    def attach(cls, event_log: Any, identity: Any, *,
               auto_checkpoint_interval: Optional[int] = None,
               auto_checkpoint_keep: int = 3) -> "ExecutionJournal":
        """从 RunIdentity 装配（顶层 run 身份已声明的场景）。"""
        return cls(event_log, run_id=identity.run_id,
                   auto_checkpoint_interval=auto_checkpoint_interval,
                   auto_checkpoint_keep=auto_checkpoint_keep,
                   checkpoint_prefix=_checkpoint_prefix(identity.run_id))

    def enable_auto_checkpoint(self, *, interval: int, keep: int = 3,
                               prefix: Optional[str] = None) -> AutoCheckpoint:
        """装配检查点加速（重复调用只重置位点，不换投影对象）。"""
        if interval <= 0:
            raise ValueError(f"auto_checkpoint_interval 必须为正: {interval}")
        if self.auto_checkpoint is None:
            self.auto_checkpoint = AutoCheckpoint(
                event_log=self.event_log,
                projections={EXECUTION_STATE_NAME: self.state},
                interval=interval, keep=keep,
                prefix=prefix or _checkpoint_prefix(self.run_id),
            )
        # 位点钉在装配时刻，历史事件不会立刻触发一次全量检查点。
        self.auto_checkpoint.reset()
        return self.auto_checkpoint

    def _maybe_checkpoint(self) -> None:
        if self.auto_checkpoint is None:
            return
        try:
            self.auto_checkpoint.maybe_checkpoint()
        except CheckpointError:
            # 检查点是可丢弃的加速结构，失败绝不阻断 effect 写入（同 append 纪律）。
            pass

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
            self._maybe_checkpoint()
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
        # state 已 fold 到最新位点后才允许检查点落盘（见 __init__ 注释）。
        self._maybe_checkpoint()
        return result, False


class JournalRebuilder:
    """只读重建视图（事故取证 / 合规审计，零副作用）。

    关键：构造函数运行时校验句柄只读——传入带 append 的对象直接拒绝，
    这样"只读重建绝不写事实源"不是靠调用方自觉，而是结构性保证。

    checkpoint_store 可选：给定时先找该 run 的最新有效检查点做增量回放加速；
    对账失败 / run 不匹配 / 检查点损坏一律静默退化全量 fold，绝不带着错状态继续。
    全程只调 verify_checkpoint + replay_from 这类纯读函数，**不**走会 append
    CHECKPOINT_RESTORED / CHECKPOINT_REJECTED 的 event_log.restore_checkpoint。
    """
    def __init__(self, event_source: ReadOnlyEventLog, *, run_id: str,
                 checkpoint_store: Any = None):
        if not isinstance(event_source, ReadOnlyEventLog):
            raise TypeError(
                "JournalRebuilder 只接受只读事件源（禁止 append），"
                f"实际传入 {type(event_source).__name__}")
        if hasattr(event_source, "append"):
            raise TypeError("JournalRebuilder 拒绝带 append 的句柄（零副作用红线）")
        self.source = event_source
        self.run_id = run_id
        self.checkpoint_store = checkpoint_store
        self.last_checkpoint: Optional[str] = None
        self.last_replayed_events: int = 0

    def rebuild(self) -> ExecutionState:
        """从事件流只读 fold 出执行状态；不 append、不调用任何 action。"""
        events = self.source.get_events()
        accelerated = self._rebuild_from_checkpoint(events)
        if accelerated is not None:
            return accelerated
        return ExecutionState.from_events(events, run_id=self.run_id)

    def _rebuild_from_checkpoint(self, events: List[Any]) -> Optional[ExecutionState]:
        """从最新匹配的检查点增量重建；任何异常都退化全量（返回 None）。"""
        if self.checkpoint_store is None:
            return None
        try:
            stored = self.checkpoint_store.list_checkpoints()
        except (OSError, ValueError, TypeError):
            return None
        for item in reversed(stored):  # 新位点 → 旧位点
            cp = item.checkpoint
            raw = cp.projections.get(EXECUTION_STATE_NAME)
            if not isinstance(raw, dict):
                continue
            if str(raw.get("run_id", "")) != self.run_id:
                continue  # 跨 run 隔离：绝不拿别人的检查点续自己的状态
            try:
                verify_checkpoint(cp, events)
                state = ExecutionState(run_id=self.run_id)
                replayed = replay_from(
                    cp, events, {EXECUTION_STATE_NAME: state})
                # identity 来自幂等声明（数量恒定），位点前的声明单独 fold 补齐：
                # 检查点可能在声明落盘前捕获，否则审计视图 context 会为空。
                for event in events[:cp.last_seq]:
                    if event.event_type == ev.RESEARCH_MODE_ENTERED:
                        state.apply_event(event)
            except (CheckpointError, ValueError, KeyError, TypeError):
                continue  # 损坏 / 位点漂移 → 退化全量 fold
            self.last_checkpoint = item.name
            self.last_replayed_events = replayed
            return state
        return None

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
            "checkpoint": self.last_checkpoint,
            "replayed_events": self.last_replayed_events,
        }


__all__ = [
    "ExecutionJournal", "JournalRebuilder", "ReadOnlyEventLog",
    "DEFAULT_AUTO_CHECKPOINT_INTERVAL",
]
