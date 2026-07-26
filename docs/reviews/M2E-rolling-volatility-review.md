# M2E：20日波动率、窗口审计与M2收口审核

## 一句话结果

`volatility_20`已经在真实20只CSI300开发样本上完成V3数据集、Rank IC、五分组收益、
MAD缩尾和Z-score发布。所有有效行都使用21个价格点形成20个连续日收益，V1/V2兼容性
保持不变。M2研究基础设施阶段至此结束，下一步直接进入M3组合与回测。

## 公式与方向

```text
r_s = adjusted_close(s) / adjusted_close(s-1) - 1
volatility_20(t) = sample_stddev(r_(t-19), ..., r_t; ddof=1)
higher_is_better = false
```

公式不年化。缺失价格不填充或跳过；窗口不足20个有效收益率时因子值无效。

## 真实数据集验收

```text
数据集ID: volatility20-forward5-m2e
父研究样本: csi300-dev-20240520-m1j
代码提交: 020c613cbf74859926c9b50a01a4e9ae56c8d349
Schema: V3
共同交易日: 75
分析交易日: 24
因子行数: 480
有效因子行数: 480
历史成员行数: 475
非成员行数: 5
标签行数: 380
最终对齐观测: 380
有效窗口观测数唯一值: 20
第二次相同运行: idempotent_reuse=true
```

首行手工复核：

```text
listing_id: SSE:600023:20131219
factor_date: 2024-05-20
价格点: 21
日收益率: 20
系统结果: 0.02218569044317331
手工结果: 0.02218569044317332
绝对误差: 6.94e-18
```

## 原始因子评价

```text
分析ID: volatility20-t1t5-m2e-analysis
评价日期: 19
跳过日期: 0
Rank IC均值: -0.026315
Rank IC样本标准差: 0.303405
未年化ICIR: -0.086731
Rank IC为正比例: 68.42%
高波动减低波动平均收益: 1.323359%
低波动偏好价差: -1.323359%
偏好价差为正比例: 31.58%
第二次相同运行: idempotent_reuse=true
```

五组平均T+1到T+5未来收益：

| 分组 | 平均收益 |
|---|---:|
| Q1，最低波动 | -1.096108% |
| Q2 | -0.926176% |
| Q3 | -1.203622% |
| Q4 | 0.502842% |
| Q5，最高波动 | 0.227251% |

当前小样本不支持“低波动优于高波动”的研究假设。Rank IC正负日期比例与均值方向不同，
也说明少数日期影响较大，不能只挑选一个统计量解释。

## 预处理验收

```text
预处理ID: volatility20-mad3-zscore-m2e
源观测: 380
成功日期: 19
跳过日期: 0
缩尾行数: 22
发生缩尾的日期: 17
缩尾比例: 5.789474%
处理后Rank IC均值: -0.026794
处理后未年化ICIR: -0.088097
处理后低波动偏好价差: -1.323359%
第二次相同运行: idempotent_reuse=true
```

预处理没有改变Q1和Q5组合，也没有把负偏好价差处理成正值。

## 兼容性与验证

```text
Ruff: passed
All tests: 155 passed
Coverage: 93%
factor_definitions.py coverage: 96%
factor_dataset.py coverage: 91%
M2D V2 Manifest content hash unchanged: passed
Real dataset/analysis/preprocessing second runs: idempotent reuse passed
```

关键身份：

```text
V3 dataset Manifest content hash:
b95ed4a753b7b634fc5047dac20a304553ffef7c9fb515f2e7c6783ceb8911c9

V3 dataset Manifest file SHA-256:
d75304fa46f71cd46a19433a067af29fd7a63bfd295193c66519c0f3d900f4b8

V3 dataset request hash:
13618773b8497e7de84deddc7520df2f385032717bd1e939887e51638d6af98b

M2B analysis Manifest content hash:
62c66c31d5522c5c456c0ee21a3bec71eaf5fb79aa6dcb216b3bea645cdb55f0

M2C preprocessing Manifest content hash:
f2ae2c788449889c52aecc8586e6668792403ee79f54b2f15f6a3d4ab3e85ce8

Preserved M2D V2 dataset Manifest content hash:
490b53e2a601680cb08ed430cc5fed569711338971a0dda42ff13b4a0e5caed9
```

## M2结束边界

当前三个因子不是完整因子库，但已经足以验证研究基础设施：

- `momentum_20`：长窗口端点收益；
- `reversal_5`：不同窗口和反向假设；
- `volatility_20`：连续滚动统计和低值偏好。

不再优先增加更多技术指标。20只股票和19个评价日仍只用于验证公式和工程正确性，
不能据此宣称任何因子长期有效。

## 下一步

进入M3A：先固定多因子评分与目标组合契约，再实现方向统一、股票排序、Top N、权重、
现金预留和调仓计划。随后进入订单、模拟成交、账户、交易成本和A股规则。历史回放与
M4每日模拟必须共享同一套核心业务逻辑。

详细取舍见[阶段转换比较](../comparisons/15-research-to-portfolio-transition.md)和
[ADR-015](../adr/ADR-015-close-factor-stage-enter-portfolio.md)。
