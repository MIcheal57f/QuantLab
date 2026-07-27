# M4C：模拟交易日终运营与复盘收口审核

## 一句话结果

系统现在可以只凭父日ID推进下一交易日，自动继承订单、风险审批、有效账户和策略，并在完整交易链之后发布
运营报告、分级告警和CSV持仓对账。正常链无告警，严格链在信号日提示5笔缩量、执行日提示5笔目标偏差；
成交、账户、风险和对账全部可见，不是余额摘要。

## 正式运行身份

```text
实现提交: 128bcf1b50118a8456ea73d61ec53d3c3d4d4907
正式根目录: runtime/m4c-final
样本: csi300-dev-20240520-m1j
限价: csi300-dev20-2024-limits-m3c
正常账户: paper-account-m4c
严格账户: paper-account-m4c-strict
初始资金: 1,000,000.00元
```

## 正常运营链

| 交易日 | 自动解析 | 运营摘要 | 告警 | 下一动作 |
|---|---|---|---:|---|
| 2024-05-20 | 首日空账户 | 5笔订单、62,600股全部批准 | 0 | EXECUTE_APPROVED_ORDERS |
| 2024-05-21 | 父订单+父风险 | 成交62,600股、5行对账全匹配 | 0 | ADVANCE_NEXT_SESSION |
| 2024-05-22 | 父账户账本 | 无成交、62,600股T+1解锁 | 0 | ADVANCE_NEXT_SESSION |
| 2024-05-23 | 同一有效账户 | 连续收盘估值与风险检查 | 0 | ADVANCE_NEXT_SESSION |

权益依次为1,000,000.00元、1,004,499.96元、1,011,598.96元和1,002,084.96元，与M4B同日结果一致。
运营层没有重算余额或净值，只嵌入正式当日日报。

## 自动父链证据

5月21日高层请求只包含：

```text
parent_daily_run_id: paper-20240520-m4c
```

解析后的日请求包含：

```text
incoming_order_plan_id: paper-20240520-m4c-orders
incoming_pretrade_risk_id: paper-20240520-m4c-pretrade-risk
parent_account_ledger_id: null
```

5月22日父日没有出站订单，解析结果自动变为：

```text
incoming_order_plan_id: null
incoming_pretrade_risk_id: null
parent_account_ledger_id: paper-20240521-m4c-account
```

因此无成交日沿用真实有效账户，不生成空Broker或伪造账户账本。

## 严格策略与告警

严格信号日设置单笔10万元上限，5笔订单全部`SCALE`到合计32,800股，运营包发布5条：

```text
severity: WARNING
category: PRETRADE_RISK
code: PRETRADE_SCALE
```

严格执行日高层请求没有再次传10万元参数，其请求字段保持默认25万元；解析后的日请求从父日继承为10万元，
随后Broker仍只成交32,800股。执行日账户与Broker一致，但相对原目标存在5条偏差，运营包发布5条：

```text
severity: WARNING
category: RECONCILIATION
code: EXECUTION_DEVIATION
```

两个严格运营日均为`REVIEW_REQUIRED`。信号日告警解释风险批准变化，执行日告警解释最终目标偏差，问题没有
在订单删除、Broker成交或账户余额中被静默吞掉。

## 运营包内容

每个日运行额外发布：

```text
paper_operations/{operations_id}/
  operations_report.json
  alerts.parquet
  position_reconciliation.csv
  manifest.json
```

运营报告同时包含：完整日报、日运行状态和尝试次数、入站/出站盘前摘要、Broker成交摘要、告警计数、
操作状态和下一动作。CSV执行日导出5行目标/预期/实际持仓；无执行日保留表头和零行。

## 错误与恢复证据

- 父日订单、风险和账户只能从Manifest解析，不接受高层手工注入；
- 父策略默认继承，非默认策略变更必须显式开启覆盖；
- 错误Universe数据根会在父Manifest加载时失败，未产生或改写产物；
- 运营文件篡改由Manifest哈希检测；
- 日运行先成功、运营包后重试时，日运行幂等复用；
- 正常4天和严格2天完全重跑时，`daily_run_reused`与`idempotent_reuse`全部为`true`。

## 不可变身份

```text
正常信号日 Operations content hash:
d44edd9da780736f1523a892103eb718d7367e4eca67c80b9702f28a5fc005fd
Manifest file SHA-256:
e4c667734e57c96ac566cc76b2103432d8bc55caf82936cbc6a9c0f11471b321

正常执行日 Operations content hash:
430e159ce40035aacc100b22d1393979eaacd97e692a846efa43f0125965f0c1
Manifest file SHA-256:
2446cd59363ccd908f6e39b25badef33f4fcedd1ace1b1065fa5d9c808501639

严格信号日 Operations content hash:
2f560ba90beb79408e86e615ec023935a21930ba3ee11f5f2f900c7a895442c8
Manifest file SHA-256:
79bf185e0fea311bab6bbeda93ed3b060e15950e4f3372bd9431293541990890

严格执行日 Operations content hash:
d1e089258df8a5196b0f6447ef714d6652c663a0e3befdb9ac4aa0cf45b2b6b2
Manifest file SHA-256:
9d59a2c48a8f862e96dfd6ad4a7f681cde3bf3340c9121bbc6087038af24d4fd
```

## 验证

```text
Ruff: passed
Formatting: passed
All tests: 226 passed
Total coverage: 90%
operations.py coverage: 90%
M4C focused tests: 7 passed
Normal real operations chain: 4 sessions passed
Strict policy inheritance chain: 2 sessions passed
Six exact formal reruns: daily and operations reuse passed
```

## 当前边界

- 没有自动调度、消息通知、人工审批界面或实时监控；
- 没有外部券商持仓/成交文件，当前对账对象仍是内部Broker和账户；
- 没有多账户汇总和权限系统；
- 没有盘中风控、部分成交和撤单；
- 没有公司行动。

## 下一步

M0-M4核心链路已经完整。下一阶段进入作品集级端到端验收与交付：提供一条可复现演示命令、架构与数据流图、
关键产物导航、已知边界和面试讲解材料。除非验收暴露真实缺口，不再扩展因子、规则引擎或交易框架功能。

详细契约见[模拟交易日终运营包契约V1](../paper_operations_contract_v1.md)，决策见
[ADR-024](../adr/ADR-024-parent-resolved-paper-operations.md)。
