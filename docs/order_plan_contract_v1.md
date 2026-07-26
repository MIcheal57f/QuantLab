# 账户快照与订单意图契约 V1

## 目的

M3B把一个不可变目标组合和一个显式账户快照转换为T+1订单意图。订单计划只表达
“准备提交什么”，不代表订单已被市场接受，更不代表成交。

## 输入

订单请求绑定：

```text
order_plan_id
parent_target_portfolio_id
rebalance_date
account snapshot
lot_size
code_commit
```

账户快照保存`account_id`、`as_of_date`、现金（分）以及每个持仓的总数量和可卖数量。
可卖数量不得超过总数量，持仓代码不得重复。

## 时间语义

- T日收盘后的目标组合在`rebalance_date=T`形成；
- 订单估值只使用T日收盘价；
- 执行日期是研究样本交易日历中T之后的第一个共同开市日；
- 计划阶段不能读取T+1价格、停牌或涨跌停结果；
- T+1实际行情只能由后续Broker Simulator使用。

## 账户估值和目标数量

所有资金字段使用整数分。T日账户权益：

```text
holdings_market_value_fen = sum(signal_close_fen * current_quantity)
total_equity_fen = cash_fen + holdings_market_value_fen
target_value_fen = floor(total_equity_fen * target_weight)
target_quantity = floor(target_value_fen / (signal_close_fen * lot_size)) * lot_size
```

价格由十进制字符串转换并四舍五入到分，避免二进制浮点直接进入资金账。

## 订单差异

```text
delta = target_quantity - current_quantity
delta > 0 -> BUY
delta < 0 -> SELL
delta = 0 -> 不生成订单
```

卖单排在买单之前；买单按目标组合排名排列。相同输入始终产生相同顺序。

V1不支持部分接受。如果卖出数量超过账户快照中的`sellable_quantity`，该订单意图完整
标记为`REJECTED`，原因为`INSUFFICIENT_SELLABLE_QUANTITY`，不会静默缩量。

## 现金检查

计划阶段计算：

```text
projected_cash_before_costs = cash + planned_sell_notional - planned_buy_notional
```

若为负则整次计划失败。该值尚未扣除佣金、印花税和滑点，因此只是计划门槛，不是成交后
现金。目标组合保留的现金缓冲用于吸收这些差异。

## 不可变产物

```text
order_plans/{order_plan_id}/
  order_intents.parquet
  manifest.json
```

每条意图记录信号日、执行日、顺序、方向、当前数量、目标数量、订单数量、可卖数量、
参考收盘价、预计金额、状态和结构化原因。Manifest绑定目标组合、研究样本、行情父版本、
账户快照、代码版本和订单文件哈希。

## 非目标

M3B不判断T+1是否停牌或触及涨跌停，不计算实际成交价、手续费、税费和滑点，不更新现金、
持仓或可卖数量。这些职责属于M3C Broker Simulator和账户账本。
