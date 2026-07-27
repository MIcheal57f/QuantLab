# 模拟交易日终运营包契约 V1

## 目的

M4C把M4A/M4B的单日运行组织成一个面向操作人员的入口。它不重写订单、成交、账户或估值算法，
而是自动解析父日状态，调用完整日运行，然后发布可审计的运营摘要、分级告警和CSV持仓对账。

```text
高层运营请求
-> 自动解析父日订单 / 风险审批 / 有效账户 / 策略
-> DailyPaperRunBuilder
-> 订单 / 风险 / Broker / Account / 估值 / 事后风险 / 对账 / 日报
-> 运营摘要 / 告警 / CSV对账 / Manifest
```

## 高层请求

```text
operations_id
daily_run_id
trading_date
parent_sample_id
parent_price_limit_id
account_id
initial_cash_fen
signal_target_portfolio_id       # 可空
parent_daily_run_id              # 首日可空
override_parent_policies         # 默认 false
risk_policy
pretrade_risk_policy
code_commit
```

调用方不再填写`incoming_order_plan_id`、`incoming_pretrade_risk_id`或`parent_account_ledger_id`。
这些ID只能从父日Manifest确定性解析，避免手工把不属于同一父链的产物拼在一起。

## 父日解析

存在父日时，运营层解析：

```text
incoming_order_plan_id    = parent.outgoing_order_plan.artifact_id
incoming_pretrade_risk_id = parent.outgoing_pretrade_risk.artifact_id
parent_account_ledger_id  = parent.account_ledger.artifact_id
```

空引用保持为空。解析后的`DailyPaperRunRequest`仍由M4B校验下一共同交易日、账户、订单、风险和样本父链，
运营层不能绕过底层契约。

## 策略继承

默认`override_parent_policies=false`：

- 首日使用运营请求中的事后风险和盘前风险策略；
- 后续日期从父日请求继承两套策略；
- 有父日且未开启覆盖时，请求只能保留默认策略字段，禁止携带看似生效但实际被忽略的非默认值。

需要从某日开始显式换策略时，必须设置`override_parent_policies=true`并提供新策略。若当日有入站风险审批，
M4B仍要求新策略与不可变审批完全一致，因此不能在成交前临时改变已批准订单的成本或阈值。

## 运营报告

`operations_report.json`完整嵌入当日日报，并增加：

```text
daily_state / daily_attempt
incoming_pretrade summary
outgoing_pretrade summary
execution summary
alert_count by severity
action_required
operations_status
next_action
```

盘前摘要包含通过、缩量、拒绝、请求数量、批准数量和预计现金。成交摘要包含输入/成交/拒绝/跳过笔数、
成交数量、买卖金额和费用。账户现金、持仓市值、总权益、T+1数量和盈亏继续来自正式当日日报。

## 告警

`alerts.parquet`固定列为：

```text
operations_id
trading_date
severity             INFO / WARNING / CRITICAL
category
code
listing_id
message
source_artifact_id
```

V1生成：

- `INFO / RECOVERY / DAILY_RUN_RECOVERED`：日运行在第二次或以后尝试发布；
- `WARNING / PRETRADE_RISK / PRETRADE_SCALE|REJECT`：出站订单被盘前缩量或拒绝；
- `CRITICAL / POST_TRADE_RISK / {check_name}`：收盘事后风险突破；
- `WARNING / RECONCILIATION / EXECUTION_DEVIATION`：账户正确反映成交但未达到目标；
- `CRITICAL / RECONCILIATION / ACCOUNT_MISMATCH`：账户与Broker预期不一致。

已发布的每日运行不允许账户错账，因此最后一种告警是防御性契约；正常情况下底层会先禁止日报发布。

## 操作状态与下一动作

```text
CLEAR             没有WARNING或CRITICAL
REVIEW_REQUIRED   至少一条WARNING或CRITICAL
```

`next_action`定义：

```text
EXECUTE_APPROVED_ORDERS   已生成且批准次日订单
ADVANCE_NEXT_SESSION      无待执行订单，可推进下一共同交易日
REVIEW_REQUIRED           有缩量、拒绝或执行偏差需要复核
REVIEW_RISK_BREACH        事后风险突破且下一信号被阻断
```

`REVIEW_REQUIRED`不会篡改已经批准的订单，也不伪造人工审批结果。当前仍由操作者决定何时发起下一日运行。

## CSV持仓对账

`position_reconciliation.csv`逐行导出底层目标/预期/实际持仓对账。执行日可以直接查看：

```text
target_quantity
expected_quantity
actual_quantity
target_difference
account_difference
status
reason
```

无入站订单日只发布表头和零行，不伪造对账记录。完整Parquet对账仍保存在每日运行产物中。

## 不可变产物

```text
paper_operations/{operations_id}/
  operations_report.json
  alerts.parquet
  position_reconciliation.csv
  manifest.json
```

Manifest绑定高层请求、请求哈希、解析后的完整日请求、每日运行Manifest内容哈希和文件哈希。
相同`operations_id`只能复用完全相同的请求、解析结果和每日运行；文件或父日Manifest变化时加载失败。

日运行可能先成功、运营包后失败。重试会幂等复用同一日运行，再继续发布运营包，不会重复成交或记账。

## 当前边界

- 没有调度器、节假日唤醒、消息通知或Web操作台；
- `REVIEW_REQUIRED`是结构化状态，不是电子审批工作流；
- 没有外部券商持仓和成交文件，当前CSV对账基于内部Broker与账户；
- 没有跨账户、跨策略聚合看板；
- 不处理盘中订单、部分成交和实时风险。
