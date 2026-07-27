# 盘前订单风险审批契约 V1

## 目的

M4B在不可变订单计划与Broker之间增加强制风险闸门。风险模块不是提示器，也不直接修改账户：它逐笔保存
风险决定并发布Broker唯一允许消费的订单批次。

```text
OrderPlan
-> PreTradeRisk
-> approved Broker order batch
-> Broker
-> AccountLedger
-> reconciliation / daily report
```

系统继续保持A股、日频、单机和确定性执行边界。T日收盘生成订单与风险审批，T+1日Broker才执行审批批次。

## 请求

```text
pretrade_risk_id
parent_order_plan_id
policy
code_commit
```

`pretrade_risk_id`全局标识一次不可变审批。相同ID只能复用完全相同的请求、父订单Manifest和订单文件；
父订单或策略发生变化时必须使用新ID。

## 策略字段

```text
maximum_single_order_notional_fen   默认 25,000,000分
minimum_projected_cash_weight       默认 2%
maximum_single_position_weight      默认 25%
maximum_position_count              默认 10
allow_scaling                       默认 true
slippage_bps                        默认 5bp
commission_bps                      默认 3bp
minimum_commission_fen              默认 500分
sell_stamp_tax_bps                  默认 5bp
```

金额使用整数分，数量使用整数股。风险估算与Broker必须使用相同的滑点、佣金、最低佣金和卖出印花税假设；
任一假设不同，Broker以`BROKER_RISK_COST_ASSUMPTION_MISMATCH`拒绝运行。

## 决策语义

每笔订单只能产生以下一种决定：

- `PASS`：批准数量等于请求数量；
- `SCALE`：批准数量大于零但小于请求数量；
- `REJECT`：批准数量为零。

风险模块永远不能增加订单数量。所有缩量向下取整到订单计划的A股整手单位，当前为100股。
`allow_scaling=false`时，只要任一约束要求缩量，就拒绝整笔订单。

## 确定性计算顺序

订单计划已经按卖出优先、买入随后编号，风险模块按稳定`sequence`顺序推进工作现金和工作持仓。

对每笔订单执行：

1. 读取T日参考收盘价并换算为整数分；
2. 买入价格按不利滑点向上取整，卖出价格按不利滑点向下取整；
3. 应用单笔金额上限；
4. 卖出检查T+1可卖数量；
5. 买入检查目标单股权重、最大持仓数和最低预计现金；
6. 取所有约束中的最小可批准数量并向下取整到整手；
7. 使用批准数量和费用假设更新工作现金、工作持仓；
8. 保存决定、约束原因和逐笔投影。

单股权重使用订单计划权益与参考收盘价计算最大目标数量。最低现金使用不利滑点价格和预计费用计算，
且每笔买入后都必须满足：

```text
projected_cash_fen >= ceil(total_equity_fen * minimum_projected_cash_weight)
```

## 约束原因

V1发布以下稳定原因：

```text
WITHIN_LIMITS
MAXIMUM_SINGLE_ORDER_NOTIONAL
MINIMUM_PROJECTED_CASH
MAXIMUM_SINGLE_POSITION_WEIGHT
MAXIMUM_POSITION_COUNT
T1_SELLABLE_QUANTITY
UPSTREAM_{order_reason}
```

只有实际绑定批准数量的约束进入`reason`。上游已经拒绝的订单不会被风险模块恢复。

## 风险决定表

`risk_decisions.parquet`每笔订单一行，主键为`(pretrade_risk_id, sequence)`，至少包含：

```text
order_plan_id
execution_date
listing_id / symbol / side
current_quantity / target_quantity
requested_quantity / approved_quantity
reference_close
estimated_approved_notional_fen
estimated_fees_fen
projected_cash_after_fen
projected_position_count
action / reason
```

## Broker订单批次

`broker_orders.parquet`保持订单计划列契约和原始行数：

- `PASS/SCALE`行标记`PLANNED`，`order_quantity`为批准数量；
- `REJECT`行保留原请求数量用于审计，但标记`REJECTED`并写入`PRETRADE_{reason}`；
- Broker对上游`REJECTED`行只能发布拒绝结果，不能成交；
- Broker Manifest必须记录`order_input_method=PRETRADE_RISK_APPROVED_BATCH`及风险父引用。

风险拒绝不会静默删除订单。后续目标/预期/实际持仓对账会把未达到目标记录为
`EXECUTION_DEVIATION`，日报进入`ATTENTION`。

## 不可变产物

```text
pretrade_risk/{pretrade_risk_id}/
  risk_decisions.parquet
  broker_orders.parquet
  manifest.json
```

Manifest绑定请求哈希、代码提交、父订单Manifest内容哈希、父订单文件哈希、两个输出文件哈希、
执行日期和汇总指标。加载时重新校验文件身份、列契约、唯一键、数量守恒和汇总指标。

## 每日运行绑定

启用`pretrade_risk_enabled`后：

- 信号日必须同时发布出站订单和出站风险审批；
- 执行日必须同时传入父日的精确订单ID和风险ID；
- 风险审批必须绑定同一订单、同一执行日和同一策略；
- 已启用风险的父日链不能在后续日期降级回无风险模式；
- 事后风险突破时，订单与对应风险审批都不生成。

旧M4A运行不包含风险字段。新模型在风险关闭时从规范化JSON中移除新增空字段，因此旧请求哈希、
Broker内容哈希和每日运行父链保持可验证。

## 当前边界

- V1只处理日频全成或拒绝模拟，不处理盘中部分成交、撤单或改单；
- 风险价格是T日收盘价加保守滑点，不是T+1真实开盘价预测；
- 没有行业、风格、组合Beta、流动性容量或停牌天数约束；
- 没有人工审批界面，策略变更通过不可变请求和新产物ID表达；
- 没有外部券商风险回报，当前执行与账户均为本地模拟。
