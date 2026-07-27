# 日频历史回放与绩效契约 V1

## 目的

M3E把M3A目标组合、M3B订单计划、M3C Broker结果和M3D账户账本按交易日串成完整历史回放。
回测净值必须来自现金和收盘市值，不能用持仓成本基础代替市值，也不能绕过订单、成交、费用或
A股T+1规则直接把目标权重乘以后续收益。

## 请求与父链

请求包含：

```text
backtest_id
parent_target_portfolio_id
parent_price_limit_id
account_id
initial_cash_fen
analysis_start
analysis_end
annualization_sessions  # 默认252
code_commit
```

目标组合、执行限价和研究样本必须绑定同一不可变样本。限价覆盖区间必须包含整个回放区间。
每个调仓周期继续发布独立订单、Broker和账户产物；回测Manifest保存这些子产物Manifest的内容
哈希与文件SHA-256，不把它们折叠成无法审计的内部计算。

## 时间顺序

对每个目标调仓日执行：

```text
T日目标组合和收盘账户快照
-> 订单意图
-> 下一共同交易日执行
-> Broker成交/拒绝与费用
-> 账户账本更新
-> 执行日收盘估值
```

下一次调仓使用父账户在新信号日的投影视图；到期的T+1锁定数量变成可卖数量。正式账户状态仍由
后续账本以`T1_RELEASE`流水记录，回放层不直接改写账户。

## 每日估值

每个共同交易日发布现金、持仓数量、成本、市值和盈亏：

```text
position_market_value_fen = close_price_fen * quantity
market_value_fen = sum(position_market_value_fen)
total_equity_fen = cash_fen + market_value_fen
unrealized_pnl_fen = market_value_fen - cost_basis_fen
total_pnl_fen = total_equity_fen - initial_cash_fen
```

有当日行情时使用当日收盘价。持仓股票停牌或当日没有Bar时使用该股票最近一个已知收盘价，并将
来源记为`LAST_CLOSE_CARRY_FORWARD`；当前或历史均没有可用收盘价时整次回放失败。价格先转换为
整数分再乘数量，账户和盈亏守恒不依赖浮点金额。

始终满足：

```text
total_pnl_fen = cumulative_realized_pnl_fen + unrealized_pnl_fen
```

已实现盈亏来自账户账本，未实现盈亏来自当日市值减剩余成本基础，两者不能互相覆盖。

## 收益、回撤与Sharpe

没有外部入金或出金，因此使用每日权益的时间加权收益：

```text
daily_return[t] = equity[t] / equity[t-1] - 1
cumulative_return[t] = equity[t] / initial_cash - 1
drawdown[t] = equity[t] / running_peak[t] - 1
```

首日收益固定为0。汇总最大回撤保存`-min(drawdown)`，是0到1之间的正数。

年化波动率使用每日收益样本标准差和252交易日年化：

```text
annualized_volatility = std(daily_return, ddof=1) * sqrt(252)
sharpe_ratio = mean(daily_return) / std(daily_return, ddof=1) * sqrt(252)
```

V1无风险利率为0；波动率为0时Sharpe为`null`。年化收益按实际收益间隔数复合年化。短区间年化
结果只用于公式验证，不能解释为长期收益预测。

## 换手率与费用

执行日换手率定义为：

```text
turnover = (gross_buy_notional_fen + gross_sell_notional_fen)
           / prior_trading_day_close_equity_fen
```

首次执行的分母是回放首日权益。买卖双边都计入，因此组合大幅替换时单次换手率可以超过1。
交易成本直接汇总Broker的佣金与印花税，不能用换手率再次估算一遍。

## 不可变产物

```text
backtests/{backtest_id}/
  daily_values.parquet
  daily_positions.parquet
  rebalance_events.parquet
  performance_summary.json
  manifest.json
```

`daily_values`一日一行；`daily_positions`一日一持仓一行；`rebalance_events`一执行周期一行。
Manifest绑定请求、父目标组合、父限价、全部子执行周期、估值/收益/换手方法、文件哈希与汇总指标。
相同ID只允许幂等复用完全相同的请求和父链；文件或子Manifest变化必须失败。

## 当前边界

- 不处理现金分红、送股、配股、拆并股和退市现金结算；
- 不计算基准收益、超额收益、Beta或行业归因；
- 不支持盘中频率、融资融券、滑点校准或容量模型；
- 不把24日、20只股票的开发样本当作策略有效性证据；
- 历史快速回放已完成，但每日模拟运行、风险检查、对账和日报属于M4。
