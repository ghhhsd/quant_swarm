# DSL 函数参考

## 1. 三层检查

DSL 检查分三层（`core/dsl/`）：

| 层 | 文件 | 检查内容 | 失败归为 |
|---|---|---|---|
| AST | `ast_layer.py` | 节点类型、函数名、字段名 | `SYNTAX` |
| 语义 | `semantic_layer.py` | 嵌套深度、中间规模、全表扫描 | `BACKTEST` |
| 契约 | `contract_layer.py` | 字段存在性、类型兼容性 | `DATA` |

## 2. 允许的 AST 节点

```
Expression, BinOp, UnaryOp, Call, Name, Load,
Constant, Add, Sub, Mult, Div, USub, UAdd,
Compare, Lt, Gt, LtE, GtE, Eq, NotEq,
BoolOp, And, Or, IfExp
```

**禁止**：`Lambda`、`ListComp`、`Subscript`、`Attribute`、`Import`、`Exec`。

## 3. 允许的函数

| 函数 | 签名 | 返回 | 描述 |
|---|---|---|---|
| `ts_mean` | (float64, int64) | float64 | 滚动均值 |
| `ts_std` | (float64, int64) | float64 | 滚动标准差 |
| `ts_sum` | (float64, int64) | float64 | 滚动求和 |
| `ts_max` | (float64, int64) | float64 | 滚动最大值 |
| `ts_min` | (float64, int64) | float64 | 滚动最小值 |
| `ts_rank` | (float64, int64) | float64 | 滚动排名 |
| `abs` | (float64) | float64 | 绝对值 |
| `log` | (float64) | float64 | 对数 |
| `sqrt` | (float64) | float64 | 平方根 |
| `sign` | (float64) | float64 | 符号函数 |
| `clip` | (float64, float64, float64) | float64 | 裁剪到 [lo, hi] |
| `rank` | (float64) | float64 | 截面排名 |
| `zscore` | (float64) | float64 | 截面 zscore |

## 4. 允许的字段

来自数据契约（见 `data_contract.md`）：`returns` / `close` / `volume` / `turnover` / `pe_ratio` / `market_cap`。

## 5. 类型推导规则

### 二元操作

| 操作 | (float64, float64) | (float64, int64) | (int64, int64) |
|---|---|---|---|
| Add / Sub / Mult | float64 | float64 | int64 |
| Div | float64 | float64 | float64 |

### 比较操作

所有比较返回 `bool`。

### 函数调用

按函数签名推导。`int64` 兼容 `float64`（如 `ts_mean(returns, 20)` 中 `20` 是 `int64`，兼容 `int64` 参数）。

## 6. 语义预检阈值

| 检查 | 阈值 | 配置 |
|---|---|---|
| 嵌套深度 | <= 12 | `SemanticConfig.max_nesting_depth` |
| 中间规模 | <= 5e8 | `SemanticConfig.max_intermediate` |
| 全表扫描关键词 | cross_join / cartesian / product / outer_join | `SemanticConfig.scan_keywords` |

## 7. 使用示例

### 合法表达式

```python
"ts_mean(returns, 20) - ts_mean(returns, 60)"     # 动量
"ts_std(returns, 20)"                              # 波动
"1.0 / pe_ratio"                                   # 价值
"zscore(1.0 / pe_ratio)"                          # 价值 + zscore
"rank(returns) - rank(pe_ratio)"                  # 截面排名
"clip(returns, -0.1, 0.1)"                         # 裁剪
```

### 非法表达式

```python
"__import__('os')"                                 # AST 拦截
"unknown_field * 2"                                # AST 拦截
"ts_mean(returns, returns)"                        # 契约拦截（类型不匹配）
"ts_mean(" * 20 + "returns" + ", 5)" * 20         # 语义拦截（深度）
```

## 8. 编程接口

```python
from core.dsl import DSLChecker

checker = DSLChecker()
result = checker.check("ts_mean(returns, 20)")
if result.ok:
    print(f"类型: {result.inferred_type}")
    print(f"字段: {result.ast_result.used_fields}")
    print(f"函数: {result.ast_result.used_funcs}")
else:
    print(f"失败: {result.stage} - {result.reason}")
```

## 9. 新增函数

新增 DSL 函数需同步更新三处：

1. `core/dsl/functions.py` 的 `FUNCTION_SIGNATURES`（类型签名）
2. `core/dsl/functions.py` 的 `ALLOWED_FUNCS`（AST 白名单）
3. `core/backtest/factor_eval.py` 的 `FactorEvaluator._build_funcs`（实现）

否则 DSL 检查通过但回测时 `KeyError`。