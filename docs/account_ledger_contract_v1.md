# 账户账本与T+1结算契约 V1

## 目的

M3D把一个不可变Broker执行结果应用到账户状态。账本不是余额计算器：现金、持仓数量、可卖数量、
锁定数量、成本基础、已实现盈亏和待结算记录必须作为同一次原子状态转换共同通过守恒校验。

## 输入与父链

请求包含：

```text
account_ledger_id
parent_broker_run_id
parent_account_ledger_id  # 首次空仓启动时可为空
code_commit
```

账本重新校验Broker Manifest、成交文件、父订单计划、研究样本和可选父账户账本。Broker绑定的
订单账户现金必须等于账本开盘现金。非空初始持仓没有成本基础时禁止启动，必须提供父账户账本。

父账户按订单账户日期投影后的现金、总数量和可卖数量必须与订单计划内嵌快照完全相同。已经存在于
账户链中的`broker_run_id`不能再次应用。

## 现金账

每条`FILLED`结果产生一条现金流水：

```text
cash_after_fen = cash_before_fen + cash_delta_fen
```

流水保存成交金额、佣金、印花税、总费用和前后现金。相邻流水必须连续，最后现金必须同时等于：

```text
opening_cash + sum(fill.cash_delta_fen)
Broker.provisional_cash_after_fills_fen
account_snapshot.cash_fen
```

`REJECTED`和`SKIPPED`结果不产生账户流水。任何非成交现金变化或负现金都会阻止整批发布。

## 持仓与成本基础

持仓保存：

```text
quantity
sellable_quantity
locked_quantity
cost_basis_fen
average_cost_fen  # 展示字段，计算仍使用整数总成本
```

始终满足：

```text
quantity = sellable_quantity + locked_quantity
```

买入使用移动平均总成本法，成本基础包含买入金额和买入佣金：

```text
buy_cost_fen = gross_notional_fen + commission_fen
new_cost_basis_fen = old_cost_basis_fen + buy_cost_fen
```

卖出按卖出数量比例从整数总成本中四舍五入分摊：

```text
allocated_cost_fen = round(old_cost_basis_fen * sold_quantity / old_quantity)
realized_pnl_fen = sell_cash_delta_fen - allocated_cost_fen
new_cost_basis_fen = old_cost_basis_fen - allocated_cost_fen
```

全部卖出后持仓和成本基础同时归零。已实现盈亏使用扣除佣金和印花税后的卖出净现金。

## A股T+1

当日买入只增加`quantity`和`locked_quantity`，不增加`sellable_quantity`。每笔买入建立待结算记录：

```text
listing_id
quantity
available_on_date = execution_date后的下一共同交易日
source_broker_run_id
source_order_sequence
```

到达可用日期后，正式账本产生`T1_RELEASE`持仓流水：

```text
sellable_quantity += released_quantity
locked_quantity -= released_quantity
quantity和cost_basis_fen不变
```

`account_snapshot_for_date`可以为订单规划生成不修改父产物的投影视图；真正进入下一账户状态时，
仍必须从原父快照推进并保存解锁流水，不能让可卖数量无记录地变化。

## 守恒门槛

发布前至少验证：

- 现金逐笔连续且与Broker汇总相同；
- 每条数量、可卖数量和成本基础流水前后相接；
- 账户总成本基础等于开盘成本加所有成本变化；
- 累计已实现盈亏等于父累计值加本批卖出盈亏；
- 每个持仓的锁定数量等于待结算数量；
- 不允许超持仓、超可卖数量、重复成交或股票身份不一致；
- 快照、持仓表、待结算表和Manifest指标相互一致。

## 不可变产物

```text
account_ledgers/{account_ledger_id}/
  cash_ledger.parquet
  position_ledger.parquet
  positions.parquet
  pending_settlements.parquet
  account_snapshot.json
  manifest.json
```

Manifest绑定Broker、父账户、请求、代码提交、成本方法、结算方法、文件哈希和汇总指标。相同ID
只允许幂等复用相同父链，任何文件变化都必须失败。

## 当前非目标

- 不在账本层计算收盘市值、净值、收益率、回撤或Sharpe；
- 不把未实现盈亏混入成本基础或已实现盈亏；
- 不处理融资融券、现金利息、分红送转和新股申购；
- 不允许人工修改余额或持仓绕过成交结果。
