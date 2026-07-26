# Broker模拟执行契约 V1

## 目的

M3C把一个已验证订单计划转换成T+1执行结果。Broker可以生成`FILLED`、`REJECTED`或
`SKIPPED`结果，但不更新账户、持仓或T+1可卖数量。

## 输入

Broker请求绑定：

```text
broker_run_id
parent_order_plan_id
parent_price_limit_id
slippage_bps
commission_bps
minimum_commission_fen
sell_stamp_tax_bps
code_commit
```

订单计划和限价覆盖表必须绑定同一个研究样本Manifest。Broker再次加载并校验执行日行情、
状态、父Manifest及文件哈希。

## 判定顺序

每条订单意图恰好产生一个结果，按订单`sequence`处理：

1. 上游已拒绝的订单标记`SKIPPED`，不读取市场结果；
2. 缺少执行日状态则`MISSING_DAILY_STATUS`；
3. 停牌则`SUSPENDED`；
4. 缺少执行日日线则`MISSING_EXECUTION_BAR`；
5. 缺少`SUPPORTED`限价则`PRICE_LIMIT_UNAVAILABLE`；
6. 买单开盘价达到涨停价则`LIMIT_UP_BUY_BLOCKED`；
7. 卖单开盘价达到跌停价则`LIMIT_DOWN_SELL_BLOCKED`；
8. 费用后现金不足则`INSUFFICIENT_CASH_AFTER_COSTS`；
9. 其余订单全部成交。

V1没有部分成交。卖单由订单计划排在买单之前，成功卖出所得可用于同批后续买单的暂算现金检查。

## 成交价格与滑点

执行基准是T+1开盘价。滑点只向不利方向施加：

```text
BUY candidate = open * (1 + slippage_bps / 10000)
SELL candidate = open * (1 - slippage_bps / 10000)
```

候选价按证券`price_tick`四舍五入。买价不高于当日最高价和涨停价，卖价不低于当日最低价和
跌停价，避免日频模型生成观察区间之外的虚假成交。

## 费用与现金

所有金额使用整数分并四舍五入：

```text
gross_notional_fen = fill_price_fen * quantity
commission_fen = max(round(gross * commission_bps / 10000), minimum_commission_fen)
stamp_tax_fen = round(gross * sell_stamp_tax_bps / 10000)  # 仅卖出
BUY cash_delta = -(gross + commission)
SELL cash_delta = gross - commission - stamp_tax
```

费率是每次Broker请求中的显式模拟配置，不宣称跨券商、跨年份恒定。本次2024样本使用5bp卖出
印花税；佣金使用3bp且每笔最低5元。

## 不可变产物

```text
broker_simulations/{broker_run_id}/
  execution_outcomes.parquet
  manifest.json
```

每行保存订单身份、执行日、方向、数量、开盘/高低/涨跌停、滑点、成交价、金额、费用、现金
变化、状态和原因。Manifest保存父订单、父限价、模型配置、汇总指标和文件哈希。

## 账户边界

`provisional_cash_after_fills_fen`只用于Broker内现金约束和审计，不是账户快照。M3D账户账本
必须再次校验成交身份与现金守恒，之后才能更新现金、持仓成本、总数量和次日可卖数量。

## 非目标

- 不模拟集合竞价队列、盘口、成交量冲击或部分成交；
- 不处理撤单、改单和盘中再下单；
- 不计算持仓市值、净值、收益率或回撤；
- 不修改账户状态。
