# M3C：执行限价与Broker模拟成交审核

## 一句话结果

系统已经补齐当前2024真实样本的有界执行限价覆盖表，并把M3B首批5笔T+1买单转换成5条
不可变成交结果。Broker检查执行日状态、涨跌停、滑点、费用和现金，但尚未修改账户。

## 执行限价产物

```text
限价产物ID: csi300-dev20-2024-limits-m3c
规则版本: CN_A_SHARE_2024_V1
代码提交: ca268f055d87cd8cd9362e479ac413fff62cd723
父样本: csi300-dev-20240520-m1j
日期: 2024-03-01至2024-06-21
总行数: 1,500
沪深主板: 1,200
创业板: 300
风险警示: 0
停牌: 0
不支持: 0
观察价格越界: 0
第二次相同运行: idempotent_reuse=true
```

BaoStock原始`limit_up/limit_down`仍然全部为空。限价产物是独立推导覆盖表，没有回写或伪装成
供应商显式字段。当前20只证券均在2023年前上市；创业板300行使用20%，其余主板行使用10%。

## 真实Broker结果

```text
Broker运行ID: first-rebalance-broker-m3c
父订单计划: first-rebalance-orders-m3b
执行日: 2024-05-21
滑点: 5bp，不利方向
佣金: 3bp，每笔最低5元
卖出印花税: 5bp
输入订单: 5
成交: 5
拒绝: 0
跳过: 0
成交数量: 62,600股
买入金额: 943,464.00元
佣金: 283.04元
暂算剩余现金: 56,252.96元
账户修改: false
第二次相同运行: idempotent_reuse=true
```

成交明细：

| 顺序 | 股票 | 数量 | T+1开盘 | 涨停/跌停 | 成交价 | 金额 | 佣金 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | 600176.SH | 14,900 | 12.60 | 13.94 / 11.40 | 12.61 | 187,889.00 | 56.37 |
| 2 | 002938.SZ | 6,800 | 27.72 | 30.54 / 24.98 | 27.73 | 188,564.00 | 56.57 |
| 3 | 601838.SH | 12,000 | 15.78 | 17.38 / 14.22 | 15.79 | 189,480.00 | 56.84 |
| 4 | 601766.SH | 26,800 | 7.07 | 7.79 / 6.37 | 7.07 | 189,476.00 | 56.84 |
| 5 | 600309.SH | 2,100 | 89.51 | 98.81 / 80.85 | 89.55 | 188,055.00 | 56.42 |

本批只有买单，因此卖出印花税为0。暂算现金严格等于初始现金减买入金额和佣金，但只有后续
账户账本可以把它发布为正式现金余额。

## 拒绝语义测试

真实首批订单没有触发拒绝。手工场景已覆盖：

```text
上游订单拒绝 -> SKIPPED / UPSTREAM_*
执行日状态缺失 -> REJECTED / MISSING_DAILY_STATUS
停牌 -> REJECTED / SUSPENDED
执行日日线缺失 -> REJECTED / MISSING_EXECUTION_BAR
限价不支持 -> REJECTED / PRICE_LIMIT_UNAVAILABLE
涨停开盘买入 -> REJECTED / LIMIT_UP_BUY_BLOCKED
跌停开盘卖出 -> REJECTED / LIMIT_DOWN_SELL_BLOCKED
费用后现金不足 -> REJECTED / INSUFFICIENT_CASH_AFTER_COSTS
```

测试还验证了主板风险警示5%、创业板风险警示20%、价格档位四舍五入、滑点不越过观察日
高低价、卖单先于买单、最低佣金、卖出印花税和非成交不改变暂算现金。

## 验证

```text
Ruff: passed
Formatting: passed
All tests: 176 passed
Coverage: 92%
price_limits.py coverage: 90%
broker.py coverage: 90%
Execution module focused tests: 17 passed
Immutable file tamper detection: passed
Parent sample identity check: passed
Second identical real runs: idempotent reuse passed
```

关键身份：

```text
Price-limit manifest content hash:
0511381b7ab2e8fee4aae878263ba111229402a275df153bbd4052d0bc0d1176

Price-limit manifest file SHA-256:
8a307f5e27d6899e74665b43aff180efea2d4f743b4e5a88ce3dd3a258111e00

Broker manifest content hash:
e79021705e043cdc17e917f26cb27318c25c46fac96aa77d5c23832fe19be059

Broker manifest file SHA-256:
b1493344c36355ed1a1defe36eabcec0299429408cfac542d51412d90d12aa53
```

## 当前边界

- 限价规则只支持有界2024长期上市样本，不是完整历年A股规则库；
- 没有独立显式限价数据源，当前只完成规则推导与日线区间交叉检查；
- 日频开盘模型不模拟队列、流动性、部分成交或盘中撤单；
- 佣金暂时吸收未单列的交易经手、证管和过户费用；
- 成交结果尚未入账，没有正式持仓、成本和T+1可卖数量；
- 尚未逐日推进其余调仓，也没有净值、回撤、Sharpe或换手率。

## 下一步

进入M3D账户账本：幂等应用成交、更新整数分现金和持仓、设置买入股票次日才可卖、完成账户
守恒检查并发布日终快照。之后再把目标、订单、Broker和账本串成逐日历史回放循环。

详细契约见[执行限价覆盖表契约V1](../execution_price_limit_contract_v1.md)和
[Broker模拟执行契约V1](../broker_simulation_contract_v1.md)。边界决策见[ADR-018](../adr/ADR-018-bounded-price-limit-derivation.md)
与[ADR-019](../adr/ADR-019-broker-outcomes-before-account-ledger.md)。
