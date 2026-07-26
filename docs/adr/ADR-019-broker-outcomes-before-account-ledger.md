# ADR-019：Broker只生成执行结果，账户账本随后应用成交

## 状态

已接受，2026-07-27。

## 背景

订单意图还会受T+1停牌、涨跌停、价格变化、滑点、费用和现金约束影响。如果Broker在撮合时
直接修改账户，就难以区分市场拒绝、成交计算和账本入账错误，也无法独立重放同一批成交。

## 决策

Broker按T+1开盘模型对每条意图生成不可变`FILLED`、`REJECTED`或`SKIPPED`结果。它可以维护
批次内暂算现金以拒绝费用后资金不足的买单，但Manifest显式记录`account_mutation=false`。

账户现金、持仓、成本和T+1可卖数量由下一阶段账本读取成交结果后更新。

## 后果

- 订单、市场执行结果和账户变化成为三个独立审计对象；
- 停牌、涨跌停和费用分支可以不依赖账户状态机单独测试；
- 同一成交产物能够幂等入账，但账本仍需实现去重和守恒校验；
- `provisional_cash_after_fills_fen`不能当作正式账户余额。

## 证据

- [Broker模拟执行契约V1](../broker_simulation_contract_v1.md)
- [ADR-017](ADR-017-plan-orders-before-broker-execution.md)
- [M3C审核](../reviews/M3C-broker-simulation-review.md)
