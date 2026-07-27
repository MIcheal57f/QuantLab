# M3E：日频历史回放与绩效审核

## 一句话结果

系统已在真实BaoStock样本上完整回放5次调仓：目标组合经过订单、Broker和账户账本后按每日收盘价
估值，并发布收益、回撤、Sharpe、换手率、费用和盈亏归因。链路验证通过，但这段样本的策略收益
为负，不能宣称策略有效。

## 正式回放产物

```text
回测ID: three-factor-top5-replay-m3e
代码提交: 6d4967b5d7209591ef67259928584391d09bdfcf
父目标组合: three-factor-top5-weekly-m3a
父执行限价: csi300-dev20-2024-limits-m3c
账户: paper-account-v1
区间: 2024-05-20 至 2024-06-21
共同交易日: 24
调仓周期: 5
成交: 37笔
拒绝/跳过: 0/0
第二次相同运行: idempotent_reuse=true
```

每次调仓均生成独立订单、Broker和账户账本产物。第一批买入在2024-05-21锁定，并在
2024-05-22的每日持仓视图中全部变为可卖；后续订单继续从父账户状态规划，而不是每次用100万元
重新开始。

## 真实绩效结果

| 指标 | 结果 |
|---|---:|
| 初始权益 | 1,000,000.00元 |
| 最终现金 | 57,953.46元 |
| 最终持仓市值 | 902,884.00元 |
| 最终权益 | 960,837.46元 |
| 区间收益率 | -3.916254% |
| 年化收益率 | -35.448916% |
| 年化波动率 | 11.996830% |
| Sharpe Ratio | -3.588091 |
| 最大回撤 | 5.215145% |
| 累计双边换手率 | 5.485672 |
| 平均单次调仓换手率 | 1.097134 |
| 总交易成本 | 2,779.54元 |

年化指标来自23个日收益间隔，只用于证明公式和产物链路。样本太短，不能外推长期表现。最高权益
1,011,598.96元出现在2024-05-22；最大回撤点为2024-06-13，权益958,842.61元。

## 费用与盈亏归因

```text
佣金                         1,660.63元
印花税                       1,118.91元
总交易成本                   2,779.54元

累计已实现盈亏             -18,238.71元
期末未实现盈亏             -20,923.83元
= 期末总盈亏               -39,162.54元
= 期末权益 - 初始权益      -39,162.54元
```

费用已经进入Broker现金变化、成本基础和卖出净现金；回测层没有按换手率重复扣费。所有115条真实
日持仓记录都有当日收盘价，因此正式样本未触发停牌价格沿用；固定测试已覆盖最近收盘价沿用以及
完全缺失估值价格时拒绝运行。

## 调仓审计

| 信号日 | 执行日 | 成交 | 买入金额 | 卖出金额 | 成本 | 双边换手率 |
|---|---|---:|---:|---:|---:|---:|
| 2024-05-20 | 2024-05-21 | 5 | 943,464.00元 | 0.00元 | 283.04元 | 0.943464 |
| 2024-05-27 | 2024-05-28 | 9 | 760,251.00元 | 759,002.00元 | 839.80元 | 1.513053 |
| 2024-06-03 | 2024-06-04 | 7 | 371,828.00元 | 373,495.00元 | 424.61元 | 0.757547 |
| 2024-06-11 | 2024-06-12 | 7 | 369,209.00元 | 363,457.00元 | 414.94元 | 0.757539 |
| 2024-06-18 | 2024-06-19 | 9 | 732,313.00元 | 741,844.00元 | 817.15元 | 1.514070 |

双边换手率可以超过1，因为同一调仓同时统计卖出旧持仓和买入新持仓。每次分母都是前一交易日
收盘权益，不是期初固定资金，也不是成交后的权益。

## 不可变文件

```text
backtests/three-factor-top5-replay-m3e/
  daily_values.parquet          24行
  daily_positions.parquet      115行
  rebalance_events.parquet       5行
  performance_summary.json       1份
  manifest.json
```

关键身份：

```text
Manifest content hash:
cc50986802e593a5953361b8ca7e09ef554afc869077531ea569bfcd9decde6f

Manifest file SHA-256:
c0b68ec8f4ba63257a4440515e77dc47a20d9770db897de9e2b77abe1c8435ce

Daily values SHA-256:
527881eeadbe85ac84981ffba7872c90c7d5e68f3feaa722f52d09d0638972a7

Daily positions SHA-256:
40b8a3c18cf19b7e85f9452e12f928b2333f9cbbba35240955a721e09ad1d9af
```

## 验证

```text
Ruff: passed
Formatting: passed
All tests: 194 passed
Coverage: 91%
daily_replay.py coverage: 86%
Focused M3E tests: 5 passed with real PyArrow
Daily close valuation and carry-forward: passed
T+1 daily sellability projection: passed
Daily/cumulative return and drawdown: passed
Sharpe and annualized volatility: passed
Prior-close turnover denominator: passed
Realized + unrealized PnL conservation: passed
Missing valuation price rejection: passed
Immutable file tamper detection: passed
Second identical real run: idempotent reuse passed
```

## 当前边界

- 真实区间只有24个交易日和20只开发股票，不能用于策略显著性判断；
- 没有基准、超额收益、行业归因或容量评估；
- 尚未处理分红送转等公司行动，扩大历史区间前必须补齐；
- 回放一次跑完整区间，尚未实现每天只推进一次的模拟交易运行状态；
- 尚未发布盘前/盘后风险检查、持仓对账和每日报告。

## 下一步

M3组合构建与回测链路至此完成。下一步进入M4A每日模拟运行编排：把“收盘后读取当日信号、生成
下一交易日订单、模拟成交、更新账户、运行风险检查、持仓对账、发布日报”定义为可重试的一日状态
机。M4不能另写一套余额或持仓算法，必须继续复用M3B-M3E的订单、Broker、账本和估值语义。

详细契约见[日频历史回放与绩效契约V1](../backtest_replay_contract_v1.md)，决策见
[ADR-021](../adr/ADR-021-reuse-execution-chain-for-daily-replay.md)。
