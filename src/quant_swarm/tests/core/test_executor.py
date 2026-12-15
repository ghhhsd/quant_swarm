"""受限执行测试。"""
import numpy as np
import pytest

from quant_swarm.core.executor import (
    RestrictedEnv, SubprocessExecutor, Executor, ExecutorMode,
    ExecutorResult, compute_metrics,
)
from quant_swarm.core.executor.testset import (
    AST_ATTACK_CASES, SEMANTIC_DANGER_CASES,
    RESOURCE_ABUSE_CASES, LEGIT_CASES, all_test_cases,
)
from quant_swarm.core.dsl import DSLChecker
from quant_ingest import generate_synthetic_data
from quant_swarm.main_tier.l1_favor.failure import FailureType


def _make_panel(n_days=100, n_assets=10):
    from quant_ingest import DATA_CONTRACT
    from quant_ingest import PanelBuilder
    df = generate_synthetic_data(n_days, n_assets, seed=42)
    return PanelBuilder().build(df)


def test_restricted_env_no_builtins():
    panel = _make_panel()
    env = RestrictedEnv(panel.fields)
    g = env.build_globals()
    assert g["__builtins__"] == {}
    assert "__import__" not in g


def test_restricted_env_allowed_funcs():
    panel = _make_panel()
    env = RestrictedEnv(panel.fields)
    g = env.build_globals()
    assert "ts_mean" in g
    assert "zscore" in g
    assert "returns" in g
    assert "eval" not in g
    assert "exec" not in g


def test_executor_mode_switch():
    sub = Executor(mode=ExecutorMode.SUBPROCESS)
    assert sub.mode == ExecutorMode.SUBPROCESS


def test_no_env_globals():
    executor = SubprocessExecutor()
    result = executor.execute("ts_mean(returns, 20)", None)
    assert not result.ok
    assert result.failure_type == FailureType.BACKTEST


def test_docker_executor_stub():
    """Docker 已从桩实现为真实执行器：命令构造 + daemon 检测。"""
    from quant_swarm.core.executor import DockerExecutor
    # v6.15：默认隔离运行时为 runc（Windows 上 runsc 不可用会导致硬失败）。
    executor = DockerExecutor(timeout_s=10.0)

    # 1. 命令构造包含全部隔离措施
    cmd = executor._build_docker_command("/tmp/quant-sandbox-x")
    joined = " ".join(cmd)
    assert "--runtime" in joined and "runc" in joined
    assert "--network" in joined and "none" in joined
    assert "--cap-drop" in joined and "ALL" in joined
    assert "--read-only" in joined
    assert "no-new-privileges" in joined
    assert "-i" in joined  # 保持 stdin 打开（sandbox_runner 从 stdin 读输入）
    assert "sandbox_runner.py" in joined

    # 2. daemon 不可用时显式失败（不静默降级、不抛 NotImplementedError）
    result = executor.execute("ts_mean(returns, 20)",
                              {"returns": [[1, 2], [3, 4]]})
    assert not result.ok
    assert result.mode == "docker"
    assert "daemon" in result.reason.lower() or "docker" in result.reason.lower()


def test_docker_executor_engine_runtime_decoupled():
    """v6.15：引擎层与隔离层正交解耦。"""
    from quant_swarm.core.executor import (
        DockerExecutor, EngineConfig, EngineBackend,
        RuntimeConfig, SandboxRuntime,
    )

    # 引擎换成 Kiri，隔离层用 runc：命令用 kiri 的 CLI（兼容 docker），runtime=runc
    kiri = DockerExecutor(
        engine=EngineConfig(backend=EngineBackend.KIRI, bin="kiri"),
        runtime_config=RuntimeConfig(runtime=SandboxRuntime.RUNC),
    )
    assert kiri.docker_bin == "kiri"
    assert kiri.engine_backend == EngineBackend.KIRI
    assert kiri.sandbox_runtime == SandboxRuntime.RUNC
    cmd = kiri._build_docker_command("/tmp/x")
    assert cmd[0] == "kiri"
    assert "runc" in cmd  # --runtime runc

    # 隔离层换成 gVisor：runtime 参数变为 runsc
    gvisor = DockerExecutor(
        runtime_config=RuntimeConfig(runtime=SandboxRuntime.GVISOR),
    )
    assert gvisor.runtime == "runsc"
    cmd = gvisor._build_docker_command("/tmp/x")
    assert "runsc" in cmd


def test_docker_executor_runtime_backcompat():
    """v6.15：直接传 runtime 字符串仍向后兼容（按名构造 RuntimeConfig）。"""
    from quant_swarm.core.executor import DockerExecutor, SandboxRuntime
    executor = DockerExecutor(runtime="runsc")
    assert executor.sandbox_runtime == SandboxRuntime.GVISOR
    assert executor.runtime == "runsc"


def test_docker_executor_input_payload():
    """Docker 输入 payload：numpy 数组转列表，跳过函数对象。"""
    import numpy as np
    from quant_swarm.core.executor import DockerExecutor
    executor = DockerExecutor()
    payload = executor._build_input_payload(
        "ts_mean(returns, 20)",
        {"returns": np.array([[1.0, 2.0], [3.0, 4.0]]),
         "__builtins__": {}, "_ts_mean": lambda x: x},
    )
    assert payload["code"] == "ts_mean(returns, 20)"
    assert payload["env"]["returns"] == [[1.0, 2.0], [3.0, 4.0]]
    # 函数对象与内建被跳过
    assert "__builtins__" not in payload["env"]
    assert "_ts_mean" not in payload["env"]


def test_docker_executor_batch_payload():
    """v6.18：批量 payload 用 codes 列表。"""
    from quant_swarm.core.executor import DockerExecutor
    executor = DockerExecutor()
    payload = executor._build_batch_payload(
        ["ts_mean(returns, 20)", "zscore(returns)"],
        {"returns": [[1.0, 2.0], [3.0, 4.0]]},
    )
    assert payload["codes"] == ["ts_mean(returns, 20)", "zscore(returns)"]
    assert "code" not in payload
    assert payload["env"]["returns"] == [[1.0, 2.0], [3.0, 4.0]]


def test_docker_executor_parse_batch_result():
    """v6.18：批量结果解析为 list[ndarray|None]。"""
    import numpy as np
    from quant_swarm.core.executor import DockerExecutor
    executor = DockerExecutor()
    import json
    stdout = json.dumps({
        "ok": True,
        "results": [
            {"ok": True, "result": [[1.0, 2.0], [3.0, 4.0]]},
            {"ok": False, "result": "NameError: x"},
        ],
    })
    result = executor._parse_result(stdout, 0.0)
    assert result.ok
    assert isinstance(result.return_value, list)
    assert len(result.return_value) == 2
    assert np.asarray(result.return_value[0]).shape == (2, 2)
    assert result.return_value[1] is None


def test_sandbox_runner_batch_protocol():
    """v6.18：sandbox_runner 的 run_batch 一次环境求值多个表达式。"""
    from quant_swarm.core.executor.sandbox_runner import run_batch
    env = {"returns": [[1.0, 10.0], [2.0, 20.0], [3.0, 30.0],
                       [4.0, 40.0], [5.0, 50.0]]}
    out = run_batch(["ts_mean(returns, 3)", "zscore(returns)"], env)
    assert len(out) == 2
    assert out[0]["ok"] is True
    assert out[1]["ok"] is True
    # 逃逸表达式在批量里同样被拦截
    out2 = run_batch(["__import__('os')"], env)
    assert out2[0]["ok"] is False


def test_subprocess_executor_batch():
    """v6.18：SubprocessExecutor.execute_batch 一次进程求值多个表达式。"""
    import numpy as np
    from quant_swarm.core.executor import RestrictedEnv, SubprocessExecutor
    panel = _make_panel()
    env = RestrictedEnv(panel.fields)
    executor = SubprocessExecutor(timeout_s=30.0)
    result = executor.execute_batch(
        ["ts_mean(returns, 20)", "zscore(returns)"],
        env.build_globals(),
    )
    assert result.ok
    assert isinstance(result.return_value, list)
    assert len(result.return_value) == 2
    assert all(v is not None for v in result.return_value)


def test_factor_evaluator_batch_isolated():
    """v6.18：FactorEvaluator.evaluate_batch 在注入 executor 时走批量。"""
    import numpy as np
    from quant_swarm.core.executor import RestrictedEnv, SubprocessExecutor
    from quant_swarm.core.backtest import FactorEvaluator
    panel = _make_panel()
    executor = SubprocessExecutor(timeout_s=30.0)
    evaluator = FactorEvaluator(panel, executor=executor)
    codes = ["ts_mean(returns, 20)", "zscore(returns)", "ts_std(returns, 10)"]
    tensor = evaluator.evaluate_batch(codes)
    assert tensor.shape[0] == len(codes)
    assert tensor.shape[1:] == panel.shape()


def test_security_metrics():
    dsl_checker = DSLChecker()
    panel = _make_panel()
    env = RestrictedEnv(panel.fields)
    executor = SubprocessExecutor(timeout_s=5.0)
    metrics = compute_metrics(dsl_checker, executor)
    assert metrics.escape_test_pass_rate > 0.5


def test_no_absolute_claim():
    import quant_swarm.core.executor.executor as ex
    import quant_swarm.core.executor.env as env_mod
    for mod in (ex, env_mod):
        doc = mod.__doc__ or ""
        assert "100%" not in doc


def test_testset_cases():
    cases = all_test_cases()
    assert len(cases) > 0
    stages = {c.expected_stage for c in cases}
    assert "ast" in stages
    assert "ok" in stages

def test_serialize_env_handles_datetime64_fields():
    """Q95 回归：真实 fused 的 datetime64[D] 字段（announce_date）须可 JSON 序列化。

    合成数据无 date 字段，此前 _serialize_env 对 ndarray.tolist() 的 date 元素
    直接 json.dumps 抛 'Object of type date is not JSON serializable'，真实数据
    主链路必崩。两个 executor 路径共用同一语义。
    """
    import datetime
    import json

    from qkernel.executor.docker_executor import DockerExecutor
    from qkernel.executor.subprocess_executor import SubprocessExecutor

    env = {
        "returns": np.array([[1.0, 2.0], [3.0, 4.0]]),
        "announce_date": np.array(
            [["2024-01-01", "2024-01-02"], ["2024-01-03", "2024-01-04"]],
            dtype="datetime64[D]",
        ),
        "dates": [datetime.date(2024, 1, 1), datetime.date(2024, 1, 2)],
    }
    for cls in (SubprocessExecutor, DockerExecutor):
        inst = cls.__new__(cls)  # 只测序列化，不触发构造依赖
        out = inst._serialize_env(env)
        # 可失败断言：真能 json 序列化
        json.dumps({"env": out})
        assert out["announce_date"][0][0] == "2024-01-01"
        assert out["dates"][0] == "2024-01-01"
        # 数值字段不变（零行为变更）
        assert out["returns"] == [[1.0, 2.0], [3.0, 4.0]]


def test_negative_control_date_not_json_serializable():
    """负向对照：未归一化的 date 确实不可 json 序列化（证明守卫非恒真）。"""
    import datetime
    import json

    try:
        json.dumps({"d": datetime.date(2024, 1, 1)})
    except TypeError:
        pass
    else:
        raise AssertionError("负向对照失效：date 竟可 json 序列化")


def test_sandbox_build_globals_skips_non_numeric_fields():
    """Q95 回归：沙箱 _build_globals 对日期/元数据字段跳过而非抛错。

    真实 fused 的 announce_date 归一化成 ISO 字符串后，np.asarray(dtype=float)
    会抛 ValueError；日期元数据不参与因子 DSL，跳过即零行为变更。
    """
    import qkernel.executor.sandbox_runner as sr

    g = sr._build_globals({
        "returns": [[1.0, 2.0], [3.0, 4.0]],
        "announce_date": ["2024-01-01", "2024-01-02"],  # 非数值，应跳过
    })
    assert np.asarray(g["returns"]).shape == (2, 2)
    assert "announce_date" not in g, "日期元数据不应进数值求值环境"
    assert "ts_mean" in g  # 白名单函数照常
