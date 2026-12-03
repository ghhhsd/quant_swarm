"""角色 → provider 冻结路由表（v6.0）。

设计纪律（来自 provider 评审的最终结论）：

1. **只有 LLM_AGENT 角色才有 provider**。裁判 / 确定性 / 骨架角色没有
   provider 概念，任何试图给它们配 provider 的调用直接拒绝——判分标准
   不容二主，可枚举判据本就不该走 LLM。
2. **路由表是冻结件**：部署期确定，不在运行时按负载 / 成本临场调度。
   表本身有哈希，任务快照记录"这一跳由谁判的"，重放时逐位一致。
3. **异构有上限**：debate 正反方用不同 provider 制造去相关是唯一值得
   主动切的理由，但异构度必须设上限并进表哈希，防止"多接几家显得专业"。
4. **查表只在内核发生**：Agent 不得自行传 provider 覆盖路由结果。

未知角色按 reasoning 画像处理（保守，不静默降级到便宜档）。

v6.12 二元定制：画像 = provider + model。用户可经 .env 分别为每个画像
定义 provider 与 model 两个字段（如 REASONING_PROVIDER + REASONING_MODEL），
合起来构成该画像的「脑子」；model 缺省回落该 provider 的 pinned_model。
两者都进 routing_table_hash，任一变化即切新评分段。
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Set

from quant_swarm.core.role_taxonomy import RoleClass, role_class

# 角色 → 能力画像（冻结件的一部分）
ROLE_PROFILE: Dict[str, str] = {
    # 强开放式推理：跨期评分序列必须在同一 provider+版本上才可比
    "narrator": "reasoning",
    "analyst_technical": "reasoning",
    "analyst_fundamental": "reasoning",
    "debate_bull": "reasoning",
    "codegen": "reasoning",
    "planner": "reasoning",
    "quarterly_reflector": "reasoning",
    "nightly_attributor": "reasoning",
    # 与正方异构：唯一"为收益而切"的正当理由（去相关）
    "debate_bear": "diverse",
    # 高频弱推理、不进语义统计门：降级无统计代价
    "proxy_screen": "cheap",
    "format_normalizer": "cheap",
    "schema_completer": "cheap",
}

# 画像 → provider（冻结件的一部分；部署时可整体注入覆盖）
PROFILE_PROVIDER: Dict[str, str] = {
    "reasoning": "deepseek",
    "diverse": "openai",
    "cheap": "qwen",
}

# 画像 → 覆盖它的环境变量名（v6.10：部署期显式切换，非运行时调度）。
# 只暴露「画像 → provider」这一层；「角色 → 画像」属方法论，仍冻结。
PROFILE_PROVIDER_ENV: Dict[str, str] = {
    "reasoning": "REASONING_PROVIDER",
    "diverse": "DIVERSE_PROVIDER",
    "cheap": "CHEAP_PROVIDER",
}

# 画像 → 覆盖它的模型名环境变量（v6.12 二元定制：画像 = provider + model）。
# 缺省（未设置）时回落该画像所选 provider 的 pinned_model（provider 层兜底）。
# 这解决 v6.7 的死穴：model 原来只能按 provider 覆盖，无法表达「同 provider
# 不同画像用不同 model」（如 reasoning 用 deepseek-reasoner、cheap 用
# deepseek-chat 省钱）。
PROFILE_MODEL_ENV: Dict[str, str] = {
    "reasoning": "REASONING_MODEL",
    "diverse": "DIVERSE_MODEL",
    "cheap": "CHEAP_MODEL",
}

# 异构度上限：路由表实际用到的 distinct provider 数不得超过此值
HETEROGENEITY_LIMIT = 3

# 未知角色保守默认（不静默降级）
DEFAULT_PROFILE = "reasoning"


class NonLLMRoleError(ValueError):
    """裁判 / 确定性 / 骨架角色试图走 LLM provider。"""


class RoutingViolationError(ValueError):
    """显式 provider 与冻结路由决策不一致，或画像无对应 provider。"""


class HeterogeneityLimitError(ValueError):
    """路由表异构度超限，或表内出现非 LLM 角色。"""


@dataclass(frozen=True)
class RoutingDecision:
    """一次确定的路由决策（可进任务快照、可逐位重放）。"""

    role: str
    role_profile: str
    provider: str
    table_hash: str
    model: str = ""            # 画像级模型覆盖（v6.12）；空串 = 缺省，交 provider 层兜底
    served_model: str = ""     # 响应后回填的服务端实际版本

    def to_dict(self) -> Dict[str, Any]:
        return {
            "role": self.role,
            "role_profile": self.role_profile,
            "provider": self.provider,
            "table_hash": self.table_hash,
            "model": self.model,
            "served_model": self.served_model,
        }

    def with_served_model(self, served_model: str) -> "RoutingDecision":
        return RoutingDecision(
            role=self.role, role_profile=self.role_profile,
            provider=self.provider, table_hash=self.table_hash,
            model=self.model, served_model=str(served_model or ""),
        )


def _canonical_json(obj: Any) -> str:
    def norm(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: norm(v) for k, v in sorted(x.items())}
        if isinstance(x, (list, tuple)):
            return [norm(v) for v in x]
        return x
    return json.dumps(norm(obj), sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))


def effective_profile_mapping(
    mapping: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """解析生效的「画像 → provider」映射（v6.10）。

    优先级：显式传入的 mapping（部署期整体注入，不叠加 .env）> .env 覆盖
    （REASONING_PROVIDER / DIVERSE_PROVIDER / CHEAP_PROVIDER）> 冻结的
    PROFILE_PROVIDER。

    语义（折中方案的落地）：
    - 「画像 → provider」可由用户经 .env 定义，属**部署期显式切换**；
    - 「角色 → 画像」仍写死（方法论层，不让用户动）；
    - 覆盖值会进入 routing_table_hash → 进任务快照 → 切换即切新评分段，
      绝不让旧 provider 评分与新 provider 评分混在同段比较。
    """
    if mapping is not None:
        # 显式注入 = 部署期最终决定，不再叠加运行时 .env（避免二次覆盖）。
        return dict(mapping)
    m = dict(PROFILE_PROVIDER)
    for profile, env_key in PROFILE_PROVIDER_ENV.items():
        override = os.environ.get(env_key, "").strip()
        if override:
            m[profile] = override
    return m


def effective_profile_model(
    models: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """解析生效的「画像 → model」映射（v6.12 二元定制）。

    优先级：显式传入的 models（部署期整体注入，不叠加 .env）> .env 覆盖
    （REASONING_MODEL / DIVERSE_MODEL / CHEAP_MODEL）> 空（缺省，由该画像
    所选 provider 的 pinned_model 兜底，见 audited_client）。

    返回的字典里，未覆盖的画像**不出现**（而非出现空串），便于调用方用
    `.get(profile, "")` 表达「缺省」。这与 effective_profile_mapping 的
    「只叠加覆盖、保留冻结底」语义一致。
    """
    if models is not None:
        return {k: v for k, v in models.items() if v}
    out: Dict[str, str] = {}
    for profile, env_key in PROFILE_MODEL_ENV.items():
        override = os.environ.get(env_key, "").strip()
        if override:
            out[profile] = override
    return out


def routing_table_hash(
    profiles: Optional[Mapping[str, str]] = None,
    mapping: Optional[Mapping[str, str]] = None,
    models: Optional[Mapping[str, str]] = None,
    limit: Optional[int] = None,
) -> str:
    """冻结路由表的哈希；任何字段变化都必须产生新哈希。

    v6.12：画像级 model 也进哈希——换 model 即切段（与换 provider 同权），
    保证「同 provider 不同画像不同 model」的变更也能被可重算地捕获。
    """
    p = dict(ROLE_PROFILE if profiles is None else profiles)
    m = effective_profile_mapping(mapping)
    md = effective_profile_model(models)
    lim = HETEROGENEITY_LIMIT if limit is None else limit
    return hashlib.sha256(_canonical_json({
        "roles": p, "profiles": m, "models": md, "heterogeneity_limit": lim,
    }).encode()).hexdigest()


def validate_routing_table(
    profiles: Optional[Mapping[str, str]] = None,
    mapping: Optional[Mapping[str, str]] = None,
    limit: Optional[int] = None,
    available_providers: Optional[Set[str]] = None,
) -> None:
    """启动期硬断言：裁判不入表 / provider 已声明 / 异构度不超限。"""
    p = dict(ROLE_PROFILE if profiles is None else profiles)
    m = effective_profile_mapping(mapping)
    lim = HETEROGENEITY_LIMIT if limit is None else limit

    for role in p:
        if role_class(role) != RoleClass.LLM_AGENT:
            raise HeterogeneityLimitError(
                f"非 LLM 角色 {role}（{role_class(role).value}）不得进入路由表")

    used = {m[profile] for profile in p.values() if profile in m}
    if available_providers is not None:
        missing = used - set(available_providers)
        if missing:
            raise RoutingViolationError(
                f"路由表引用了未配置的 provider: {sorted(missing)}")
    if len(used) > lim:
        raise HeterogeneityLimitError(
            f"路由表异构度 {len(used)} 超过上限 {lim}: {sorted(used)}")


def resolve_provider(
    role: str,
    *,
    profiles: Optional[Mapping[str, str]] = None,
    mapping: Optional[Mapping[str, str]] = None,
    models: Optional[Mapping[str, str]] = None,
    limit: Optional[int] = None,
    available_providers: Optional[Set[str]] = None,
) -> RoutingDecision:
    """按角色查冻结路由表。

    裁判 / 确定性 / 骨架角色直接抛错——它们没有 provider，不能 fallback，
    也不能"为了省钱"临时借一个 provider 判定。

    v6.12：决策附带画像级 model（`decision.model`）。缺省（未配置画像级
    model）时为空串，由调用方（audited_client）回落该 provider 的
    pinned_model 兜底。
    """
    rc = role_class(role)
    if rc != RoleClass.LLM_AGENT:
        raise NonLLMRoleError(
            f"角色 {role}（{rc.value}）不使用 LLM，禁止 provider 调用")

    p = dict(ROLE_PROFILE if profiles is None else profiles)
    m = effective_profile_mapping(mapping)
    validate_routing_table(p, m, limit, available_providers)

    profile = p.get(role, DEFAULT_PROFILE)
    provider = m.get(profile)
    if provider is None:
        raise RoutingViolationError(
            f"角色 {role} 的画像 {profile} 无对应 provider")
    md = effective_profile_model(models)
    model = md.get(profile, "")
    return RoutingDecision(
        role=role, role_profile=profile, provider=provider,
        table_hash=routing_table_hash(p, m, md, limit),
        model=model,
    )


def assert_route_honored(decision: RoutingDecision, used_provider: str) -> None:
    """硬断言：实际使用的 provider 必须与冻结决策逐位一致。"""
    if used_provider != decision.provider:
        raise RoutingViolationError(
            f"角色 {decision.role} 路由被改写：冻结 {decision.provider}，"
            f"实际 {used_provider}（禁止静默 fallback / 临场调度）")


__all__ = [
    "ROLE_PROFILE", "PROFILE_PROVIDER", "PROFILE_PROVIDER_ENV",
    "PROFILE_MODEL_ENV",
    "HETEROGENEITY_LIMIT",
    "DEFAULT_PROFILE", "RoutingDecision", "NonLLMRoleError",
    "RoutingViolationError", "HeterogeneityLimitError",
    "routing_table_hash", "effective_profile_mapping",
    "effective_profile_model",
    "validate_routing_table", "resolve_provider",
    "assert_route_honored",
]
