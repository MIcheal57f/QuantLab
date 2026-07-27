# M4A：可恢复每日模拟交易运行审核

## 一句话结果

系统已把同一策略按真实交易日拆成三个独立日运行：5月20日收盘生成次日订单，5月21日执行并更新
完整账户，5月22日无成交但继续估值、完成T+1解锁、风险检查和日报。每日模拟没有重写余额、持仓
或估值算法。

## 正式运行链

```text
代码提交: eb8ebc70fc4e0709877ecab4e2dd97ba4fbabd21
账户: paper-account-v1
初始资金: 1,000,000.00元
样本: csi300-dev-20240520-m1j
限价: csi300-dev20-2024-limits-m3c
风险阈值: 现金>=2%，单股<=25%，持仓<=10只，回撤<=10%
```

| 交易日 | 入站订单 | 账户更新 | 出站订单 | 权益 | 可卖/锁定 | 风险 | 对账 |
|---|---|---|---|---:|---:|---|---|
| 2024-05-20 | 无 | 否 | 5月21日订单 | 1,000,000.00元 | 0 / 0 | 6项通过 | 无执行 |
| 2024-05-21 | 5笔 | 是，5笔成交 | 无 | 1,004,499.96元 | 0 / 62,600 | 6项通过 | 5只全部匹配 |
| 2024-05-22 | 无 | 否，沿用父账本 | 无 | 1,011,598.96元 | 62,600 / 0 | 6项通过 | 无执行 |

三个权益值与M3E同日期`daily_values`完全一致。5月22日没有伪造账户流水；同一个5月21日账户账本
在新日期投影后，可卖数量从0变为62,600，成本、现金和总数量不变。

## 日切与订单时间

5月20日运行只读取当日目标和收盘账户，发布：

```text
outgoing_order_plan_id: paper-20240520-m4a-orders
next_execution_date: 2024-05-21
signal_status: ORDER_GENERATED
```

5月21日运行必须把这个ID作为`incoming_order_plan_id`，不能换成其他订单。Broker继续按次日开盘价、
5bp不利滑点、佣金和印花税规则执行。5笔成交后现金56,252.96元，持仓收盘市值948,247.00元，
当日未实现盈利4,499.96元，总权益1,004,499.96元。

## 风险与持仓对账

三天共18条风险记录，全部`PASS`。5月21日最大单股收盘权重19.245795%，低于25%上限；现金权重
5.600096%，高于2%下限。固定测试验证现金、集中度和回撤可同时产生`BREACH`，风险突破会阻止
下一信号订单，不能修改已有账户或因子。

执行日对5只股票逐一保存目标、Broker预期和账户实际数量，全部`MATCHED`。固定测试另外区分：

- Broker拒绝导致目标未达到：`EXECUTION_DEVIATION`，保留拒绝原因；
- 账户数量不等于Broker推导结果：`ACCOUNT_MISMATCH`，禁止发布当日日报。

## 故障恢复

每个真实日运行保存8条成功状态历史：

```text
STARTED
EXECUTION_PROCESSED
ACCOUNT_READY
VALUED
RISK_CHECKED
RECONCILED
SIGNAL_PROCESSED
PUBLISHED
```

固定故障注入在`EXECUTION_PROCESSED`后中断。第一次尝试留下`FAILED`且账户阶段没有执行；第二次尝试
复用稳定Broker ID，继续完成账户、估值、风险、对账和发布，最终Manifest记录`attempt=2`。

三个真实日运行第二次调用均返回`idempotent_reuse=true`。

## 不可变产物

每个交易日发布：

```text
paper_daily_runs/{daily_run_id}/
  valuation_positions.parquet
  risk_checks.parquet
  position_reconciliation.parquet
  daily_report.json
  manifest.json

paper_run_journals/{daily_run_id}/
  request.json
  state.json
  history.jsonl
```

关键身份：

```text
2024-05-20 Manifest content hash:
af27ddb78d0cc7f02a4380109048df9785221b45c5c4218d97ed678015428124
Manifest file SHA-256:
8c67bf829c783a24e23a84bade8e5831c8fde7f0666bd1d51a1f75a9721c878e

2024-05-21 Manifest content hash:
2fedd4e522b8213470fb886c143e007e8727d180612cd2b083315f3b0444c0be
Manifest file SHA-256:
1655f5c13b9cf3abe52e99cb05b044531c66f83ee274379d25d3ae698db42930

2024-05-22 Manifest content hash:
8e44aa7729de022ebcc645143d7e87416e505d1b14d7cd3b079d0e9145819595
Manifest file SHA-256:
a3784b88ba8164aebff18d70156384c1bfbe72091ef39290a011619db4ce9d2d
```

## 验证

```text
Ruff: passed
Formatting: passed
All tests: 204 passed
Total coverage: 90%
daily_run.py coverage: 87%
valuation.py coverage: 88%
Focused M3E/M4A tests: 15 passed with real PyArrow
Signal and T+1 execution separation: passed
No-trade account continuity and T+1 release: passed
Post-trade risk breach and signal block: passed
Target/expected/actual position reconciliation: passed
Broker-stage failure and second-attempt recovery: passed
Immutable file tamper detection: passed
Three identical real reruns: idempotent reuse passed
```

## 当前边界

- M4A只有事后风险监测和下一信号阻断，没有逐订单盘前风险审批；
- 目前只连续运行三个真实交易日，尚未覆盖整个24日样本；
- 持仓对账是内部Broker与账户账本对账，尚无外部券商快照；
- 没有调度、通知、人工审批或失败告警渠道；
- 没有公司行动。

## 下一步

进入M4B盘前订单风险门：在订单计划和Broker之间发布逐订单风险决策，至少覆盖单笔金额、预计现金、
目标集中度、最大持仓数和T+1可卖约束，明确`PASS/REJECT/SCALE`语义。Broker只能消费风险批准后的
订单，风险拒绝必须进入后续持仓偏差和日报，不能静默删除订单。

详细契约见[每日模拟交易运行契约V1](../daily_paper_trading_contract_v1.md)，决策见
[ADR-022](../adr/ADR-022-one-session-recoverable-paper-run.md)。
