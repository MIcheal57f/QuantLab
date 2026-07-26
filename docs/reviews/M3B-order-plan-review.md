# M3B：账户快照与T+1订单意图审核

## 一句话结果

系统已经把首个真实Top 5目标组合转换成5笔T+1整手买入意图，并绑定账户快照、目标组合、
研究样本和行情父版本。订单只处于`PLANNED`状态，没有被当作成交或账户持仓。

## 真实订单计划

```text
订单计划ID: first-rebalance-orders-m3b
代码提交: c8b6151
父目标组合: three-factor-top5-weekly-m3a
账户: paper-account-v1
信号日: 2024-05-20
执行日: 2024-05-21
初始现金: 1,000,000.00元
当前持仓: 0
目标持仓: 5
计划买单: 5
计划卖单: 0
拒绝订单: 0
预计买入金额: 945,538.00元
成本前预计剩余现金: 54,462.00元
第二次相同运行: idempotent_reuse=true
```

订单明细：

| 顺序 | 股票 | 方向 | 数量 | T日参考收盘价 | 预计金额 |
|---:|---|---|---:|---:|---:|
| 1 | 600176.SH | BUY | 14,900 | 12.67 | 188,783.00元 |
| 2 | 002938.SZ | BUY | 6,800 | 27.76 | 188,768.00元 |
| 3 | 601838.SH | BUY | 12,000 | 15.80 | 189,600.00元 |
| 4 | 601766.SH | BUY | 26,800 | 7.08 | 189,744.00元 |
| 5 | 600309.SH | BUY | 2,100 | 89.83 | 188,643.00元 |

所有数量都是100股整数倍。预计买入金额与剩余现金之和严格等于初始权益，但尚未包含费用、
滑点或T+1价格变化。

## 拒单语义

手工测试覆盖已有持仓需要卖出但`sellable_quantity=0`的情形。订单不会被缩量，而是完整标记：

```text
status = REJECTED
reason = INSUFFICIENT_SELLABLE_QUANTITY
```

该拒绝属于账户快照约束。T+1停牌、涨停不可买和跌停不可卖属于后续Broker拒绝。

## 验证

```text
Ruff: passed
All tests: 162 passed
Coverage: 92%
order_plan.py coverage: 91%
Round-lot validation: passed
Estimated cash conservation: passed
T+1 calendar selection: passed
Structured sellability rejection: passed
Second identical run: idempotent reuse passed
Published file tamper detection: passed in integration tests
```

关键身份：

```text
Manifest content hash:
2d7364cd54401fca2979996eb9971d6eafe92fc3630293c5314aa4ce336c174c

Manifest file SHA-256:
811187acab69e8afee818061bfedc276f7b79a59579474040b6036dadbcb1f30

Request hash:
afa2afd9e2910c83dd6d43aeec8c07a94d46174f172cbbcbaa1e0b83636b2dc5
```

## 当前边界

- 订单未成交，真实持仓仍为空；
- 没有T+1开盘价或滑点模型；
- 没有停牌、涨跌停和成交量检查；
- 没有佣金、最低佣金和卖出印花税；
- 没有成交记录、现金账本和持仓T+1可卖状态更新；
- 只发布了首个调仓日，后续调仓必须由回测状态机逐日推进。

## 下一步

进入M3C：实现Broker Simulator、执行日行情检查、费用模型和成交/拒绝结果。必须先解决历史
涨跌停价的显式数据缺口，不能用目标权重或T日参考价假装T+1一定成交。

详细契约见[账户快照与订单意图契约V1](../order_plan_contract_v1.md)，边界决策见
[ADR-017](../adr/ADR-017-plan-orders-before-broker-execution.md)。
