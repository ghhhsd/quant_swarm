"""统一内核（v5.2：单一内核 + 薄适配器 + 三份配置）。

关键设计：
1. 内核只做一件事：把请求变成确定性、可审计、带血统的 HTTP 调用。
2. 无隐式行为：不隐式重试、不隐式截断、不隐式换模型。
3. 事件流是唯一事实源；快照 append-only。
4. 缓存命中写事件，不重复计入 N。

v5.5 修正（接口对齐）：
- ProviderCircuitBreaker → CircuitBreaker（模块内真实类名）。
- SnapshotStore.save() → put_request() / put_response()（真实接口）。
- DefensiveParser.parse_json_block/validate_schema → parse_structured
  （真实接口，且自带本地 jsonschema 校验）。
- 新增 complete_sync()：同步门面，供同步调用链（L1/L2/L7）使用；
  它只驱动同一个 async complete()，不复制任何审计逻辑。
- 新增 create_llm_client()：按 env / 显式参数构造内核，取代旧的
  OpenAIClient / DeepSeekClient / QwenClient 选路。
"""
import asyncio
import os
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, List, Optional

if TYPE_CHECKING:
    from qops.runmode import RuntimeMode

from qledger.event_log import SqliteEventLog
from qllm.adapter import OpenAICompatibleAdapter
from qllm.budget_guard import BudgetGuard
from qllm.cache import LLMCache
from qllm.circuit_breaker import CircuitBreaker
from qllm.config import PROVIDERS, ProviderConfig, get_provider_config
from qllm.cost_tracker import CostTracker
from qllm.defensive_parser import DefensiveParser
from qllm.fingerprint import RequestFingerprint
from qllm.model_lineage import ModelConfigRegistry, reject_fallback
from qllm.provider_health import ProviderHealthGate, ProviderPaused
from qllm.rate_limiter import RateLimiter, Priority
from qllm.retry_policy import RetryPolicy
from qllm.routing import (
    NonLLMRoleError, RoutingViolationError, resolve_provider,
    assert_route_honored,
)
from qllm.snapshot_store import SnapshotStore

from qledger.effect.llm_replay import (
    LLMReplayContext, ReplayDecision, READ_ONLY, RESUME,
    compute_llm_effect_key, effect_meta_from_replay, resolve_llm_replay,
)
from qledger.effect.event_meta import build_effect_payload, attach_effect
from qledger.effect.llm_replay import LLMReplayStop

from qledger.events import CONTEXT_COMPACTED, LLM_CALL_COMPLETED, LLM_CALL_FAILED, LLM_CALL_INITIATED, LLM_CALL_RETRIED, LLM_CALL_REDO, EFFECT_REPLAYED, PROVIDER_CALL_BLOCKED_PAUSED, PROVIDER_ROUTING_VIOLATION

@dataclass
class LLMResponse:
    """LLM 响应。"""
    ok: bool
    output: str = ""
    data: Any = None
    fingerprint: str = ""
    trace_id: str = ""
    snapshot_ref: str = ""
    cache_hit: bool = False
    usage: Optional[Dict] = None
    error: Optional[str] = None
    served_model: str = ""      # 服务端实际版本（v6.0）
    eval_anchor: str = ""       # 当前模型配置段锚点（v6.0）


class AuditedLLMClient:
    """统一内核。"""

    def __init__(self,
                 event_log: SqliteEventLog,
                 snapshot_store: Optional[SnapshotStore] = None,
                 rate_limiter: Optional[RateLimiter] = None,
                 circuit_breaker: Optional[CircuitBreaker] = None,
                 budget_guard: Optional[BudgetGuard] = None,
                 cache: Optional[LLMCache] = None,
                 providers: Optional[Dict[str, ProviderConfig]] = None,
                 default_provider: Optional[str] = None,
                 stub_backend=None,
                 enforce_role_routing: bool = False,
                 routing_profiles: Optional[Dict[str, str]] = None,
                 routing_mapping: Optional[Dict[str, str]] = None,
                 routing_models: Optional[Dict[str, str]] = None,
                 model_config_registry: Optional[ModelConfigRegistry] = None,
                 cost_tracker: Optional[CostTracker] = None,
                 retry_policy: Optional[RetryPolicy] = None,
                 health_gate: Optional[ProviderHealthGate] = None,
                 replay_context: Optional[LLMReplayContext] = None):
        """stub_backend：可选测试后端（旧 LLMClient 接口，见
        main_tier.l2_agents.llm_client.LLMClient）。存在时 complete() 走桩，
        但指纹/快照/事件/缓存等审计环节照常执行。生产环境不传。

        v6.0：
        - enforce_role_routing=True 时，provider 由冻结角色路由表决定，
          Agent 显式传入的 provider 必须与决策一致，否则拒绝（不静默 fallback）。
        - 裁判 / 确定性 / 骨架角色无 provider，直接拒绝调用。
        - model_config_registry 观测服务端实际版本，变更写 model_config_changed。
        """
        self.event_log = event_log
        self.snapshot_store = snapshot_store or SnapshotStore()
        self.rate_limiter = rate_limiter or RateLimiter()
        self.circuit_breaker = circuit_breaker or CircuitBreaker()
        self.budget_guard = budget_guard or BudgetGuard()
        self.cache = cache or LLMCache()
        self.stub_backend = stub_backend
        self.providers = providers or PROVIDERS
        self._default_provider = default_provider
        self.enforce_role_routing = enforce_role_routing
        self.routing_profiles = routing_profiles
        self.routing_mapping = routing_mapping
        self.routing_models = routing_models
        self.model_config_registry = (
            model_config_registry or ModelConfigRegistry())
        self.cost_tracker = cost_tracker or CostTracker(
            event_log=self.event_log)
        # 显式重试策略（v6.6 接入内核）。默认 max_attempts=0 = 不重试，
        # 保持 v5.2 以来的「内核零隐式重试」默认；生产可显式传入非零。
        self.retry_policy = retry_policy or RetryPolicy(max_attempts=0)
        # v6.8：provider 健康门控。provider 暂停后调用显式拒绝，等用户解决
        # 后 resume；不自动恢复、不 fallback。
        self.health_gate = health_gate or ProviderHealthGate(
            event_log=self.event_log)
        # v6.x Effect 读回（Q80）：默认 None = 零行为变更；仅在显式注入上下文时
        # complete() 才查 Effect 命中并读回快照。READ_ONLY 未命中抛 LLMReplayStop。
        self.replay_context = replay_context
        self._adapters: Dict[str, OpenAICompatibleAdapter] = {
            name: OpenAICompatibleAdapter(cfg)
            for name, cfg in self.providers.items()
        }
        # httpx 是可选依赖（pyproject 未列入运行时依赖）。延迟到真正发
        # HTTP 时才导入，保证桩后端/测试在没有 httpx 的环境也能用。
        self._http = None
        # Q95：complete_sync 每次 asyncio.run 新建 loop，httpx.AsyncClient 的
        # 连接池绑定首次请求的 loop，跨 loop 复用抛 'Event loop is closed'。
        self._http_loop = None
        # Q135：多线程并发下各 asyncio.run 持有独立 loop，按 loop 缓存各自
        # client，避免两线程互相把 _http 置 None 而反复重建连接池。
        self._http_by_loop: Dict[Any, Any] = {}
        self._http_lock = threading.RLock()

    def _get_http(self):
        """懒加载 httpx.AsyncClient；跨事件循环按 loop 复用（Q95 + Q135）。

        同一 loop 内复用同一 client（连接保持）；不同 loop 各有独立 client，
        旧 loop 关闭后其 client 不 aclose、交给 GC，避免连接池绑定死循环。
        _http_loop is None 表示外部注入（测试 mock / 自定义 client），尊重注入。
        STUB 路径不调用本方法，零行为变更。
        """
        import asyncio
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        with self._http_lock:
            if self._http is not None and self._http_loop is None:
                return self._http
            if loop is not None and loop in self._http_by_loop:
                self._http = self._http_by_loop[loop]
                self._http_loop = loop
                return self._http
            try:
                import httpx
            except ImportError as e:
                raise RuntimeError(
                    "真实 LLM 调用需要 httpx，请先安装：pip install httpx"
                ) from e
            client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=64))
            if loop is not None:
                self._http_by_loop[loop] = client
            self._http = client
            self._http_loop = loop
            return self._http

    def _try_replay(self, *, fp: "RequestFingerprint", provider: str,
                    effective_model: str, trace_id: str,
                    role: str, schema: Optional[dict] = None) -> Optional[LLMResponse]:
        """Effect 读回判定（Q80）。命中还原响应返回；否则 None 表示继续正常链路。

        - RESUME 命中：写 EFFECT_REPLAYED(kind=LLM) 后还原响应。
        - READ_ONLY 命中：还原响应，零 append。
        - 未命中：RESUME 写 LLM_CALL_REDO 留痕后返回 None（继续发请求）；
          READ_ONLY 抛 LLMReplayStop（停止，零副作用）。
        """
        ctx = self.replay_context
        if ctx is None:
            return None
        key = compute_llm_effect_key(
            ctx, request_fp=fp.combined_hash,
            provider=provider, effective_model=effective_model)
        decision = resolve_llm_replay(
            ctx.state, key, fp.combined_hash, self.snapshot_store)
        scope = {"run_id": ctx.run_id, "tenant": "effect-replay"}

        if decision.hit:
            if ctx.mode == RESUME:
                meta = effect_meta_from_replay(decision, key, fp.combined_hash)
                payload = {
                    "effect_key": key, "kind": "LLM", "op": "llm.complete",
                    "trace_id": trace_id, "role": role,
                    "result_ref": decision.result_ref,
                }
                self.event_log.append(
                    EFFECT_REPLAYED, attach_effect(payload, meta), scope=scope)
            return self._response_from_replay(
                decision, fp=fp, trace_id=trace_id, schema=schema)

        # 未命中：RESUME 重做留痕（Q75）；READ_ONLY 停止且零 append。
        if ctx.mode == READ_ONLY:
            raise LLMReplayStop(
                f"READ_ONLY 模式 LLM Effect 未命中（reason="
                f"{decision.reason}, key={key[:12]}），停止，不发请求")
        # REDO 仅标记「恢复场景下 Effect 未命中」的窗口重做：state 非空说明
        # 这是续跑（已有历史事件），而非首次执行。首次执行不写 REDO。
        if ctx.state.effects:
            self.event_log.append(LLM_CALL_REDO, {
                "effect_key": key, "reason": decision.reason,
                "trace_id": trace_id, "role": role,
                "provider": provider, "fingerprint": fp.combined_hash,
            }, scope=scope)
        return None

    def _attach_effect_meta(
        self, payload: Dict[str, Any], *, request_fp: str, provider: str,
        effective_model: str, resp_ref: str,
    ) -> Dict[str, Any]:
        """成功执行后给 LLM_CALL_COMPLETED 附加 Effect 元数据（仅注入上下文时）。

        元数据 fp 用**请求指纹**（调用前可算），result_ref 指向响应快照——
        二者共同构成 resume 时的命中条件（Q80）。无 replay_context 时原样返回，
        零行为变更。
        """
        ctx = self.replay_context
        if ctx is None:
            return payload
        key = compute_llm_effect_key(
            ctx, request_fp=request_fp,
            provider=provider, effective_model=effective_model)
        meta = build_effect_payload(
            effect_key=key, kind="LLM", op="llm.complete",
            fp=request_fp, result_ref=resp_ref, replayed=False)
        return attach_effect(payload, meta)

    def _response_from_replay(
        self, decision: ReplayDecision, *, fp: "RequestFingerprint",
        trace_id: str, schema: Optional[dict],
    ) -> LLMResponse:
        """把快照正文还原成 LLMResponse（与正常路径同一套解析口径）。"""
        raw = decision.response or {}
        text = (raw.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        data = None
        if schema is not None:
            parsed = DefensiveParser.parse_structured(raw, schema)
            text, data = parsed["text"], parsed["data"]
        served = str(raw.get("model") or fp.model)
        return LLMResponse(
            ok=True, output=text, data=data,
            fingerprint=(decision.record.fp if decision.record else fp.combined_hash),
            trace_id=trace_id, snapshot_ref=decision.result_ref,
            usage=self._normalize_usage(raw),
            served_model=served, cache_hit=False,
        )

    async def complete(self, *,
                       messages: List[Dict[str, Any]],
                       provider: str,
                       trace_id: str,
                       schema: Optional[dict] = None,
                       temperature: float = 0.0,
                       max_tokens: int = 4096,
                       tools: Optional[list] = None,
                       priority: int = Priority.ANALYST,
                       role: str = "") -> LLMResponse:
        """发起调用（无隐式重试）。role 透传给桩后端以生成角色化输出。

        v6.0：enforce_role_routing 开启时先按冻结表解析 provider；显式传入
        的 provider 与决策不一致一律拒绝，绝不"为了省钱"临场改写。
        """
        decision = None
        if self.enforce_role_routing and role:
            try:
                decision = resolve_provider(
                    role,
                    profiles=self.routing_profiles,
                    mapping=self.routing_mapping,
                    models=self.routing_models,
                    available_providers=set(self.providers),
                )
                assert_route_honored(decision, provider)
            except (NonLLMRoleError, RoutingViolationError) as e:
                self.event_log.append(PROVIDER_ROUTING_VIOLATION, {
                    "role": role, "provider": provider,
                    "reason": str(e), "trace_id": trace_id,
                })
                return LLMResponse(ok=False, error=str(e), trace_id=trace_id)

        if provider not in self.providers:
            return LLMResponse(ok=False, error=f"未知 provider: {provider}")
        cfg = self.providers[provider]

        # v6.8：健康门控守卫——provider 暂停则显式拒绝，不 fallback、不空转，
        # 提示用户解决后 resume。写事件留痕。
        if self.health_gate.is_paused(provider):
            reason = self.health_gate.reason(provider)
            self.event_log.append(PROVIDER_CALL_BLOCKED_PAUSED, {
                "provider": provider, "trace_id": trace_id, "role": role,
                "reason": reason,
            })
            return LLMResponse(
                ok=False, trace_id=trace_id,
                error=(f"provider {provider} 已暂停，请检查并解决后恢复"
                       + (f"（原因：{reason}）" if reason else "")),
            )

        # v6.12：模型名优先取画像级覆盖（decision.model），缺省回落 provider
        # 层 pinned_model（cfg.effective_model）。全链路（指纹/血统 key/缓存/
        # 发往 API）统一用它，切换即切新评分段。
        # v6.7 遗留：model 原本只能按 provider 覆盖，画像级覆盖解决了「同
        # provider 不同画像用不同 model」的死穴。
        effective_model = (
            decision.model if decision and decision.model
            else cfg.effective_model()
        )

        # 1) 指纹（调用前只有 provider + 配置期 model；served_model 响应后回填）
        params = {"temperature": temperature, "max_tokens": max_tokens}
        fp = RequestFingerprint.compute(
            provider, effective_model, messages, params, schema)

        # 1.2) Effect 读回（Q80，可选）：仅注入 replay_context 时生效。
        # 命中 → 读回快照还原响应，不重新发请求/计费；RESUME 写 EFFECT_REPLAYED，
        # READ_ONLY 零 append。未命中 → RESUME 继续正常链路（Q75 重做留痕），
        # READ_ONLY 抛 LLMReplayStop 停止，绝不发请求。
        if self.replay_context is not None:
            replayed = self._try_replay(
                fp=fp, provider=provider, effective_model=effective_model,
                trace_id=trace_id, role=role)
            if replayed is not None:
                return replayed

        # 1.5) 桩后端（测试用）：仍走完整审计链路，只是不发 HTTP。
        if self.stub_backend is not None:
            return await self._complete_with_stub(
                messages, provider, trace_id, fp, schema,
                temperature, max_tokens, priority, role, decision,
                served_model=effective_model)

        # 2) 缓存检查（仅 temperature=0 且无 tools）
        # v6.0：缓存条目携带 served_model；服务端版本已变化而缓存还是旧版本
        # 时视为失效，继续真实调用，绝不让"同指纹复用"吞掉版本漂移。
        if self.cache.can_use(temperature, tools):
            cached = self.cache.get(fp.combined_hash)
            known_served = self.model_config_registry.served_model(
                provider, effective_model)
            if cached is not None and (
                not known_served
                or cached.get("served_model", known_served) == known_served
            ):
                self.event_log.append(LLM_CALL_COMPLETED, {
                    "fingerprint": fp.combined_hash,
                    "trace_id": trace_id,
                    "cache_hit": True,
                    "provider": provider,
                    "served_model": cached.get("served_model", ""),
                })
                return LLMResponse(
                    ok=True, output=cached.get("text", ""),
                    data=cached.get("data"), fingerprint=fp.combined_hash,
                    trace_id=trace_id, cache_hit=True,
                    usage=cached.get("usage"),
                    served_model=cached.get("served_model", ""),
                )

        # 3) 熔断 + 限流。熔断时拒绝切换 provider，候选挂起。
        try:
            self.circuit_breaker.ensure_closed(provider)
        except Exception as e:
            reject_fallback(
                self.event_log, provider=provider, role=role,
                trace_id=trace_id, reason=f"circuit open: {e}")
            return LLMResponse(
                ok=False, error=f"circuit open: {e}", trace_id=trace_id)
        await self.rate_limiter.acquire(
            provider, cfg.rpm, cfg.max_concurrency, priority)
        try:
            # 4) 预算守卫
            budget = await self.budget_guard.ensure_budget(messages, max_tokens)
            if budget.compacted:
                self.event_log.append(CONTEXT_COMPACTED, {
                    "fingerprint": fp.combined_hash,
                    "original_hash": budget.original_hash,
                    "compacted_hash": budget.compacted_hash,
                })

            # 4.5) 金额闸门（Q96 接受评审 A1）：真实 HTTP 前必须过每日预算 check。
            # CostTracker.check 超限时自己写 COST_BUDGET_EXCEEDED 并抛
            # CostBudgetExceeded——显式拒发、不降级、不切 provider。这里用
            # 上下文守卫后的 messages 估输入 token + max_tokens 作保守预估；
            # 调用成功后 8.5 用真实 usage record（只记观测，不回冲闸门）。
            # 桩后端在 1.5 已返回，READ_ONLY 命中在 1.2 已返回，均不计费。
            self.cost_tracker.check(
                provider, self.budget_guard.estimate_tokens(budget.messages),
                max_tokens, trace_id=trace_id)

            # 5) 快照请求
            # v6.12/Q134：把生效模型名显式传入 payload，使「指纹 / 血统 /
            # 发往 API」严格同一字符串。此前 adapter 只读 cfg.effective_model()
            # （provider 层），导致画像级 REASONING_MODEL 等在真机上被忽略。
            payload = {
                "model": effective_model,
                "messages": budget.messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "json_mode": schema is not None,
                "tools": tools,
            }
            req_ref = self.snapshot_store.put_request(
                fp.combined_hash, payload)

            # 6) 发请求（同 provider 瞬态重试，见 _call_with_retry）
            self.event_log.append(LLM_CALL_INITIATED, {
                "fingerprint": fp.combined_hash,
                "trace_id": trace_id,
                "provider": provider,
            })
            raw = await self._call_with_retry(
                provider, payload, trace_id, req_ref, role)
            if raw is None:
                # 重试耗尽或语义错误：已留痕，候选挂起，不切换 provider。
                self.circuit_breaker.record_failure(provider, RuntimeError(
                    "exhausted retries or non-transient error"))
                reject_fallback(
                    self.event_log, provider=provider, role=role,
                    trace_id=trace_id, reason="call failed after retries")
                return LLMResponse(
                    ok=False, fingerprint=fp.combined_hash,
                    trace_id=trace_id, snapshot_ref=req_ref,
                    error="call failed after retries",
                )

            # 7) 服务端实际版本 → effective 指纹 + 模型血统段
            served = str(raw.get("model") or effective_model)
            fp_eff = fp.for_served_model(served)
            anchor = self.model_config_registry.observe(
                provider, effective_model, served,
                event_log=self.event_log, trace_id=trace_id,
                fingerprint=fp_eff.combined_hash)
            if decision is not None:
                decision = decision.with_served_model(served)

            # 8) 快照响应 + 用量归一化
            resp_ref = self.snapshot_store.put_response(
                fp_eff.combined_hash, raw)
            usage = self._normalize_usage(raw)
            completed_payload = self._attach_effect_meta({
                "fingerprint": fp_eff.combined_hash,
                "request_fingerprint": fp.combined_hash,
                "trace_id": trace_id,
                "req_ref": req_ref,
                "resp_ref": resp_ref,
                "usage": usage,
                "cache_hit": False,
                "provider": provider,
                "served_model": served,
                "eval_anchor": anchor or self.model_config_registry.eval_anchor(
                    provider, effective_model),
                "routing": decision.to_dict() if decision else None,
                **({"model_config_changed": True} if anchor else {}),
            }, request_fp=fp.combined_hash, provider=provider,
                effective_model=effective_model, resp_ref=resp_ref)
            self.event_log.append(
                LLM_CALL_COMPLETED, completed_payload,
                scope={"run_id": self.replay_context.run_id}
                if self.replay_context else None)
            self.circuit_breaker.record_success(provider)

            # 8.5) 成本记录（观测 + 每日预算熔断，不进指纹/N 口径/评分分段）
            self.cost_tracker.record(
                provider, usage["input_tokens"], usage["output_tokens"])

            # 8) 防御性解析 + 本地校验（parse_structured 内含严格校验）
            text = raw["choices"][0]["message"].get("content") or ""
            data = None
            if schema is not None:
                parsed = DefensiveParser.parse_structured(raw, schema)
                text = parsed["text"]
                data = parsed["data"]

            # 10) 写缓存（仅 temperature=0 且无 tools）
            if self.cache.can_use(temperature, tools):
                self.cache.put(fp.combined_hash,
                               {"text": text, "data": data, "usage": usage,
                                "served_model": served})

            return LLMResponse(
                ok=True, output=text, data=data,
                fingerprint=fp_eff.combined_hash, trace_id=trace_id,
                snapshot_ref=resp_ref, usage=usage,
                served_model=served,
                eval_anchor=anchor or self.model_config_registry.eval_anchor(
                    provider, effective_model),
            )
        finally:
            self.rate_limiter.release(provider)

    def complete_sync(self, *,
                      messages: List[Dict[str, Any]],
                      provider: Optional[str] = None,
                      trace_id: str = "",
                      schema: Optional[dict] = None,
                      temperature: float = 0.0,
                      max_tokens: int = 4096,
                      tools: Optional[list] = None,
                      priority: int = Priority.ANALYST,
                      role: str = "") -> LLMResponse:
        """同步门面：驱动同一个 async complete()，供同步调用链使用。

        注意：不要在已运行的事件循环内调用（会抛 RuntimeError）。
        L1/L2/L7 均为同步代码，符合约束。
        """
        # v6.0：provider 由冻结角色表在内核解析；Agent 不得自行传 provider。
        if provider is None and self.enforce_role_routing and role:
            decision = resolve_provider(
                role,
                profiles=self.routing_profiles,
                mapping=self.routing_mapping,
                models=self.routing_models,
                available_providers=set(self.providers),
            )
            provider = decision.provider
        else:
            provider = provider or self.default_provider
        trace_id = trace_id or f"sync-{id(self)}"
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.complete(
                messages=messages, provider=provider, trace_id=trace_id,
                schema=schema, temperature=temperature,
                max_tokens=max_tokens, tools=tools, priority=priority,
                role=role,
            ))
        raise RuntimeError(
            "complete_sync 不能在已运行的事件循环内调用，请使用 await complete()"
        )

    @property
    def default_provider(self) -> str:
        """默认 provider：构造时锁定（工厂已解析 env），否则读 env 再回退。"""
        if self._default_provider in self.providers:
            return self._default_provider
        env = os.environ.get("LLM_PROVIDER", "")
        if env in self.providers:
            return env
        return next(iter(self.providers))

    async def probe_serve_names(self, provider: str) -> Dict[str, str]:
        """滚动别名治理：拉 /models 并对账大版本 name（v6.13）。

        只对 rolling_alias=True 的 provider 有意义；固定 id（如 gpt-4o-日期版）
        不需治理，直接返回空。本方法不进 complete() 热路径，由冷启动 /
        ProviderHealthGate 显式调用，避免每次调用都多一次 /models HTTP。

        返回 {requested_model: serve_name}，并对账结果写入 model_config_changed
        （大版本漂移时切段）。/models 失败或返回空时静默返回空（不伪造漂移）。
        """
        cfg = self.providers.get(provider)
        if cfg is None or not cfg.rolling_alias:
            return {}
        try:
            models = await self._adapters[provider].list_models(
                self._get_http())
        except Exception:
            return {}
        if not models:
            return {}
        # 只对当前生效的模型名（pinned 或 env 覆盖）对账
        effective = cfg.effective_model()
        serve_name = models.get(effective)
        if not serve_name:
            # 别名 id 不在 /models 返回里（可能用版本化名），尝试模糊匹配
            serve_name = models.get(effective, "")
        if serve_name:
            self.model_config_registry.observe_serve_name(
                provider, effective, serve_name,
                event_log=self.event_log, trace_id=f"probe-{int(time.time())}")
        return {effective: serve_name}

    def probe_serve_names_sync(self, provider: str) -> Dict[str, str]:
        """同步门面：驱动 probe_serve_names（供同步调用链/冷启动使用）。"""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.probe_serve_names(provider))
        raise RuntimeError(
            "probe_serve_names_sync 不能在已运行的事件循环内调用")

    def reconcile_rolling_aliases_sync(self) -> Dict[str, Dict[str, str]]:
        """冷启动入口：对每个 rolling_alias=True 的 provider 做 /models name
        对账（v6.13 → 生产接线，第 3 批）。

        此前 probe_serve_names 只有测试在调，滚动别名换脑治理在生产链路悬空：
        冷启动时不拉一次 /models，就永远探测不到大版本漂移，直到评分序列在
        无解释的情况下跳变。本方法把「滚动别名换脑能触发切段」变成冷启动的
        显式动作——漂移即由 observe_serve_name 写 model_config_changed + 切段。

        语义约束（与 probe_serve_names 一致）：
        - 固定 id provider（rolling_alias=False）跳过，不发 HTTP；
        - /models 失败或返回空时静默跳过，不伪造漂移；
        - 单个 provider 异常不阻断其余 provider 的对账。

        返回 {provider: {requested_model: serve_name}}，供冷启动日志/留痕。
        """
        results: Dict[str, Dict[str, str]] = {}
        for name, cfg in self.providers.items():
            if not cfg.rolling_alias:
                continue
            try:
                r = self.probe_serve_names_sync(name)
            except Exception:
                # 对账失败不阻断冷启动（探活另有 probe_all_async 兜底）。
                r = {}
            if r:
                results[name] = r
        return results

    async def _call_with_retry(self, provider, payload, trace_id, req_ref,
                               role):
        """同 provider 显式重试（v6.6：把既有 RetryPolicy 接入内核）。

        复用 core.llm.retry_policy.RetryPolicy 的语义：仅 429/5xx/超时/连接
        错误重试，4xx（鉴权/参数/schema）永不重试；指数退避 + 抖动；每次
        重试写 llm_call_retried 事件留痕。绝不静默切换 provider。
        """
        attempt_index = 0
        while True:
            try:
                return await self._adapters[provider].chat(
                    payload, self._get_http())
            except Exception as e:
                decision = self.retry_policy.decide(attempt_index, e)
                if not decision.should_retry:
                    self.event_log.append(LLM_CALL_FAILED, {
                        "trace_id": trace_id,
                        "error": type(e).__name__,
                        "detail": str(e)[:300],
                        "req_ref": req_ref,
                        "provider": provider,
                        "role": role,
                        "attempt": attempt_index + 1,
                        "reason": decision.reason,
                    })
                    return None
                self.event_log.append(LLM_CALL_RETRIED, {
                    "trace_id": trace_id,
                    "provider": provider,
                    "role": role,
                    "error": type(e).__name__,
                    "attempt_index": decision.attempt_index,
                    "delay_s": decision.delay_s,
                    "reason": decision.reason,
                    "req_ref": req_ref,
                })
                attempt_index = decision.attempt_index
                await asyncio.sleep(decision.delay_s)

    async def _complete_with_stub(self, messages, provider, trace_id, fp,
                                  schema, temperature, max_tokens,
                                  priority, role="", decision=None,
                                  served_model="") -> LLMResponse:
        """桩后端路径：复用同一套指纹/事件/快照，但不发 HTTP。"""
        prompt = "\n".join(str(m.get("content", "")) for m in messages)
        served = str(served_model or fp.model)
        fp_eff = fp.for_served_model(served)
        if decision is not None:
            decision = decision.with_served_model(served)
        self.event_log.append(LLM_CALL_INITIATED, {
            "fingerprint": fp.combined_hash,
            "trace_id": trace_id,
            "provider": provider,
            "stub": True,
            "role": role,
        })
        try:
            record = self.stub_backend.complete(
                prompt, role=role or "audited_stub", temperature=temperature,
                max_tokens=max_tokens)
            output = record.output
        except Exception as e:
            self.event_log.append(LLM_CALL_FAILED, {
                "fingerprint": fp.combined_hash,
                "trace_id": trace_id,
                "error": f"{type(e).__name__}: {e}",
                "stub": True,
            })
            return LLMResponse(ok=False, fingerprint=fp.combined_hash,
                               trace_id=trace_id, error=str(e))

        raw = {"choices": [{"message": {"content": output}}],
               "usage": {}, "model": served}
        req_ref = self.snapshot_store.put_request(
            fp.combined_hash, {"messages": messages, "stub": True})
        resp_ref = self.snapshot_store.put_response(fp_eff.combined_hash, raw)
        usage = self._normalize_usage(raw)
        data = None
        if schema is not None:
            parsed = DefensiveParser.parse_structured(raw, schema)
            output, data = parsed["text"], parsed["data"]
        anchor = self.model_config_registry.observe(
            provider, fp.model, served,
            event_log=self.event_log, trace_id=trace_id,
            fingerprint=fp_eff.combined_hash)
        completed_payload = self._attach_effect_meta({
            "fingerprint": fp_eff.combined_hash,
            "request_fingerprint": fp.combined_hash,
            "trace_id": trace_id,
            "req_ref": req_ref,
            "resp_ref": resp_ref,
            "usage": usage,
            "cache_hit": False,
            "stub": True,
            "provider": provider,
            "role": role,
            "served_model": served,
            "eval_anchor": anchor or self.model_config_registry.eval_anchor(
                provider, fp.model),
            "routing": decision.to_dict() if decision else None,
            **({"model_config_changed": True} if anchor else {}),
        }, request_fp=fp.combined_hash, provider=provider,
            effective_model=fp.model, resp_ref=resp_ref)
        self.event_log.append(
            LLM_CALL_COMPLETED, completed_payload,
            scope={"run_id": self.replay_context.run_id}
            if self.replay_context else None)
        return LLMResponse(
            ok=True, output=output, data=data,
            fingerprint=fp_eff.combined_hash, trace_id=trace_id,
            snapshot_ref=resp_ref, usage=usage,
            served_model=served,
            eval_anchor=anchor or self.model_config_registry.eval_anchor(
                provider, fp.model),
        )

    @staticmethod
    def _normalize_usage(raw: dict) -> Dict[str, int]:
        """归一化 usage 字段（三家字段名可能不同）。"""
        usage = raw.get("usage", {}) or {}
        return {
            "input_tokens": int(usage.get("prompt_tokens", 0)),
            "output_tokens": int(usage.get("completion_tokens", 0)),
            "total_tokens": int(usage.get("total_tokens", 0)),
        }


def _detect_real_deps_ready(providers: "FrozenSet[str]") -> bool:
    """自动检测真机依赖就绪：httpx 可导入 + 每个声明 provider 有 key。

    只在调用方未显式传 ``real_deps_ready`` 时使用；显式传入用于测试与
    部署方自证（避免把"检测不到"误判为就绪）。
    """
    import importlib.util
    if importlib.util.find_spec("httpx") is None:
        return False
    for p in providers:
        try:
            get_api_key(p)
        except Exception:
            return False
    return True


def create_llm_client(provider: Optional[str] = None,
                      *,
                      event_log: SqliteEventLog,
                      enforce_role_routing: bool = True,
                      mode: "Optional[RuntimeMode]" = None,
                      real_deps_ready: Optional[bool] = None,
                      **kwargs) -> AuditedLLMClient:
    """构造统一审计客户端（取代旧的按厂商选路工厂）。

    v6.0：工厂默认开启冻结角色路由（enforce_role_routing=True），因为工厂
    是生产入口；需要旧行为的测试可显式传 enforce_role_routing=False。
    provider 参数只设置 default_provider（无 role 时的兜底），不再覆盖角色路由。

    v2 阶段 3：显式双态门控。传 ``mode`` 时先做模式一致性校验（STUB 必须
    有 stub_backend、REAL 必须无桩且依赖就绪），不一致抛 ModeViolationError；
    通过后写 ``run_mode_entered`` 事件。不传 ``mode`` 时保持旧行为（隐式），
    仅为向后兼容；新代码应显式声明模式，禁止静默混用桩/真机世界。
    """
    if provider is None:
        provider = os.environ.get("LLM_PROVIDER") or None
    if provider is not None:
        get_provider_config(provider)  # 未知 provider 显式报错

    if mode is not None:
        from qops.runmode import (
            assert_mode_consistent, enter_mode,
        )
        has_stub = kwargs.get("stub_backend") is not None
        ready = (
            _detect_real_deps_ready(mode.providers)
            if real_deps_ready is None else real_deps_ready
        )
        assert_mode_consistent(mode, has_stub_backend=has_stub,
                               real_deps_ready=ready)
        active_log = event_log
        enter_mode(mode, active_log)

    return AuditedLLMClient(
        event_log=event_log, default_provider=provider,
        enforce_role_routing=enforce_role_routing, **kwargs)
