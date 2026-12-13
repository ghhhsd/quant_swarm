"""搜索批次计数器（v5.1：N 口径按"被统计结果筛过"）。

关键变更（v5.1）：
1. N 不按"层"数，按"凡被任何一层用统计结果筛过的叙事"数。
2. 三层筛选都计入 N：
   - L1 语法/结构筛掉的：不计 N（没看结果，纯合规过滤）
   - 代理打分（子样本 IC）筛掉的：计 N（瞄了一眼样本 IC 并据此淘汰）
   - L2/L5 筛掉的：计 N（进了编码/门控）
3. 叙事提出即记"proposed"事件，但只有"被统计结果筛过"才计入 N。

为什么需要：
- 自主挖掘后，如果 N 仍按因子回测计，真实搜索批次被系统性低估，
  FDR 校正不足、假显著因子自动成批放行。
- 代理打分层如果筛掉的叙事不计入 N，等于用一个新洞补旧洞。
"""
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional, Set
import threading
import time

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core import events as flow_events


# 合法 trial mode 全集：未登记的取值硬拒。mode 是自由字符串时，一次拼写错误
# （"prodution"）会让试验静默不计入 N——N 被系统性低估比报错危险得多。
TRIAL_MODES = ("production", "acceptance", "stub", "exploratory")


class UnknownTrialModeError(ValueError):
    """trial mode 未登记（禁止静默不计入 N）。"""


class ScreeningLevel(str, Enum):
    """筛选层级。"""
    PROPOSED = "proposed"              # Level 0：提出，未筛
    PROXY_SCREENED = "proxy_screened"  # Level 1：代理打分筛过
    L2_ENCODED = "l2_encoded"          # Level 2：进入 L2 编码
    BACKTESTED = "backtested"          # Level 3：进入回测
    ADMITTED = "admitted"              # Level 4：通过 L5 门控


@dataclass
class TrialRecord:
    """单次试验记录（v5.1 + v5.4 统计口径）。"""
    batch_id: str
    hid: str
    screening_level: str
    net_sharpe: Optional[float] = None
    n_obs: int = 0
    timestamp: float = 0.0
    proxy_score: Optional[float] = None
    # 兼容旧 API（core.stats.result.TrialRecord 有此字段）
    trial_index: int = 0
    # v5.6：冷启动留痕与政策溯源（方案批次一）
    narrative_hash: str = ""
    policy_hash: str = ""
    dedup_skipped: bool = False
    # v5.4：双入口统计口径
    provenance: Dict[str, Any] = None
    mode: str = "production"
    post_hoc: bool = False
    suspected_post_hoc: bool = False
    cluster_id: str = ""
    counted_in_n: bool = True
    effective_n: float = 1.0

    def to_dict(self):
        return {
            "batch_id": self.batch_id,
            "hid": self.hid,
            "screening_level": self.screening_level,
            "net_sharpe": self.net_sharpe,
            "n_obs": self.n_obs,
            "timestamp": self.timestamp,
            "proxy_score": self.proxy_score,
            "trial_index": self.trial_index,
            "narrative_hash": self.narrative_hash,
            "policy_hash": self.policy_hash,
            "dedup_skipped": self.dedup_skipped,
            "provenance": dict(self.provenance or {}),
            "mode": self.mode,
            "post_hoc": bool(self.post_hoc),
            "suspected_post_hoc": bool(self.suspected_post_hoc),
            "cluster_id": self.cluster_id,
            "counted_in_n": bool(self.counted_in_n),
            "effective_n": float(self.effective_n),
        }


class SearchBatchCounter:
    """搜索批次计数器（v5.1）。

    N 口径 = "凡被任何一层用统计结果筛过的叙事数"。
    """

    def __init__(self, event_log: SqliteEventLog):
        self.event_log = event_log
        self._trials: Dict[str, List[TrialRecord]] = {}
        self._counted_hids: Dict[str, Set[str]] = {}
        self._acceptance_hids: Dict[str, Set[str]] = {}
        self._clusters: Dict[str, Dict[str, Set[str]]] = {}
        # v5.6 批次 A：并发记账的单一序列化点。N 口径是统计合法性地基，
        # 并发下三处容器（_trials/_counted_hids/_clusters）必须原子更新，
        # 否则 idx 与 effective_n 都会竞态导致漏计/重计。
        self._lock = threading.RLock()

    def record(self, batch_id: str, hid: str,
               screening_level: ScreeningLevel,
               net_sharpe: Optional[float] = None,
               n_obs: int = 0,
               proxy_score: Optional[float] = None,
               narrative_hash: str = "",
               policy_hash: str = "",
               dedup_skipped: bool = False,
               provenance: Optional[Dict[str, Any]] = None,
               mode: str = "production",
               post_hoc: bool = False,
               suspected_post_hoc: bool = False,
               cluster_id: str = "",
               effect_meta: Optional[Dict[str, Any]] = None,
               effect_scope: Optional[Dict[str, Any]] = None) -> TrialRecord:
        """记录一次试验。只有 screening_level >= PROXY_SCREENED 才计入 N。

        ``effect_meta``/``effect_scope``（Q81 第 3 步）可选：有则把 ``_effect``
        元数据与 run_id scope 并入 ``TRIAL_RECORDED`` 那**同一次 append**——
        拆成"先记账、后补 Effect 事件"会留下崩溃窗口，恢复时重复增 N 污染 FDR。
        默认 None 时行为与旧版完全一致（零行为变更）。N 语义不受影响：这里
        只附审计元数据，不做 hid 去重、不碰 ``_counted_hids``。

        兼容旧调用 record(batch_id, hid, net_sharpe, n_obs)：
        当第三参数为数值时，视为旧签名，screening_level 取 BACKTESTED。
        """
        if not isinstance(screening_level, ScreeningLevel):
            # 旧签名：第三参是 net_sharpe，第四参是 n_obs
            old_net_sharpe = screening_level
            old_n_obs = net_sharpe if isinstance(net_sharpe, int) else 0
            screening_level = ScreeningLevel.BACKTESTED
            net_sharpe = old_net_sharpe
            n_obs = old_n_obs

        mode_value = getattr(mode, "value", str(mode))
        if mode_value not in TRIAL_MODES:
            raise UnknownTrialModeError(
                f"未登记的 trial mode: {mode_value!r}；合法值 {TRIAL_MODES}"
            )

        with self._lock:
            idx = len(self._trials.get(batch_id, [])) + 1
            counted = (
                mode_value == "production"
                and not post_hoc
                and screening_level != ScreeningLevel.PROPOSED
            )
            cluster_key = str(cluster_id or hid)
            clusters = self._clusters.setdefault(batch_id, {})
            cluster_hids = clusters.setdefault(cluster_key, set())
            cluster_hids.add(hid)
            effective_n = round(1.0 / len(cluster_hids), 6) if counted else 0.0

            record = TrialRecord(
                batch_id=batch_id,
                hid=hid,
                screening_level=screening_level.value,
                net_sharpe=net_sharpe,
                n_obs=n_obs,
                timestamp=time.time(),
                proxy_score=proxy_score,
                trial_index=idx,
                narrative_hash=narrative_hash,
                policy_hash=policy_hash,
                dedup_skipped=dedup_skipped,
                provenance=dict(provenance or {}),
                mode=mode_value,
                post_hoc=bool(post_hoc),
                suspected_post_hoc=bool(suspected_post_hoc),
                cluster_id=cluster_key,
                counted_in_n=bool(counted),
                effective_n=effective_n,
            )
            self._trials.setdefault(batch_id, []).append(record)
            if counted:
                self._counted_hids.setdefault(batch_id, set()).add(hid)
            elif mode_value == "acceptance" \
                    and screening_level != ScreeningLevel.PROPOSED:
                self._acceptance_hids.setdefault(batch_id, set()).add(hid)
            payload = record.to_dict()
            if effect_meta is not None:
                from quant_swarm.core.effect.event_meta import attach_effect
                payload = attach_effect(payload, effect_meta)
            self.event_log.append(
                flow_events.TRIAL_RECORDED, payload, scope=effect_scope)
            # v6.25 续·任务 2：N 经 TrialRecorder 落 trials 表（受限写口）。
            # 延迟 import 避免 trial_recorder ↔ trial_counter 模块级循环；
            # 防御式检查 event_log 是 SqliteEventLog（有 _conn）才落库，
            # FakeLog 下静默跳过。
            self._persist_trial(record)
            return record

    def _persist_trial(self, record: "TrialRecord") -> None:
        """把已派生的 TrialRecord 落 trials 表（唯一写口经 TrialRecorder）。"""
        if not hasattr(self.event_log, "_conn"):
            return
        try:
            from quant_swarm.core.stats.trial_recorder import TrialRecorder
            TrialRecorder(self.event_log).record(record)
        except Exception:  # noqa: BLE001 - trials 是投影，落库失败不阻断 N 记账
            pass

    def get_n(self, batch_id: str) -> int:
        """获取该批次的生产 N（被统计筛过且非 post_hoc，去重）。"""
        return len(self._counted_hids.get(batch_id, set()))

    def get_n_acceptance(self, batch_id: str) -> int:
        """获取仅用于链路验收的 N（不计入生产 FDR 分母）。"""
        return len(self._acceptance_hids.get(batch_id, set()))

    def get_effective_n(self, batch_id: str) -> float:
        """按语义/AST 聚类后的有效 N：同簇多条只算 1 条。"""
        cluster_counts: Dict[str, int] = {}
        for record in self._trials.get(batch_id, []):
            if not record.counted_in_n:
                continue
            key = record.cluster_id or record.hid
            cluster_counts[key] = cluster_counts.get(key, 0) + 1
        # 每个高相关簇整体只提供一个独立试验；簇内有效份额为 1/size。
        return float(len(cluster_counts))

    def get_n_by_level(self, batch_id: str) -> Dict[str, int]:
        """按筛选层级统计（用于审计）。"""
        counts: Dict[str, int] = {}
        for record in self._trials.get(batch_id, []):
            level = record.screening_level
            counts[level] = counts.get(level, 0) + 1
        return counts

    def get_records(self, batch_id: str,
                    screening_level: Optional[ScreeningLevel] = None
                    ) -> List[TrialRecord]:
        records = self._trials.get(batch_id, [])
        if screening_level is not None:
            records = [r for r in records
                       if r.screening_level == screening_level.value]
        return list(records)

    def get_sharpes(self, batch_id: str) -> List[float]:
        return [r.net_sharpe for r in self._trials.get(batch_id, [])
                if r.net_sharpe is not None]

    def get_batch_ids(self) -> List[str]:
        return list(self._trials.keys())

    def summary(self) -> Dict:
        return {
            "n_batches": len(self._trials),
            "by_batch": {
                b: {
                    "n_counted": self.get_n(b),
                    "n_acceptance": self.get_n_acceptance(b),
                    "n_effective": self.get_effective_n(b),
                    "n_by_level": self.get_n_by_level(b),
                }
                for b in self._trials
            },
        }