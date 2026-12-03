"""v5.4 用户叙事 + 自主探索双入口。

核心纪律：
- 两个入口只改变 provenance 与配额，不改变下游 NarrativeGate/Proxy/L2/VaG；
- 用户叙事必须落 provenance(author/ts/mode/source)，否则不可重放；
- 超配额叙事排队拒绝，不静默丢弃、不扩权。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional
import hashlib
import re
import threading
import time

from quant_swarm.core import events as flow_events
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core.intake.schema import (
    BudgetAllocation,
    NarrativeMode,
    NarrativeRecord,
    NarrativeSource,
    Provenance,
)
from quant_swarm.main_tier.l1_favor.narrative import (
    DecayPattern, Direction, Narrative,
)
from quant_swarm.main_tier.l1_favor.narrative_gate import NarrativeGate


def _token_set(text: str) -> set:
    return set(re.findall(r"[A-Za-z_]+|[\u4e00-\u9fff]+|\d+", text.lower()))


def token_jaccard(left: str, right: str) -> float:
    a, b = _token_set(left), _token_set(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class IntakeRateLimiter:
    """同一 author 的突发提交限流（先到先得）。"""

    def __init__(self, max_per_author: int = 10, window_s: float = 3600.0):
        self.max_per_author = max(1, int(max_per_author))
        self.window_s = float(window_s)
        self._hits: Dict[str, List[float]] = {}
        self._lock = threading.Lock()

    def check(self, author: str, now: Optional[float] = None) -> bool:
        ts = time.time() if now is None else float(now)
        with self._lock:
            hits = [t for t in self._hits.get(author, [])
                    if ts - t <= self.window_s]
            if len(hits) >= self.max_per_author:
                self._hits[author] = hits
                return False
            hits.append(ts)
            self._hits[author] = hits
            return True


@dataclass
class UserNarrativeRequest:
    """用户输入（自由文本 + 可选方向提示）。"""

    text: str
    author: str
    direction_hint: str = ""
    family: str = ""
    mode: NarrativeMode = NarrativeMode.PRODUCTION
    ts: Optional[float] = None


class UserNarrativeIntake:
    """把用户自然语言提交转换成统一 NarrativeRecord。"""

    def __init__(self, event_log: Optional[EventLog] = None,
                 gate: Optional[NarrativeGate] = None,
                 taxonomy: Optional[Any] = None,
                 post_hoc_detector: Optional[Any] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.gate = gate or NarrativeGate(self.event_log)
        self.taxonomy = taxonomy
        self.detector = post_hoc_detector

    @staticmethod
    def _direction(text: str, hint: str) -> Direction:
        raw = f"{hint} {text}"
        if re.search(r"做多|看多|上涨|long", raw, flags=re.I):
            return Direction.LONG
        if re.search(r"做空|看空|下跌|short", raw, flags=re.I):
            return Direction.SHORT
        return Direction.NEUTRAL

    def submit(self, request: UserNarrativeRequest) -> Optional[NarrativeRecord]:
        text = str(request.text or "").strip()
        if len(text) < 8:
            self._reject("", "user_text_too_short", request.author)
            return None

        ts = float(request.ts if request.ts is not None else time.time())
        raw_family = str(request.family or request.direction_hint or "other").strip()
        provisional_hash = hashlib.sha256(
            f"{request.author}|{ts}|{text}".encode("utf-8")
        ).hexdigest()

        resolved_family = raw_family
        if self.taxonomy is not None and hasattr(self.taxonomy, "resolve"):
            resolved_family, status = self.taxonomy.resolve(
                raw_family, narrative_hash=provisional_hash,
                author=request.author)
            if status == "proposal_pending" \
                    and request.mode == NarrativeMode.PRODUCTION:
                self._reject(provisional_hash, "family_proposal_pending",
                             request.author, family=raw_family)
                return None

        hid = f"user_{request.author}_{int(ts * 1000)}_{provisional_hash[:8]}"
        narrative = Narrative(
            hid=hid,
            mechanism_family=resolved_family,
            direction=self._direction(text, request.direction_hint),
            conditions=[f"user_text:{text[:80]}"],
            decay=DecayPattern.UNKNOWN,
            economic_logic=text,
            falsifiable_statement=(
                f"若用户叙事“{text[:60]}”对应的可观测收益符号不成立则证伪"
            ),
        )
        try:
            gate_result = self.gate.commit(narrative)
        except ValueError as exc:
            self._reject(provisional_hash, "duplicate_commit",
                         request.author, family=resolved_family,
                         detail=str(exc))
            return None
        if not gate_result.passed or gate_result.commitment is None:
            self._reject(provisional_hash, "narrative_gate_rejected",
                         request.author, family=resolved_family)
            return None

        commitment = gate_result.commitment
        record = NarrativeRecord(
            narrative=narrative,
            commitment=commitment,
            narrative_hash=commitment.hash,
            provenance=Provenance(
                source=NarrativeSource.USER_DIRECTED,
                author=request.author,
                ts=ts,
                mode=request.mode,
                metadata={"raw_family": raw_family},
            ),
            family=resolved_family,
        )
        self._enrich_post_hoc(record)
        self.event_log.append(flow_events.NARRATIVE_PROPOSED, {
            "hid": record.hid,
            "family": record.family,
            "narrative": narrative.to_dict(),
            "narrative_hash": record.narrative_hash,
            "source": record.provenance.source.value,
            "author": request.author,
            "mode": record.provenance.mode.value,
        })
        return record

    def _enrich_post_hoc(self, record: NarrativeRecord) -> None:
        if self.detector is None or not hasattr(self.detector, "assess"):
            return
        flags = self.detector.assess(record)
        record.post_hoc = bool(flags.get("post_hoc", False))
        record.suspected_post_hoc = bool(
            flags.get("suspected_post_hoc", False))
        record.cluster_id = str(flags.get("cluster_id") or record.cluster_id)

    def _reject(self, narrative_hash: str, reason: str, author: str,
                family: str = "", detail: str = "") -> None:
        self.event_log.append(flow_events.NARRATIVE_INTAKE_REJECTED, {
            "narrative_hash": narrative_hash,
            "source": NarrativeSource.USER_DIRECTED.value,
            "author": author,
            "family": family,
            "reason": reason,
            "detail": detail,
        })


class AutonomousExplorer:
    """自主通道：消费 ResearchPolicy，调用 Narrator 生成叙事。"""

    def __init__(self, narrator: Any, event_log: Optional[EventLog] = None,
                 post_hoc_detector: Optional[Any] = None):
        self.narrator = narrator
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.detector = post_hoc_detector

    def run(self, policy_result: Any, batch_id: str,
            mode: NarrativeMode = NarrativeMode.PRODUCTION) -> List[NarrativeRecord]:
        result = self.narrator.propose(policy_result, batch_id=batch_id)
        records: List[NarrativeRecord] = []
        for narrative, commitment in zip(result.narratives,
                                         result.commitments):
            record = NarrativeRecord(
                narrative=narrative,
                commitment=commitment,
                narrative_hash=getattr(commitment, "hash",
                                       narrative.content_hash()),
                provenance=Provenance(
                    source=NarrativeSource.AGENT_AUTONOMOUS,
                    author="narrator",
                    ts=time.time(),
                    mode=mode,
                    metadata={"policy_hash": policy_result.policy_hash},
                ),
                family=narrative.mechanism_family,
            )
            if self.detector is not None and hasattr(self.detector, "assess"):
                flags = self.detector.assess(record)
                record.post_hoc = bool(flags.get("post_hoc", False))
                record.suspected_post_hoc = bool(
                    flags.get("suspected_post_hoc", False))
                record.cluster_id = str(
                    flags.get("cluster_id") or record.cluster_id)
            records.append(record)
        return records


class NarrativeIntake:
    """双入口汇合器：用户叙事 + 自主探索 → 统一 NarrativeRecord 列表。"""

    def __init__(self, event_log: Optional[EventLog] = None,
                 user_intake: Optional[UserNarrativeIntake] = None,
                 explorer: Optional[AutonomousExplorer] = None,
                 limiter: Optional[IntakeRateLimiter] = None,
                 post_hoc_detector: Optional[Any] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.user_intake = user_intake
        self.explorer = explorer
        self.limiter = limiter or IntakeRateLimiter()
        self.detector = post_hoc_detector

    def collect(self, policy_result: Any,
                allocation: BudgetAllocation,
                batch_id: str,
                user_narratives: Optional[List[Any]] = None,
                mode: NarrativeMode = NarrativeMode.PRODUCTION
                ) -> List[NarrativeRecord]:
        accepted: List[NarrativeRecord] = []
        seen: Dict[str, NarrativeRecord] = {}

        user_cap = allocation.cap_for(NarrativeSource.USER_DIRECTED)
        user_accepted = 0
        if self.user_intake is not None:
            for raw in user_narratives or []:
                req = raw if isinstance(raw, UserNarrativeRequest) else \
                    UserNarrativeRequest(**raw) if isinstance(raw, dict) else \
                    UserNarrativeRequest(text=str(raw), author="user")
                req.mode = mode if req.mode == NarrativeMode.PRODUCTION else req.mode
                if not self.limiter.check(req.author):
                    self._reject("", "rate_limited", req.author)
                    continue
                if user_accepted >= user_cap:
                    self._reject("", "user_quota_exceeded", req.author)
                    continue
                record = self.user_intake.submit(req)
                if record is None:
                    continue
                duplicate = self._duplicate_of(record, seen)
                if duplicate is not None:
                    record.blocked = True
                    record.rejection_reason = "duplicate_narrative"
                    self._reject(record.narrative_hash, "duplicate_narrative",
                                 req.author, detail=duplicate)
                    continue
                seen[record.narrative_hash] = record
                accepted.append(record)
                user_accepted += 1

        if self.explorer is not None:
            autonomous = self.explorer.run(policy_result, batch_id, mode=mode)
            agent_min = allocation.cap_for(NarrativeSource.AGENT_AUTONOMOUS)
            eps_cap = allocation.cap_for(NarrativeSource.EPSILON_EXPLORE)
            remaining = max(0, allocation.total_budget - len(accepted))
            eps_used = 0
            for idx, record in enumerate(autonomous[:remaining]):
                if idx >= agent_min and eps_used < eps_cap:
                    record.provenance = replace(
                        record.provenance,
                        source=NarrativeSource.EPSILON_EXPLORE,
                        metadata={**record.provenance.metadata,
                                  "epsilon_reason": "autonomous_overflow"},
                    )
                    eps_used += 1
                # 自主通道内部不做近邻去重：Narrator 已按 family 配额生成，
                # 后续 ProxyScreener 才是成本闸门。此处只做跨通道去重。
                cross_channel = {
                    h: r for h, r in seen.items()
                    if r.provenance.source == NarrativeSource.USER_DIRECTED
                }
                duplicate = self._duplicate_of(record, cross_channel)
                if duplicate is not None:
                    self._reject(record.narrative_hash, "duplicate_narrative",
                                 record.provenance.author, detail=duplicate)
                    continue
                seen[record.narrative_hash] = record
                accepted.append(record)

        for record in accepted:
            self.event_log.append(flow_events.NARRATIVE_INTAKE_ACCEPTED, {
                **record.to_dict(),
                "batch_id": batch_id,
                "round_idx": int(getattr(policy_result, "round_idx", 1)),
            })
        return accepted

    @staticmethod
    def _duplicate_of(record: NarrativeRecord,
                      seen: Dict[str, NarrativeRecord]) -> Optional[str]:
        if record.narrative_hash in seen:
            return record.narrative_hash
        text = getattr(record.narrative, "economic_logic", "")
        for existing in seen.values():
            other = getattr(existing.narrative, "economic_logic", "")
            if token_jaccard(text, other) >= 0.85:
                return existing.narrative_hash
        return None

    def _reject(self, narrative_hash: str, reason: str, author: str,
                detail: str = "") -> None:
        self.event_log.append(flow_events.NARRATIVE_INTAKE_REJECTED, {
            "narrative_hash": narrative_hash,
            "author": author,
            "reason": reason,
            "detail": detail,
        })
