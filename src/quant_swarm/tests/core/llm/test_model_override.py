"""模型名 .env 覆盖机制测试（v6.7）。

覆盖：
1. 未设置 model_env 时 effective_model 回落 pinned_model
2. 设置 model_env 后 effective_model 返回覆盖值
3. 空白/仅空格的覆盖值被忽略，回落 pinned_model
4. 覆盖后的模型名进入请求指纹（切换模型 → 指纹变化）
5. 覆盖后的模型名进入血统 key（切换模型 → 自动切新评分段）
6. 覆盖后的模型名进入发往 API 的 body（经桩后端 served_model 校验）
"""
import os
from unittest.mock import patch

import pytest

from quant_swarm.core.llm import (
    ProviderConfig, Capabilities, get_provider_config, RequestFingerprint,
    AuditedLLMClient,
)
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.llm.snapshot_store import SnapshotStore


def _mk_cfg(**kw) -> ProviderConfig:
    base = dict(
        name="deepseek", base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY", model_alias="ds-main",
        pinned_model="deepseek-chat", capabilities=Capabilities(),
    )
    base.update(kw)
    return ProviderConfig(**base)


def test_effective_model_falls_back_to_pinned():
    with patch.dict(os.environ, {}, clear=True):
        cfg = _mk_cfg(model_env="DEEPSEEK_MODEL")
    assert cfg.effective_model() == "deepseek-chat"


def test_effective_model_uses_env_override():
    with patch.dict(os.environ, {"DEEPSEEK_MODEL": "deepseek-reasoner"},
                    clear=True):
        cfg = _mk_cfg(model_env="DEEPSEEK_MODEL")
        assert cfg.effective_model() == "deepseek-reasoner"


def test_effective_model_ignores_blank_override():
    with patch.dict(os.environ, {"DEEPSEEK_MODEL": "   "}, clear=True):
        cfg = _mk_cfg(model_env="DEEPSEEK_MODEL")
    assert cfg.effective_model() == "deepseek-chat"


def test_effective_model_without_env_key():
    with patch.dict(os.environ, {"DEEPSEEK_MODEL": "deepseek-reasoner"},
                    clear=True):
        cfg = _mk_cfg(model_env="")  # 未声明 model_env 的 provider
    assert cfg.effective_model() == "deepseek-chat"


def test_provider_configs_declare_model_env():
    for name in ("openai", "deepseek", "qwen"):
        cfg = get_provider_config(name)
        assert cfg.model_env, f"{name} 应声明 model_env"


def test_override_changes_fingerprint():
    # 覆盖前后同一 prompt/参数，指纹必须不同（模型名进指纹）。
    messages = [{"role": "user", "content": "hi"}]
    params = {"temperature": 0.0, "max_tokens": 128}
    fp_default = RequestFingerprint.compute(
        "deepseek", "deepseek-chat", messages, params)
    fp_override = RequestFingerprint.compute(
        "deepseek", "deepseek-reasoner", messages, params)
    assert fp_default.combined_hash != fp_override.combined_hash


def test_override_switches_lineage_segment():
    # 覆盖后 requested_model 变化 → eval_anchor 天然含新模型名 → 自动切新评分段。
    # 注意：换模型名是显式换脑，不是"服务端静默升级"，故不写 model_config_changed；
    # 但 eval_anchor 里的 @requested_model@ 已不同，评分序列自动按新段切分。
    from quant_swarm.core.llm.model_lineage import ModelConfigRegistry
    registry = ModelConfigRegistry()
    registry.observe("deepseek", "deepseek-chat", "deepseek-chat")
    anchor_old = registry.eval_anchor("deepseek", "deepseek-chat")
    anchor_new = registry.eval_anchor("deepseek", "deepseek-reasoner")
    assert anchor_old != anchor_new
    assert "@deepseek-chat@" in anchor_old
    assert "@deepseek-reasoner@" in anchor_new


def test_override_reaches_stub_served_model(tmp_path):
    # 端到端：桩后端路径下，覆盖后的模型名应作为 served_model 落到响应。
    class _Stub:
        def complete(self, prompt, role="stub", temperature=0.7, **kw):
            from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord
            return LLMCallRecord(
                agent_role=role, model="stub", temperature=temperature,
                prompt=prompt, output="ok", tokens_in=1, tokens_out=1, seed=1)

    with patch.dict(os.environ, {"DEEPSEEK_MODEL": "deepseek-reasoner"},
                    clear=True):
        client = AuditedLLMClient(
            event_log=SqliteEventLog(str(tmp_path / "events.jsonl")),
            snapshot_store=SnapshotStore(str(tmp_path / "snapshots")),
            stub_backend=_Stub(),
        )
        resp = client.complete_sync(
            messages=[{"role": "user", "content": "hi"}],
            provider="deepseek", trace_id="t-override",
        )
    assert resp.ok
    assert resp.served_model == "deepseek-reasoner"
