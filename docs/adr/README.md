# 架构决策记录（ADR）

本目录记录系统**关键架构决策**（Architecture Decision Records），作为架构决策的单一真相源。每条 ADR 记录一个不可逆或难以逆转的架构选择，格式为「状态 → 上下文 → 决策 → 后果」。

设计文档 `docs/factor_mining_implementation_plan.md` 描述**当前实现状态**；本目录记录**决策本身及其理由**。两者关系：设计文档是「怎么做」，ADR 是「为什么这么做」。

## 索引

| 编号 | 决策 | 状态 |
| --- | --- | --- |
| ADR-0001 | [append-only 事件流是唯一真相源](./0001-append-only-event-log-is-source-of-truth.md) | 已采纳 |
| ADR-0002 | [裁判不可进化 + 物理隔离](./0002-referee-immutable-and-physically-isolated.md) | 已采纳 |
| ADR-0003 | [数据源纪律——只认 fused 单表](./0003-fused-single-table-data-discipline.md) | 已采纳 |
| ADR-0004 | [provider / 工具 / 数据源六条纪律](./0004-provider-tool-data-six-disciplines.md) | 已采纳 |
| ADR-0005 | [数据接入与因子研究彻底解耦](./0005-data-research-decoupling.md) | 已采纳 |
| ADR-0006 | [版本口径单一真相源](./0006-version-truth-single-source.md) | 已采纳 |

## 变更流程

1. 新架构决策 → 新增 `NNNN-<slug>.md`（编号递增，slug 小写连字符）。
2. 在本文档「索引」表登记一行。
3. 若决策影响现有设计文档/README，按「维护约定」同步更新，并过版本护栏测试。
4. 撤销/替代旧决策 → 将旧 ADR 状态改为「已取代（Superseded）」，新 ADR 注明取代关系，**不删除旧 ADR**（保留决策历史）。
