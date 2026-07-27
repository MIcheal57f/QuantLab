# M3D：完整账户账本与T+1结算审核

## 一句话结果

系统已经把M3C首批5笔真实成交应用为完整账户状态：现金、持仓、成本基础、可卖/锁定数量、
待结算记录和逐笔流水同时发布并守恒。账户不是只得到一个剩余余额。

## 真实账户产物

```text
账户账本ID: first-rebalance-account-m3d
代码提交: aded859d920b96cc854fa234a41aa6dd72f0bcb9
父Broker: first-rebalance-broker-m3c
父账户账本: 无，100万元空仓启动
账户: paper-account-v1
执行日: 2024-05-21
成交: 5笔买入
持仓: 5只
总数量: 62,600股
当日可卖: 0股
当日锁定: 62,600股
下一结算日: 2024-05-22
已实现盈亏: 0.00元
第二次相同运行: idempotent_reuse=true
```

## 现金与成本守恒

```text
开盘现金                         1,000,000.00元
- 买入成交金额                    943,464.00元
- 买入佣金                            283.04元
= 日终现金                         56,252.96元

日终持仓成本基础                  943,747.04元
+ 日终现金                         56,252.96元
= 初始账户账面金额              1,000,000.00元
```

这里的持仓成本包含买入佣金，但不是执行日收盘市值。M3D没有用成本加现金冒充策略净值。

## 日终持仓

| 股票 | 数量 | 可卖 | 锁定 | 成本基础 | 每股平均成本 |
|---|---:|---:|---:|---:|---:|
| 600176.SH | 14,900 | 0 | 14,900 | 187,945.37元 | 12.613783元 |
| 002938.SZ | 6,800 | 0 | 6,800 | 188,620.57元 | 27.738319元 |
| 601838.SH | 12,000 | 0 | 12,000 | 189,536.84元 | 15.794737元 |
| 601766.SH | 26,800 | 0 | 26,800 | 189,532.84元 | 7.072121元 |
| 600309.SH | 2,100 | 0 | 2,100 | 188,111.42元 | 89.576867元 |

5条待结算记录分别绑定原Broker订单序号，全部在2024-05-22可用。对该日期生成订单账户视图时，
总数量仍为62,600股，可卖数量变为62,600股；原2024-05-21快照仍保持全部锁定，没有被修改。

## 卖出与盈亏语义

真实首批成交只有买入，因此本批已实现盈亏为0。固定测试场景验证：

- 次日先产生`T1_RELEASE`持仓流水，再允许卖出；
- 部分卖出按移动平均总成本分摊，剩余数量与成本继续守恒；
- 卖出净现金已扣佣金和印花税，减去分摊成本后形成已实现盈亏；
- 全部卖出后持仓数量和成本基础同时归零；
- 超过总数量或可卖数量的卖出整批失败；
- 非成交结果不产生现金或持仓流水。

## 不可变文件

```text
account_ledgers/first-rebalance-account-m3d/
  cash_ledger.parquet              5行
  position_ledger.parquet          5行
  positions.parquet                5行
  pending_settlements.parquet      5行
  account_snapshot.json            1份
  manifest.json
```

关键身份：

```text
Manifest content hash:
bc031e622525fe8def3b91d4d7e356c865bf59af4a778013c7113da3ebc85928

Manifest file SHA-256:
6f6ae9644eb4007e555ca66eff8a839acc63e124b2642dfb50fa1cc8f2219bc3

Account snapshot content hash:
71f3090a450434a191f47371c9e1387d96123e4f49d8d7149a366f3b54ba581c

Account snapshot file SHA-256:
717467e632fbee6792f6c31e2c1319805e6cd2d4f902a7ff15a7b40fa36bdbe7
```

## 验证

```text
Ruff: passed
Formatting: passed
All tests: 189 passed
Coverage: 91%
account_ledger.py coverage: 85%
Account-ledger focused tests: 13 passed with real PyArrow
Cash conservation: passed
Position quantity conservation: passed
Cost-basis conservation: passed
T+1 lock and projection: passed
Parent account identity check: passed
Duplicate Broker rejection: passed
Immutable file tamper detection: passed
Second identical real run: idempotent reuse passed
```

## 当前边界

- 账户已正式更新，但尚未按每日收盘价估值；
- 成本基础不是市值，已实现盈亏不包含未实现盈亏；
- 当前真实产物只应用了第一次调仓，卖出逻辑由固定测试验证；
- 没有分红送转、利息、融资融券或公司行动账本事件；
- 尚未生成每日净值、收益率、最大回撤、Sharpe和换手率；
- 后续每日状态机必须在无成交日也处理到期T+1结算。

## 下一步

进入M3E逐日历史回放与估值：用同一交易日时钟串联目标、订单、Broker和账户账本，按收盘价发布
每日账户市值与净值，再计算收益率、交易成本、换手率、最大回撤和Sharpe Ratio。不能把当前
单日账面成本变化直接当作回测收益。

详细契约见[账户账本与T+1结算契约V1](../account_ledger_contract_v1.md)，决策见
[ADR-020](../adr/ADR-020-account-ledger-conservation-and-t1.md)。
