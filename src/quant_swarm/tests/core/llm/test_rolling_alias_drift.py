"""滚动别名漂移治理测试（v6.13 方案 C）。

背景：DeepSeek 的 ``deepseek-flash`` 是滚动别名——请求名不变，底层模型随
官方升级静默变化（V4-Flash → V4.1-Flash → V4.1-Flash-1017），且响应里的
``served_model`` 也原样返回别名，导致现有的 ``ModelConfigRegistry.observe``
（靠 served_model 变化探测换脑）完全失效。

方案 C：新增「服务端 /models 的 name 字段对账」作为更强的信号源。name 是
大版本号（如 "DeepSeek-V4.1-Flash"），能探测大版本漂移；检查点级（1017）
漂移任何 API 都测不到，接受其发生在同段内、由裁判层兜底。

契约：
1. ProviderConfig 新增 rolling_alias 标记，标识「模型名是滚动别名，需走
   name 对账治理」的 provider。
2. ModelConfigRegistry 新增 observe_serve_name()：以 (provider,
   requested_model, serve_name) 为 key，name 变化即写 model_config_changed
   + 段号 +1 + 派生新 eval_anchor（source="serve_name"）。
3. name 不变 → 不写变更事件、不切段（负向对照）。
4. 已知盲区：检查点级漂移（name 也不变）探测不到——用测试显式固化这个
   边界，防止未来误以为「name 对账能兜住一切」。
"""
from __future__ import annotations

import pytest

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.llm.config import Capabilities, ProviderConfig
from quant_swarm.core.llm.model_lineage import ModelConfigRegistry


MODEL_CONFIG_CHANGED = "model_config_changed"


def _log(tmp_path) -> EventLog:
    return SqliteEventLog(":memory:" if tmp_path is None
                    else str(tmp_path / "events.jsonl"))


def test_provider_config_has_rolling_alias_flag():
    """ProviderConfig 能声明某模型名是滚动别名（默认 False = 固定 id）。"""
    fixed = ProviderConfig(
        name="openai", base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY", model_alias="gpt-main",
        pinned_model="gpt-4o-2024-11-20", capabilities=Capabilities(),
    )
    assert fixed.rolling_alias is False

    rolling = ProviderConfig(
        name="deepseek", base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY", model_alias="ds-main",
        pinned_model="deepseek-flash", capabilities=Capabilities(),
        rolling_alias=True,
    )
    assert rolling.rolling_alias is True


def test_observe_serve_name_changes_segment_on_major_drift(tmp_path):
    """大版本漂移（name 变化）→ 写 model_config_changed + 切段 + 新 anchor。"""
    log = _log(tmp_path)
    reg = ModelConfigRegistry()

    # 首次观测：冷启动，不写变更事件
    a1 = reg.observe_serve_name(
        "deepseek", "deepseek-flash", "DeepSeek-V4.1-Flash",
        event_log=log, trace_id="t1")
    assert a1 is None

    # 大版本漂移：V4.1 → V4.2（厂商升级）
    a2 = reg.observe_serve_name(
        "deepseek", "deepseek-flash", "DeepSeek-V4.2-Flash",
        event_log=log, trace_id="t2")
    assert a2 is not None
    assert "seg2" in a2
    assert "DeepSeek-V4.2-Flash" in a2

    changes = [e for e in log.events
               if e.event_type == MODEL_CONFIG_CHANGED]
    assert len(changes) == 1
    p = changes[0].payload
    assert p["source"] == "serve_name"
    assert p["previous_serve_name"] == "DeepSeek-V4.1-Flash"
    assert p["serve_name"] == "DeepSeek-V4.2-Flash"
    assert p["segment"] == 2


def test_observe_serve_name_no_change_no_segment(tmp_path):
    """name 不变 → 不写变更事件、不切段（负向对照）。"""
    log = _log(tmp_path)
    reg = ModelConfigRegistry()

    reg.observe_serve_name(
        "deepseek", "deepseek-flash", "DeepSeek-V4.1-Flash",
        event_log=log, trace_id="t1")
    a = reg.observe_serve_name(
        "deepseek", "deepseek-flash", "DeepSeek-V4.1-Flash",
        event_log=log, trace_id="t2")

    assert a is None
    changes = [e for e in log.events
               if e.event_type == MODEL_CONFIG_CHANGED]
    assert changes == []


def test_serve_name_and_served_model_are_independent_signals(tmp_path):
    """serve_name 对账独立于 served_model 对账，各自切段互不干扰。

    关键场景：响应里的 served_model 一直是别名（不变），但 /models 的 name
    变了——只有 serve_name 对账能抓住这次漂移。
    """
    log = _log(tmp_path)
    reg = ModelConfigRegistry()

    # served_model 一直返回别名，永远不变 → observe() 永远不切段
    reg.observe("deepseek", "deepseek-flash", "deepseek-flash",
                event_log=log, trace_id="t0")
    reg.observe("deepseek", "deepseek-flash", "deepseek-flash",
                event_log=log, trace_id="t1")

    # 但 name 对账能抓住大版本漂移
    reg.observe_serve_name(
        "deepseek", "deepseek-flash", "DeepSeek-V4.1-Flash",
        event_log=log, trace_id="t2")
    a = reg.observe_serve_name(
        "deepseek", "deepseek-flash", "DeepSeek-V4.2-Flash",
        event_log=log, trace_id="t3")

    assert a is not None
    # 只有 serve_name 触发的变更事件（source 区分）
    changes = [e for e in log.events
               if e.event_type == MODEL_CONFIG_CHANGED]
    assert len(changes) == 1
    assert changes[0].payload["source"] == "serve_name"


def test_checkpoint_level_drift_is_undetectable_by_name():
    """已知盲区（负向对照，固化边界）：检查点级漂移 name 也不变。

    DeepSeek 实测：底层从 V4.1-Flash 升级到 V4.1-Flash-1017，但 /models 的
    name 仍返回 "DeepSeek-V4.1-Flash"（未更新到 1017）。因此 name 对账探测
    不到这次漂移——用本测试固化这个边界，防止未来误以为 name 能兜住一切。
    """
    log = _log(None)  # 用 :memory: 模式即可
    reg = ModelConfigRegistry()

    reg.observe_serve_name(
        "deepseek", "deepseek-flash", "DeepSeek-V4.1-Flash",
        event_log=log, trace_id="t1")
    # 检查点升级 1017 后，name 仍返回 V4.1-Flash（厂商未更新 name 字段）
    a = reg.observe_serve_name(
        "deepseek", "deepseek-flash", "DeepSeek-V4.1-Flash",
        event_log=log, trace_id="t2")

    # 断言：探测不到（这是已知盲区，不是 bug）
    assert a is None
    # 段号仍为 1（未切段）
    assert reg.segment_serve_name("deepseek", "deepseek-flash") == 1


def test_serve_name_registry_isolated_per_requested_model(tmp_path):
    """不同 requested_model 的 name 对账互不串扰。"""
    log = _log(tmp_path)
    reg = ModelConfigRegistry()

    reg.observe_serve_name(
        "deepseek", "deepseek-flash", "DeepSeek-V4.1-Flash",
        event_log=log, trace_id="t1")
    a = reg.observe_serve_name(
        "deepseek", "deepseek-reasoner", "DeepSeek-V4.1-Flash",
        event_log=log, trace_id="t2")

    assert a is None  # 不同 requested_model，各自冷启动，互不触发


def test_probe_serve_names_skips_fixed_id_provider(tmp_path):
    """固定 id provider（openai，非滚动别名）不拉 /models，返回空。"""
    import asyncio

    from quant_swarm.core.llm import create_llm_client

    client = create_llm_client(
        event_log=_log(tmp_path),
        enforce_role_routing=False,
        stub_backend=None,
    )
    # openai 的 rolling_alias=False → 直接返回空，不发 HTTP
    result = asyncio.run(client.probe_serve_names("openai"))
    assert result == {}


def test_probe_serve_names_reconciles_rolling_alias(tmp_path, monkeypatch):
    """滚动别名 provider 拉 /models 的 name 并对账（mock http）。"""
    import asyncio

    from quant_swarm.core.llm import create_llm_client

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    log = _log(tmp_path)
    client = create_llm_client(
        event_log=log,
        enforce_role_routing=False,
        stub_backend=None,
    )

    # mock 一个 http client，返回 /models 数据
    class FakeResp:
        def __init__(self, status, data):
            self.status_code = status
            self._data = data

        def json(self):
            return self._data

    class FakeHttp:
        async def get(self, url, headers=None, timeout=None):
            return FakeResp(200, {"data": [
                {"id": "deepseek-flash",
                 "name": "DeepSeek-V4.1-Flash"},
                {"id": "deepseek-v4-pro",
                 "name": "DeepSeek-V4-Pro"},
            ]})

    client._http = FakeHttp()

    result = asyncio.run(client.probe_serve_names("deepseek"))
    # deepseek pinned_model 是 deepseek-flash，对账到 name
    assert result == {"deepseek-flash": "DeepSeek-V4.1-Flash"}


def test_probe_serve_names_detects_drift_and_segments(tmp_path, monkeypatch):
    """probe_serve_names 两次探测到 name 变化 → 切段 + 写事件。"""
    import asyncio

    from quant_swarm.core.llm import create_llm_client

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    log = _log(tmp_path)
    client = create_llm_client(
        event_log=log,
        enforce_role_routing=False,
        stub_backend=None,
    )

    state = {"name": "DeepSeek-V4.1-Flash"}

    class FakeResp:
        def __init__(self, data):
            self.status_code = 200
            self._data = data

        def json(self):
            return self._data

    class FakeHttp:
        async def get(self, url, headers=None, timeout=None):
            return FakeResp({"data": [
                {"id": "deepseek-flash", "name": state["name"]},
            ]})

    client._http = FakeHttp()

    # 第一次：冷启动，不切段
    asyncio.run(client.probe_serve_names("deepseek"))
    assert client.model_config_registry.segment_serve_name(
        "deepseek", "deepseek-flash") == 1

    # 大版本漂移：V4.1 → V4.2
    state["name"] = "DeepSeek-V4.2-Flash"
    asyncio.run(client.probe_serve_names("deepseek"))

    assert client.model_config_registry.segment_serve_name(
        "deepseek", "deepseek-flash") == 2
    changes = [e for e in log.events
               if e.event_type == MODEL_CONFIG_CHANGED]
    assert len(changes) == 1
    assert changes[0].payload["source"] == "serve_name"


def test_reconcile_rolling_aliases_cold_start(tmp_path, monkeypatch):
    """冷启动对账：仅 rolling_alias provider 走 /models，固定 id 跳过。

    第 3 批：让「滚动别名换脑能触发切段」从测试-only 变为生产冷启动的
    显式动作。openai（rolling_alias=False）不应发 HTTP；deepseek/qwen
    （rolling_alias=True）应各自对账。
    """
    from quant_swarm.core.llm import create_llm_client

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    log = _log(tmp_path)
    client = create_llm_client(
        event_log=log,
        enforce_role_routing=False,
        stub_backend=None,
    )

    requested = []

    class FakeResp:
        def __init__(self, data):
            self.status_code = 200
            self._data = data

        def json(self):
            return self._data

    class FakeHttp:
        async def get(self, url, headers=None, timeout=None):
            requested.append(url)
            # 按 base_url 区分返回，模拟两家 rolling_alias provider
            return FakeResp({"data": [
                {"id": "deepseek-flash", "name": "DeepSeek-V4.1-Flash"},
                {"id": "qwen-plus", "name": "Qwen-Plus-Latest"},
            ]})

    client._http = FakeHttp()

    result = client.reconcile_rolling_aliases_sync()

    # 只对 rolling_alias provider 拉 /models（deepseek + qwen），openai 跳过
    assert set(result.keys()) == {"deepseek", "qwen"}
    assert len(requested) == 2
    assert all("/models" in u for u in requested)
    # openai 未出现在任何请求里
    assert not any("openai" in u for u in requested)


def test_reconcile_rolling_aliases_skips_when_http_fails(tmp_path, monkeypatch):
    """对账 HTTP 失败不阻断冷启动，静默跳过（不伪造漂移）。"""
    from quant_swarm.core.llm import create_llm_client

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    log = _log(tmp_path)
    client = create_llm_client(
        event_log=log,
        enforce_role_routing=False,
        stub_backend=None,
    )

    class FakeHttp:
        async def get(self, url, headers=None, timeout=None):
            raise RuntimeError("network down")

    client._http = FakeHttp()

    # 不应抛异常——对账失败静默跳过，冷启动继续
    result = client.reconcile_rolling_aliases_sync()
    assert result == {}


def test_http_client_rebuilt_across_event_loops(tmp_path):
    """Q95 回归：complete_sync 每次 asyncio.run 新建 loop，httpx client 须跨 loop 重建。

    真机多轮同步调用中，AsyncClient 连接池绑定首次 loop，第二次调用复用抛
    'Event loop is closed'；STUB 不发 HTTP 故此前全部测试未暴露。外部注入
    （_http_loop=None）须尊重不重建。
    """
    import asyncio

    from quant_swarm.core.llm import create_llm_client

    log = _log(tmp_path)
    client = create_llm_client(event_log=log, enforce_role_routing=False,
                               stub_backend=None)

    async def get():
        return id(client._get_http())

    a = asyncio.run(get())
    b = asyncio.run(get())
    assert a != b, "跨 loop 未重建 httpx client（真机第二轮会 Event loop is closed）"

    # 同一 loop 内复用
    async def twice():
        return (id(client._get_http()), id(client._get_http()))
    x, y = asyncio.run(twice())
    assert x == y, "同 loop 内应复用 client"


def test_injected_http_client_not_rebuilt(tmp_path):
    """负向/兼容对照：外部注入的 http client（_http_loop=None）不得被重建。"""
    import asyncio

    from quant_swarm.core.llm import create_llm_client

    log = _log(tmp_path)
    client = create_llm_client(event_log=log, enforce_role_routing=False,
                               stub_backend=None)

    class FakeHttp:
        pass

    fake = FakeHttp()
    client._http = fake
    client._http_loop = None  # 外部注入标记

    async def get():
        return client._get_http()

    assert asyncio.run(get()) is fake
    assert asyncio.run(get()) is fake
