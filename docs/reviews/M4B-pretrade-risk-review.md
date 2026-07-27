# M4B：强制盘前订单风险闸门审核

## 一句话结果

系统已在订单计划与Broker之间加入不可绕过的盘前风险审批。正常策略5笔订单全部通过并复现原成交；
严格单笔10万元上限使5笔订单全部按100股缩量，Broker只成交批准的32,800股，账户完整记账并在日报中
保留5条目标执行偏差。风险控制已经约束成交，不是余额计算或事后提示。

## 正式运行身份

```text
实现提交: 1dd0d5b22ffc3f62e57520bb5a5022ad76102639
正式根目录: runtime/m4b-final
样本: csi300-dev-20240520-m1j
限价: csi300-dev20-2024-limits-m3c
正常账户: paper-account-m4b
严格账户: paper-account-m4b-strict
初始资金: 1,000,000.00元
```

## 正常日链

| 交易日 | 风险/成交 | 现金 | 总数量（可卖/锁定） | 权益 | 状态 |
|---|---|---:|---:|---:|---|
| 2024-05-20 | 生成5笔订单，5笔`PASS` | 1,000,000.00元 | 0（0/0） | 1,000,000.00元 | PASS |
| 2024-05-21 | Broker成交5笔62,600股 | 56,252.96元 | 62,600（0/62,600） | 1,004,499.96元 | PASS |
| 2024-05-22 | 无订单，完成T+1解锁 | 56,252.96元 | 62,600（62,600/0） | 1,011,598.96元 | PASS |
| 2024-05-23 | 无订单，连续收盘估值 | 56,252.96元 | 62,600（62,600/0） | 1,002,084.96元 | PASS |

正常审批指标：

```text
requested_quantity: 62,600
approved_quantity: 62,600
passed/scaled/rejected: 5 / 0 / 0
minimum_cash_fen: 2,000,000
projected_cash_fen: 5,340,011
```

风险使用不利滑点与预计费用，所以预计现金53,400.11元比实际成交后现金56,252.96元更保守。
Broker Manifest记录：

```text
order_input_method: PRETRADE_RISK_APPROVED_BATCH
parent_pretrade_risk_id: paper-20240520-m4b-pretrade-risk
filled_quantity: 62,600
gross_buy_notional: 943,464.00元
fees: 283.04元
```

## 严格缩量链

单笔金额上限从25万元改为10万元，其余策略和成本假设保持一致：

| 证券 | 请求数量 | 批准数量 | 决定 | 原因 |
|---|---:|---:|---|---|
| 600176.SH | 14,900 | 7,800 | SCALE | MAXIMUM_SINGLE_ORDER_NOTIONAL |
| 002938.SZ | 6,800 | 3,500 | SCALE | MAXIMUM_SINGLE_ORDER_NOTIONAL |
| 601838.SH | 12,000 | 6,300 | SCALE | MAXIMUM_SINGLE_ORDER_NOTIONAL |
| 601766.SH | 26,800 | 14,100 | SCALE | MAXIMUM_SINGLE_ORDER_NOTIONAL |
| 600309.SH | 2,100 | 1,100 | SCALE | MAXIMUM_SINGLE_ORDER_NOTIONAL |

严格审批合计批准32,800股。Broker成交金额493,082.00元、费用147.93元，账户日终现金506,770.07元。
账户实际数量与Broker批准成交完全一致，因此没有`ACCOUNT_MISMATCH`；相对原订单目标的5只股票均未达到目标，
所以日报保存5条`EXECUTION_DEVIATION`并标记`ATTENTION`。

## 强制性与防绕过

已固定验证：

- 风险父订单内容哈希必须等于Broker父订单；
- Broker成本假设必须等于审批成本假设；
- 风险启用的入站订单没有风险ID时，请求直接无效；
- 当前风险ID必须等于父日出站风险ID；
- 风险审批必须绑定同一执行日和策略；
- 风险日链不能在后续日期降级到直接Broker输入；
- Broker保留风险拒绝行，但上游拒绝行不能成交；
- 缩量只能向下取整到100股；关闭缩量时整笔拒绝。

## 完整链路证据

M4B没有只计算余额。正式执行日同时发布并相互绑定：

```text
OrderPlan
PreTradeRisk risk_decisions / broker_orders
Broker execution_outcomes
Account cash / positions / pending settlements / snapshot
daily valuation
post-trade risk checks
target / expected / actual reconciliation
daily report
recovery journal
```

正常链执行日对账5只股票全部`MATCHED`。严格链账户也严格匹配Broker，但保留5条相对目标的执行偏差。
5月22日无成交仍完成62,600股T+1解锁、收盘估值、风险检查和日报，没有伪造零成交账户账本。

## 兼容性与恢复

新增字段在风险关闭时不进入规范化JSON。现有M4A的4个日运行、旧Broker与旧账户账本已用新代码加载，
原请求哈希、Broker内容哈希和每日父链内容哈希全部保持有效。

正式正常链4天与严格链2天均使用相同请求重跑，6次全部返回`idempotent_reuse=true`。风险、Broker、账户、
日报和恢复状态没有重复应用或重新发布。

## 不可变身份

```text
正常风险 Manifest content hash:
b788e4f309e987fd489a015ac36cb110193a350f564ffa3714c69359e13f0629
Manifest file SHA-256:
b5f129ba143c7997f8b756e73ebac1a6344ce514192ce06fb0ebb8d5353c409b

严格风险 Manifest content hash:
093cb1ed65ad3d4749e249cb090301a893dfbd2876453f804ac1850e9f145017
Manifest file SHA-256:
87ee226ae7d7d37674a7f84f26ecbc908cc06eb8021edeee40f5b180611dd3b0

正常执行日 Manifest content hash:
e23276b43405b09105cdd22029ee44b5a0e2d120429c1e9a11ff0ce33122d989
Manifest file SHA-256:
d51f698ac84218feb2421942eff40500aaba0ca20224068d3eadeb8523b030bb

严格执行日 Manifest content hash:
492468b14255daa5cf4a3d1d1ae973fd4604a348285920b7a523016d61c07d00
Manifest file SHA-256:
b2cdc9651470443b9762e52fc958a547203f7d23d6e6cc834cb8812243e3414e
```

## 验证

```text
Ruff: passed
Formatting: passed
All tests: 219 passed
Total coverage: 90%
pretrade_risk.py coverage: 91%
broker.py coverage: 90%
daily_run.py coverage: 85%
Focused M4A/M4B tests: 24 passed
Legacy M4A artifact compatibility: passed
Normal and strict real daily chains: passed
Six exact formal reruns: idempotent reuse passed
```

## 当前边界

- 风险只覆盖单笔金额、预计现金、单股权重、持仓数和T+1可卖数量；
- 没有行业暴露、组合Beta、流动性容量和盘中风险；
- 没有外部券商成交与持仓快照，当前对账是内部Broker与账户账本；
- 没有调度、通知和人工审批界面；
- 没有分红送转等公司行动。

## 下一步

M4核心交易闭环已经成立。下一阶段不再扩展技术因子，优先做日终运营与复盘收口：把连续日运行、结构化风险
告警、订单/成交/账户摘要和可导出的持仓对账组织成一个明确的操作入口；随后进行作品集级端到端演示和项目收口。
不引入大型事件总线，也不把本地模拟包装成真实券商交易。

详细契约见[盘前订单风险审批契约V1](../pretrade_risk_contract_v1.md)，决策见
[ADR-023](../adr/ADR-023-enforced-pretrade-risk-gate.md)。
