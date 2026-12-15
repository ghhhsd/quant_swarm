"""事件日志注入接口：生产侧与组合根之间唯一的跨包接口。

生产侧不依赖任何具体事件日志实现，只声明自己需要的两个能力：

- `append(event_type, payload)`：落审计事件；
- `query(event_type)`：读回某类事件（`BatchCommitLog` 的批次提交对账），
  返回对象只需带 `.payload`。

组合根（scripts / 测试 fixture）注入满足本协议的对象（主项目用
`SqliteEventLog`）。这是结构化类型：不继承、不适配、不包装，生产侧
不知道被注入的实现是谁。

纪律：**没有默认实现、没有全局单例、没有 NullSink**——所有 `event_log`
参数都无默认值，缺注入即 `TypeError`。
"""
from typing import Any, Iterable, Protocol, runtime_checkable


@runtime_checkable
class EventSink(Protocol):
    def append(self, event_type: str, payload: dict) -> Any:
        ...

    def query(self, event_type: str) -> Iterable[Any]:
        ...
