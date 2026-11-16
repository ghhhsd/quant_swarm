"""AuditedLLMClient（v5.1：黑匣子记录仪）。

关键设计：
1. 请求指纹 + 不可变快照
2. 确定性重试（无隐式重试）
3. 强契约结构化输出
4. 流量控制（令牌桶）
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from core.event_log import EventLog, GLOBAL_EVENT_LOG
from core.llm.fingerprint import RequestFingerprint
from core.llm.snapshot_store import SnapshotStore
from core.llm.defensive_parser import DefensiveParser, ParseError
from core.llm.throttler import Throttler, Priority


@dataclass
class LLMResponse:
    """LLM 响应。"""
    ok: bool
    output: str = ""
    fingerprint: str = ""
    snapshot_ref: str = ""
    error: Optional[str] = None


class AuditedLLMClient:
    """AuditedLLMClient。"""

    def __init__(self, llm_client,
                 event_log: Optional[EventLog] = None,
                 snapshot_store: Optional[SnapshotStore] = None,
                 throttler: Optional[Throttler] = None):
        self.llm_client = llm_client  # 底层 LLMClient
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.snapshot_store = snapshot_store or SnapshotStore()
        self.throttler = throttler or Throttler()

    def complete(self, messages: List[Dict[str, Any]],
                 model: str = "default",
                 params: Optional[Dict[str, Any]] = None,
                 system_prompt: str = "",
                 priority: Priority = Priority.ANALYST,
                 trace_id: str = "") -> LLMResponse:
        """发起调用（无隐式重试）。"""
        params = params or {}
        fp = RequestFingerprint.compute(model, messages, params, system_prompt)

        # 1) 限流
        if not self.throttler.acquire(endpoint=model):
            return LLMResponse(ok=False, fingerprint=fp.combined_hash,
                               error="限流拒绝")

        # 2) 记录发起事件
        self.event_log.append("llm_call_initiated", {
            "fingerprint": fp.combined_hash,
            "model": model,
            "trace_id": trace_id,
            "priority": int(priority),
        })

        # 3) 调用底层 LLM
        try:
            record = self.llm_client.complete(
                system_prompt + "\n\n" + messages[-1].get("content", "")
                if messages else system_prompt,
                role="audited", temperature=params.get("temperature", 0.7),
            )
            output = record.output
        except Exception as e:
            self.event_log.append("llm_call_failed", {
                "fingerprint": fp.combined_hash,
                "error": str(e),
            })
            return LLMResponse(ok=False, fingerprint=fp.combined_hash,
                               error=str(e))

        # 4) 保存快照（引用路径进事件流）
        snapshot_ref = self.snapshot_store.save(
            fp.combined_hash,
            {"model": model, "messages": messages,
             "params": params, "system_prompt": system_prompt},
            {"output": output},
        )

        # 5) 记录完成事件
        self.event_log.append("llm_call_completed", {
            "fingerprint": fp.combined_hash,
            "snapshot_ref": snapshot_ref,
            "trace_id": trace_id,
        })

        return LLMResponse(
            ok=True, output=output,
            fingerprint=fp.combined_hash,
            snapshot_ref=snapshot_ref,
        )