# 因子评价契约 V1

## 1. 目的

本契约定义M2B如何评价M2A已经对齐完成的单因子研究数据：

```text
aligned_observations.parquet
→ 每日横截面排名
→ Rank IC
→ 五分组未来收益
→ 汇总指标与完整审计产物
```

它只评价因子排序与未来收益的横截面关系，不负责因子预处理、组合构建、
回测、订单或账户更新。

## 2. 唯一输入与父版本绑定

M2B只允许读取已经验证的M2A `aligned_observations.parquet`，不能重新计算因子、
移动标签日期或自行过滤股票。

构建前必须验证：

- M2A Manifest文件哈希；
- M2A Manifest内容哈希；
- M2A请求哈希；
- 因子、标签、对齐观测和验证报告的全部文件哈希；
- 对齐观测Schema、行数、日期范围和唯一键。

这样可以确保一次评价明确对应一版因子、标签、父样本和代码。

## 3. 每日横截面

评价单位是一个`factor_date`上的全部有效股票：

```text
同一天的因子值
与
同一天对应的未来收益标签
```

默认要求：

```text
quantiles = 5
minimum_cross_section_size = 10
minimum_evaluated_dates = 2
```

最小横截面不得小于`quantiles × 2`，保证每组至少可以分到两只股票。

以下日期不进入统计，但会写入`daily_status.parquet`：

| 原因代码 | 含义 |
|---|---|
| `INSUFFICIENT_CROSS_SECTION` | 当日股票数少于最小横截面要求 |
| `CONSTANT_FACTOR` | 当日所有因子值相同，无法计算有效相关性 |
| `CONSTANT_LABEL` | 当日所有未来收益相同，无法计算有效相关性 |

## 4. Rank IC

每日Rank IC使用Spearman秩相关的等价实现：

```text
1. 对当日因子值计算平均秩 factor_rank
2. 对当日标签值计算平均秩 label_rank
3. 计算两列秩的Pearson相关系数
```

公式：

```text
RankIC(t) = Corr(rank(factor(t)), rank(label(t)))
```

相同数值使用平均秩。例如两个并列值占第9和第10位，两者秩都为9.5。

汇总指标：

```text
Rank IC均值 = 每日Rank IC的算术平均
Rank IC标准差 = 每日Rank IC的样本标准差，ddof=1
ICIR = Rank IC均值 / Rank IC标准差
Rank IC为正比例 = Rank IC > 0的日期数 / 已评价日期数
```

当前ICIR明确不年化，因此字段名为`rank_icir_unannualized`。
当标准差为0时ICIR为`null`，不输出无穷大。

## 5. 五分组规则

每个评价日按以下顺序排序：

```text
factor_value升序
→ listing_id升序作为稳定并列排序
```

排序后的第`i`行分组为：

```text
quantile = floor(i × quantiles / 当日股票数) + 1
```

其中`i`从0开始。

因此：

- Q1始终是因子值最低组；
- Q5始终是因子值最高组；
- 每日各组数量最多相差1；
- 因子值并列时，平均秩仍然相同，但用`listing_id`稳定决定分组边界；
- 相同输入重复运行一定得到相同分组。

`factor_higher_is_better`只决定“偏好组减回避组”的方向：

```text
高值更好: preferred spread = Q5 - Q1
低值更好: preferred spread = Q1 - Q5
```

它不会修改原始Rank IC，也不会修改固定方向的`Q5 - Q1`。

## 6. 分组收益汇总

每天每组先计算：

- 股票数；
- 平均未来收益；
- 中位数未来收益；
- 样本标准差；
- 最小值；
- 最大值。

跨日期汇总时，以每日分组平均收益为单位等权：

```text
mean_daily_return
= 每日该组平均收益的算术平均
```

同时保留所有股票标签直接合并后的`pooled_mean_return`，用于发现不同日期股票数不一致时的
加权差异。正式评价优先看`mean_daily_return`，避免股票较多的日期获得更高权重。

## 7. 发布产物

```text
factor_analyses/<analysis_id>/
├── ranked_observations.parquet
├── daily_metrics.parquet
├── daily_quantile_returns.parquet
├── quantile_summary.parquet
├── daily_status.parquet
├── analysis_summary.json
└── manifest.json
```

| 文件 | 作用 |
|---|---|
| `ranked_observations.parquet` | 保存每只股票的原始值、平均秩和确定性分组 |
| `daily_metrics.parquet` | 保存每日Rank IC、Q1、Q5、Q5-Q1和方向化价差 |
| `daily_quantile_returns.parquet` | 保存每天每组的收益分布统计 |
| `quantile_summary.parquet` | 保存五组跨日期汇总 |
| `daily_status.parquet` | 保存每个源日期是否评价及跳过原因 |
| `analysis_summary.json` | 保存最常用的紧凑汇总指标 |
| `manifest.json` | 绑定父数据、参数、代码提交、规则名和全部文件哈希 |

同一个`analysis_id`只能幂等复用完全相同的产物。任何已发布文件被修改都会阻止复用。

## 8. 当前真实结果

```text
analysis_id: momentum20-t1t5-m2b
parent_dataset_id: momentum20-forward5-m2a
代码提交: 3dd7133
评价日期: 2024-05-20..2024-06-14
源观测: 380
源日期: 19
成功评价日期: 19
跳过日期: 0
五分组日记录: 95
```

```text
Rank IC均值: 0.051942
Rank IC样本标准差: 0.321697
未年化ICIR: 0.161464
Rank IC为正比例: 57.89%
Q5-Q1平均未来收益: 1.705690%
Q5-Q1为正比例: 73.68%
```

五分组每日平均未来收益：

| 分组 | 平均日收益 | 收益标准差 | 正收益日期比例 | 观测数 |
|---|---:|---:|---:|---:|
| Q1 | -0.7776% | 2.3819% | 31.58% | 76 |
| Q2 | -0.8559% | 1.1745% | 15.79% | 76 |
| Q3 | -0.8705% | 2.1076% | 21.05% | 76 |
| Q4 | -0.9200% | 2.1673% | 26.32% | 76 |
| Q5 | 0.9281% | 2.9220% | 52.63% | 76 |

## 9. 使用限制

- 当前只有20只股票和19个评价日，不能据此宣称因子长期有效。
- T+1到T+5标签在相邻因子日之间重叠，日分组收益不是独立的逐日组合收益。
- 不得把`mean_daily_return`直接连乘成策略净值。
- 当前没有缩尾、标准化、行业中性化、市值中性化、因子衰减或换手率分析。
- 当前只评价一个原始动量因子，尚未形成可交易组合。
- 真实策略收益必须在后续执行引擎中使用明确调仓日、成交价、费用和持仓计算。
