# 每日模拟交易运行契约 V1

## 目的

M4A把M3的目标组合、订单、Broker、账户和收盘估值改造成每天只推进一个共同交易日的可恢复运行。
日运行不是余额计算器，也不把T日信号提前到T日成交：T日收盘最多生成T+1订单，T+1日运行才消费
该订单并更新账户。

## 请求

```text
daily_run_id
trading_date
parent_sample_id
parent_price_limit_id
account_id
initial_cash_fen
incoming_order_plan_id       # 当日要执行的前一日订单，可空
signal_target_portfolio_id   # 当日收盘目标，可空
parent_account_ledger_id     # 当前有效账户账本，可空
parent_daily_run_id          # 前一共同交易日运行，可空
risk_policy
code_commit
```

除首日外，`trading_date`必须恰好是父日运行后的下一共同交易日。父日有出站订单时，本日入站订单
必须是同一个ID；父日没有出站订单时，本日不能注入其他订单。父日结束时的有效账户账本必须继续
作为本日父账户，即使本日没有成交、没有创建新账本。

## 单日顺序

每次运行按以下顺序推进：

```text
校验父日、样本、限价和入站订单
-> 对入站订单执行Broker模拟（如有）
-> 将Broker结果应用到账户账本（如有）
-> 使用共享收盘估值生成当日账户视图
-> 运行事后风险检查
-> 对账目标/预期/实际持仓
-> 风险允许时根据当日收盘目标生成T+1出站订单（如有信号）
-> 发布日报与不可变产物
```

因此一个完整信号周期跨两个日运行：T日运行生成订单，T+1日运行执行订单。没有成交的交易日仍
必须运行，用于T+1可卖数量投影、收盘估值、高水位、风险检查和日报。

## 共享估值

M3E和M4A共同调用`value_account_at_close`。估值继续满足：

```text
total_equity_fen = cash_fen + market_value_fen
total_pnl_fen = total_equity_fen - initial_cash_fen
total_pnl_fen = realized_pnl_fen + unrealized_pnl_fen
```

当日有Bar时使用当日收盘价；停牌或缺少当日Bar时使用最近收盘价；没有任何可用价格时失败。
账户投影视图会在到期日释放T+1锁定数量，但不会改写父账本文件。

## 风险策略

V1在账户更新和收盘估值后运行六项确定性检查：

```text
CASH_NONNEGATIVE
MINIMUM_CASH_WEIGHT                 默认 >= 2%
MAXIMUM_SINGLE_POSITION_WEIGHT      默认 <= 25%
MAXIMUM_POSITION_COUNT              默认 <= 10
MAXIMUM_DRAWDOWN                    默认 <= 10%
PNL_CONSERVATION
```

每项保存观察值、阈值、作用范围、证券ID、`PASS/BREACH`和说明。任一检查突破时，当日日报标记
`ATTENTION`，并阻止根据当日信号生成下一交易日订单；风险模块不修改因子值、账户余额或持仓。

V1是事后风险观察和下一信号阻断，还没有逐订单盘前风险审批。逐订单`PASS/REJECT/SCALE`属于M4B。

## 持仓对账

执行日对每只相关股票同时保存：

```text
target_quantity    # 订单计划目标
expected_quantity  # 开盘持仓 + Broker已成交数量变化
actual_quantity    # 账户账本实际数量
```

状态定义：

- `MATCHED`：实际等于预期且达到目标；
- `EXECUTION_DEVIATION`：账户正确反映Broker，但停牌、涨跌停或其他拒绝导致未达到目标；
- `ACCOUNT_MISMATCH`：账户数量不等于Broker推导数量，整日禁止发布。

执行偏差可以进入日报并保留结构化原因；账户不一致是账本完整性错误，不能只发告警继续运行。

## 可恢复状态

每个日运行在`paper_run_journals/{daily_run_id}`保存不可变请求、当前状态和追加历史：

```text
STARTED
EXECUTION_PROCESSED
ACCOUNT_READY
VALUED
RISK_CHECKED
RECONCILED
SIGNAL_PROCESSED
PUBLISHED
FAILED
```

`FAILED`同时保存`attempt`、`last_completed_state`和错误。重试使用同一请求与稳定子产物ID；已完成的
Broker、账户或订单构建器执行幂等复用，然后继续剩余阶段。相同`daily_run_id`不能换请求重跑。

## 不可变产物

```text
paper_daily_runs/{daily_run_id}/
  valuation_positions.parquet
  risk_checks.parquet
  position_reconciliation.parquet
  daily_report.json
  manifest.json
```

Manifest绑定样本、限价、父日运行、入站订单、Broker、当前有效账户账本、出站订单、请求、代码提交
和所有文件哈希。`account_update_applied`区分“本日创建新账本”和“无成交日沿用父账本”。

## 当前边界

- M4A只冻结了三个连续真实交易日，还不是完整区间的每日运行；
- 没有逐订单盘前风险拒绝或缩量；
- 没有独立现金/持仓外部券商对账源，当前对账对象是Broker结果与内部账户账本；
- 没有通知、调度器、节假日自动唤醒和人工审批界面；
- 没有分红送转等公司行动。
