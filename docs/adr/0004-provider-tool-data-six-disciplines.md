# ADR-0004：provider / 工具 / 数据源六条纪律

- 状态：已采纳（Accepted）
- 日期：2026-12-12

## 上下文

LLM provider 路由、工具调用、数据源接入若允许静默降级或隐式传话，会导致评分不可比、N 计数失真、契约被越权修改。

## 决策

- **provider 纪律（v6.0）**：provider + 服务端实际版本进指纹；按角色切只走冻结路由表；禁止静默 fallback；降级产物不计 N / 不得 promotion；评分跨 config 段不可比；裁判/确定性角色无 provider。
- **工具纪律（v6.1）**：pure/effectful 二分，effectful 三选一重放语义；调用必落事件；聚合工具内部试验数由系统派生进 N（工具不得自报）；实现哈希 + 依赖 + 数据快照进指纹；参数级 PIT/holdout invariant；TOOL_INFRA 失败不计 N；MCP 请求响应落事件流且外部禁隐状态。
- **六条纪律**：删减必留痕（`context_compacted` 带前后 hash）；裁判不可进化；N 由 trial_counter 派生、生产者不得自报；无隐式传话；用户内容进 `<untrusted_data>` 边界；补偿用追加事件而非删除历史。

## 后果

- 正面：评分可对账、N 可审计、契约不被越权修改。
- 负面：实现复杂度上升，任何 provider/工具新增都需过指纹与路由表审查。
