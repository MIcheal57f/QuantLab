# 多因子评分与目标组合契约 V1

## 目的

本契约规定如何把多个已验证因子数据集转换为可审计的目标持仓权重。M3A只回答
“希望持有什么”，不生成订单、不模拟成交，也不修改账户。

## 输入边界

每个输入绑定一个不可变因子数据集Manifest，并显式配置：

```text
dataset_id
weight
higher_is_better
```

组合构建器只加载`factor_values.parquet`中的合格因子信号，不加载未来收益标签。
M2C预处理产物仍用于研究评价，但不能作为M3信号输入，因为其日期集合要求未来标签完整，
不符合每日模拟的时间语义。

V2/V3注册因子的方向必须与Manifest元数据一致。旧M2A动量V1没有方向元数据，方向由请求
显式声明并进入M3A Manifest。

## 每日标准化

每个因子在每个交易日独立执行：

```text
median = cross_section_median(raw_factor)
robust_scale = MAD(raw_factor) * 1.4826
winsorized = clip(raw_factor, median +/- 3 * robust_scale)
standardized = (winsorized - daily_mean) / daily_sample_std(ddof=1)
```

MAD或标准差低于`epsilon`的因子日期不进入公共日期集合。标准化只使用同日横截面数据。

## 方向和评分

```text
direction_multiplier = +1, higher_is_better=true
direction_multiplier = -1, higher_is_better=false
normalized_weight_i = input_weight_i / sum(input_weights)
component_i = standardized_i * direction_multiplier_i * normalized_weight_i
composite_score = sum(component_i)
```

V1默认三个因子等权。权重先规范化，因此输入`1,1,1`与`0.2,0.2,0.2`身份不同，
但计算后的规范权重相同；原始权重与规范权重都会进入Manifest和明细文件。

## 对齐、排序与选择

- 日期必须在所有因子的可用标准化日期交集中；
- 股票必须在同一日期拥有全部因子；
- 所有因子必须来自同一个研究样本；
- 按`composite_score`降序排列；
- 同分时按`listing_id`升序，保证结果确定；
- 从第一个公共交易日起，每隔`rebalance_interval_sessions`个公共交易日调仓；
- 调仓日选取前`top_n`只股票；
- 非调仓日只保存评分，不生成新目标持仓。

## 权重

V1只支持Top N等权与现金预留：

```text
single_position_weight = (1 - cash_reserve_weight) / top_n
sum(position_weights) + cash_reserve_weight = 1
```

目标权重不是成交结果。100股取整、现金不足、停牌、涨跌停、费用和滑点由后续订单、
风控与Broker Simulator处理。

## 时间语义

每个综合分数的`score_available_at`是所有输入因子`factor_available_at`的最大值。
T日收盘后形成的目标组合最早只能用于T+1交易日模拟执行。

## 不可变产物

```text
target_portfolios/{target_portfolio_id}/
  factor_score_components.parquet
  composite_scores.parquet
  target_positions.parquet
  rebalance_summary.parquet
  manifest.json
```

Manifest绑定所有父因子Manifest、因子文件哈希、方向、权重、参数、代码提交和输出文件哈希。
相同ID与相同输入幂等复用；同ID不同输入冲突；发布文件变化时拒绝加载。
