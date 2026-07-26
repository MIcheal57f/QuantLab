# M3A：多因子评分与目标组合审核

## 一句话结果

系统已经把三个不可变因子数据集转换为无未来标签依赖的等权综合分，完成稳定排序、
每5个交易日Top 5选股、5%现金预留和不可变目标组合发布。M3A只产生目标权重，尚未产生
订单、成交、账户或回测收益。

## 输入与时间语义

```text
momentum20-forward5-m2a: weight=1, higher_is_better=true
reversal5-forward5-m2d: weight=1, higher_is_better=true
volatility20-forward5-m2e: weight=1, higher_is_better=false
```

组合构建器读取父数据集的`factor_values.parquet`，只暴露因子值、证券身份、日期和
`factor_available_at`。未来收益标签不进入接口，也不决定最后可用信号日。

每个因子先按日执行MAD缩尾和Z-score，再把低波动乘以`-1`统一成“高分更优”。三个输入
权重规范化为各`1/3`，综合分为三个方向调整后Z-score的等权和。

## 真实目标组合验收

```text
目标组合ID: three-factor-top5-weekly-m3a
代码提交: 1fe345b7b2dedf987919e2320d7ac8291fb87081
分析范围: 2024-05-20..2024-06-21
父因子数: 3
源信号行数: 1425
对齐贡献行数: 1425
综合评分行数: 475
公共信号日期: 24
每日公共股票数: 19或20
调仓间隔: 5个公共交易日
成功调仓日期: 5
跳过调仓日期: 0
目标持仓行数: 25
每次持股数: 5
单股目标权重: 19%
持仓权重合计: 95%
现金预留: 5%
最后信号日: 2024-06-21
第二次相同运行: idempotent_reuse=true
```

调仓日期：

```text
2024-05-20
2024-05-27
2024-06-03
2024-06-11
2024-06-18
```

首个目标组合：

| 排名 | 股票 | 综合分 | 目标权重 |
|---:|---|---:|---:|
| 1 | 600176.SH | 0.506779 | 19% |
| 2 | 002938.SZ | 0.428757 | 19% |
| 3 | 601838.SH | 0.425363 | 19% |
| 4 | 601766.SH | 0.390176 | 19% |
| 5 | 600309.SH | 0.388923 | 19% |

这些是目标权重，不代表能够按该价格成交，也不是收益结果。

## 输出产物

```text
factor_score_components.parquet
composite_scores.parquet
target_positions.parquet
rebalance_summary.parquet
manifest.json
```

- 因子贡献表保存原始值、缩尾值、Z-score、方向、权重和加权贡献；
- 综合分表保存所有公共日期的分数、稳定排名和是否入选；
- 目标持仓表只保存实际计划调仓日的Top 5；
- 调仓摘要显式记录非调仓日、成功调仓日、股票数、投资权重和现金权重。

## 验证结果

```text
Ruff: passed
All tests: 159 passed
Coverage: 92%
target_portfolio.py coverage: 89%
Composite score component reconciliation: passed
Target position plus cash weight conservation: passed
Future label isolation: passed
Second identical run: idempotent reuse passed
Published file tamper detection: passed in integration tests
```

关键身份：

```text
Manifest content hash:
9e85987d63ca37d2b32f71186e61a7f2368656eaa8ebb1533ea529347c788a9c

Manifest file SHA-256:
3b735dc7c0e8b5238a9b539b5cffd2b955e16862dda0d8cca36a219847962840

Request hash:
79b35f2c22701dfd2c9c448e3d2ad763bf33abc00708800c517796a15b89fd9c
```

## 当前边界

- 没有当前持仓、初始资金和目标股数；
- 没有100股取整、现金不足处理或最小佣金；
- 没有停牌、涨跌停、T+1、订单拒绝和模拟成交；
- 没有账户估值、净值、最大回撤、Sharpe Ratio或实际换手率；
- 20只开发样本只用于工程验收，不能作为组合有效性结论。

## 下一步

进入M3B：定义账户快照、目标与当前持仓差异、订单意图、T+1执行日期和结构化拒单原因。
组合模块继续只输出目标；订单不等于成交，成交只能由后续Broker Simulator产生。

详细契约见[多因子评分与目标组合契约V1](../target_portfolio_contract_v1.md)，时间边界决策见
[ADR-016](../adr/ADR-016-label-free-target-portfolio.md)。
