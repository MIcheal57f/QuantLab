# 因子预处理契约 V1

## 1. 目的

本契约定义M2C如何处理M2A已经对齐完成、M2B已经能够评价的单因子数据：

```text
已验证的aligned_observations.parquet
→ 每日横截面MAD缩尾
→ 每日横截面Z-score标准化
→ 原始值与处理后值使用同一评价规则比较
→ 发布可审计、可复现的预处理产物
```

M2C只改变因子值，不改变股票样本、标签、因子日期、标签日期或可用时间。
它不负责缺失值填充、行业中性化、市值中性化、多因子合成、组合构建或回测。

## 2. 唯一输入与父版本绑定

M2C只允许读取经过重新验证的M2A `aligned_observations.parquet`。

构建前必须验证：

- M2A Manifest内容与文件哈希；
- M2A请求哈希；
- M2A因子、标签、对齐观测和验证报告的文件哈希；
- 父数据集ID、Schema、行数、日期范围和唯一键；
- 因子值和标签值必须是有限数值；
- M2C请求中的`parent_dataset_id`必须和父数据一致。

M2C不得重新计算标签，不得根据未来收益决定缩尾边界，也不得移动任何时间字段。

## 3. 每日横截面

每个`factor_date`单独计算预处理统计量。某一天的计算只能使用该日的因子值：

```text
factor_date = T的全部股票因子值
→ 只产生T日的中位数、MAD、边界、均值和标准差
```

默认参数：

```text
mad_multiplier = 3.0
epsilon = 1e-12
quantiles = 5
minimum_cross_section_size = 10
minimum_evaluated_dates = 2
```

最小横截面不得小于`quantiles × 2`，与M2B评价要求保持一致。

## 4. MAD缩尾

对某日原始因子值`x`计算：

```text
median = median(x)
MAD = median(abs(x - median))
robust_scale = MAD × 1.4826
lower_bound = median - mad_multiplier × robust_scale
upper_bound = median + mad_multiplier × robust_scale
winsorized = clip(x, lower_bound, upper_bound)
```

`1.4826`是在近似正态分布下将MAD转换到标准差尺度的常用一致性系数。

缩尾不会删除股票。每一行都保留：

- `raw_factor_value`；
- 缩尾上下界；
- `winsorized_factor_value`；
- `was_clipped`。

## 5. Z-score标准化

在同一天完成缩尾后，再计算：

```text
winsorized_mean = mean(winsorized)
winsorized_std = sample_std(winsorized, ddof=1)
processed_factor_value
    = (winsorized - winsorized_mean) / winsorized_std
```

因此成功处理的每日横截面应满足：

```text
processed_mean ≈ 0
processed_std ≈ 1
```

标准化只改变尺度。若没有缩尾制造新的并列值，单调线性变换不会改变排序、Rank IC和分组。
MAD缩尾可能把多个极端值压到同一个边界，从而产生并列值，并可能改变Rank IC或分组边界。

## 6. 跳过规则

预处理失败的日期不会被静默删除。原始行继续发布，但处理后因子值为`null`，并写入原因：

| 原因代码 | 含义 |
|---|---|
| `INSUFFICIENT_CROSS_SECTION` | 当日股票数小于最小横截面 |
| `ZERO_MAD` | MAD不大于`epsilon`，稳健尺度无效 |
| `ZERO_WINSORIZED_STD` | 缩尾后的样本标准差不大于`epsilon` |

成功日期状态为`PROCESSED`，跳过日期状态为`SKIPPED`。

若成功处理的日期少于`minimum_evaluated_dates`，整个构建失败，不能发布一个统计意义过弱的结果。

## 7. 处理前后评价

M2C复用M2B的同一评价函数，对原始因子和处理后因子分别计算：

- 每日Rank IC；
- Rank IC均值、样本标准差和未年化ICIR；
- Rank IC为正比例；
- 每日Q5-Q1未来收益；
- 因子方向化的偏好组减回避组收益。

比较只使用预处理成功的共同日期，保证差异来自因子值变化，而不是样本日期变化。

不得因为处理后指标更好就自动接受一种预处理。预处理的首要目的，是限制极端值影响、
统一横截面尺度并建立可复现规则，不是使用当前标签调参。

## 8. 发布产物

```text
factor_preprocessing/<preprocessing_id>/
├── processed_observations.parquet
├── daily_preprocessing_stats.parquet
├── daily_evaluation_comparison.parquet
├── preprocessing_summary.json
└── manifest.json
```

| 文件 | 作用 |
|---|---|
| `processed_observations.parquet` | 保存每只股票的原始值、边界、缩尾值、标准化值、标签和状态 |
| `daily_preprocessing_stats.parquet` | 保存每日中位数、MAD、边界、缩尾数量、均值、标准差和状态 |
| `daily_evaluation_comparison.parquet` | 保存每日原始/处理后Rank IC与Q5-Q1差异 |
| `preprocessing_summary.json` | 保存最常看的覆盖率和原始/处理后汇总指标 |
| `manifest.json` | 绑定M2A父版本、参数、代码提交、规则和全部文件哈希 |

同一个`preprocessing_id`只能幂等复用完全相同的产物。任何已发布文件被修改都会阻止复用。

## 9. 当前真实结果

```text
preprocessing_id: momentum20-mad3-zscore-m2c
parent_dataset_id: momentum20-forward5-m2a
代码提交: 74a77dd
日期范围: 2024-05-20..2024-06-14
源观测: 380
源日期: 19
成功预处理日期: 19
跳过日期: 0
缩尾观测: 36
发生缩尾的日期: 17
缩尾比例: 9.473684%
```

```text
原始Rank IC均值: 0.051942
处理后Rank IC均值: 0.054970
差值: +0.003027

原始未年化ICIR: 0.161464
处理后未年化ICIR: 0.173122
差值: +0.011658

原始Q5-Q1平均未来收益: 1.705690%
处理后Q5-Q1平均未来收益: 1.705690%
差值: 0
```

处理后每日均值最大绝对误差小于`8e-17`，每日样本标准差与1的最大误差小于`3e-16`。

## 10. 使用限制

- 当前只有20只股票和19个日期，不能证明预处理会稳定改善因子。
- 11个日期的Rank IC发生变化，原因是缩尾产生新并列值，不是Z-score本身提升预测能力。
- 当前真实样本的Q5-Q1没有变化，但手工测试证明极端情况下分组可能变化。
- 参数`3 × 1.4826 × MAD`是预先固定的工程规则，不是根据当前标签寻优所得。
- 当前不做缺失值填充、行业中性化、市值中性化或因子正交化。
- 处理后指标仍然来自重叠的T+1到T+5标签，不能直接连乘为策略净值。
- 真正策略效果必须在后续组合和执行引擎中加入调仓、成交、费用和持仓后验证。
