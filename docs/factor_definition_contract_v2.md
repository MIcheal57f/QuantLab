# 因子定义与注册契约 V2

## 目的

V2在[V1](factor_definition_contract_v1.md)显式因子注册表之上，固定滚动统计因子的
窗口语义与逐行审计字段。当前唯一新增因子是`volatility_20`；本契约不是继续扩建
技术指标库的起点。

## 波动率定义

对股票在交易日`t`的复权收盘价`P_t`：

```text
r_s = P_s / P_(s-1) - 1
volatility_L(t) = sample_stddev(r_(t-L+1), ..., r_t; ddof=1)
```

`volatility_20`固定为：

- 21个连续交易日复权收盘价；
- 20个简单日收益率；
- 样本标准差，`ddof=1`；
- 不年化；
- 原始因子值越低越受偏好，`higher_is_better=false`。

窗口内价格缺失时不前填、不后填、不跳过该日，也不缩短窗口。缺失价格影响的收益率
保持缺失；不足20个有效收益率时因子值无效。

## 元数据

`FactorMetadata`在V1字段之外增加：

```text
return_observation_count
standard_deviation_ddof
```

对`volatility_20`分别为`20`和`1`。这两个字段属于Manifest身份，不能只写在说明文档里。

## 窗口审计

通用因子数据集V3的`factor_values.parquet`增加：

```text
window_start_date
window_end_date
window_observation_count
```

对有效波动率行：

```text
window_start_date = 第一个收益率之前的价格日期
window_end_date = factor_date
window_observation_count = 20
```

因此每行都可以复核“21个价格点 -> 20个收益率 -> 一个样本标准差”。端点型因子在V3
中继续记录当前与历史端点，观测数表示实际可用的价格端点数。

## 数据集版本

```text
research_schema_version = "3"
```

通用加载器必须继续支持：

- M2A旧动量V1；
- M2D通用因子V2；
- M2E窗口审计V3。

新增可选元数据不能改变既有V2 Manifest的规范序列化。M2D真实数据集内容哈希必须继续为：

```text
490b53e2a601680cb08ed430cc5fed569711338971a0dda42ff13b4a0e5caed9
```

## 研究方向边界

M2E完成后，M2研究基础设施阶段结束。当前三个因子已经覆盖长窗口端点收益、短窗口反向
收益和整段滚动统计三种计算形态。项目不再优先增加平均成交额、估值或更多技术指标，
下一阶段直接进入多因子评分、组合构建与回测。
