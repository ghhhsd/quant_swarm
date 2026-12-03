"""SerializationManager 测试。"""
from quant_swarm.main_tier.l7_agent_evolution.serialization import SerializationManager
from quant_swarm.main_tier.l7_agent_evolution.schema import SerializationStatus


class FakeEvent:
    def __init__(self, payload): self.payload = payload


class FakeLog:
    def __init__(self): self.events = []
    def query(self, t, filter=None, limit=None):
        out = [FakeEvent(p) for (et, p) in self.events if et == t]
        if filter:
            out = [e for e in out if all(e.payload.get(k) == v for k, v in filter.items())]
        return out


def test_acquire_when_no_pending():
    log = FakeLog()
    mgr = SerializationManager(log)
    status, pos = mgr.try_acquire("codegen", "p1")
    assert status == SerializationStatus.ACQUIRED
    assert pos is None


def test_queue_when_pending():
    log = FakeLog()
    log.events.append(("prompt_learning_applied",
                       {"target_skill": "codegen", "verified": False}))
    mgr = SerializationManager(log)
    status, pos = mgr.try_acquire("codegen", "p2")
    assert status == SerializationStatus.QUEUED
    assert pos == 1