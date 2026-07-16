# 因子定义与注册契约 V1

## 目的

本契约规定价格类因子如何被定义、注册、计算和发布，使新增因子不需要复制一套
数据绑定、未来收益标签、Rank IC、分组收益和预处理代码。

V1只解决一件事：

> 在已经冻结的研究样本上，用明确的历史窗口计算一个因子，再复用现有研究链路。

它不是通用表达式语言，也不是允许任意第三方代码自动加载的插件系统。

## 核心对象

### `FactorSpec`

`FactorSpec`是可以写入配置和Manifest的因子选择参数：

```text
kind
lookback_sessions
```

当前已注册：

```text
momentum
reversal
```

### `FactorMetadata`

每个实现必须返回不可变元数据：

```text
name
kind
category
lookback_sessions
higher_is_better
required_columns
formula
formula_version
```

这些字段不是展示文字，而是发布身份的一部分。后续分析和预处理会检查
`higher_is_better`是否与请求一致，避免把因子方向写反。

### `FactorDefinition`

每个因子实现遵守同一个最小接口：

```python
class FactorDefinition(Protocol):
    @property
    def metadata(self) -> FactorMetadata:
        ...

    def compute(self, panel: pd.DataFrame) -> FactorValues:
        ...
```

`compute`只能读取传入的历史行情面板。标签在因子计算结束后才会生成，
因此因子实现拿不到未来收益标签。

### `FactorValues`

因子计算返回：

```text
reference_dates
reference_adjusted_close
values
```

`reference_dates`和`reference_adjusted_close`用于说明每个因子值引用了哪个历史端点。
这让审核者可以直接核对：

```text
factor_date = t
reference_date = t - lookback
factor_value = formula(price_t, price_reference)
```

## 输入契约

V1因子面板必须：

- 包含因子声明的`required_columns`；
- 以`listing_id, trading_date`唯一；
- 已按`listing_id, trading_date`升序排列；
- 使用研究样本绑定的行情和交易日历；
- 只包含在父数据版本中已经发布的字段；
- 不允许因子实现自己访问网络、磁盘或标签文件。

输入缺列、重复、乱序或产生非有限值时，必须显式失败，不能静默修正。

## 当前公式

### 动量

```text
momentum_L(t) = adjusted_close(t) / adjusted_close(t-L) - 1
```

因子方向：

```text
higher_is_better = true
```

### 短期反转

```text
reversal_L(t) = -(adjusted_close(t) / adjusted_close(t-L) - 1)
```

因子方向：

```text
higher_is_better = true
```

负号表示近期跌幅更大的股票得到更高反转分数。它是研究假设，不代表一定有效。

## 注册规则

V1使用代码内显式注册表：

```text
FactorKind
  -> implementation class
```

新增因子的最小步骤：

1. 实现`metadata`和`compute`；
2. 在显式注册表中加入`FactorKind`映射；
3. 添加手算单元测试；
4. 用通用构建脚本发布V2研究数据集；
5. 复用现有分析和预处理命令。

不支持：

- 从配置执行任意Python表达式；
- 自动扫描目录并加载未知插件；
- 让AI绕过注册和测试直接执行因子代码；
- 在因子实现中读取未来标签。

## 研究数据集 V2

通用因子数据集使用：

```text
research_schema_version = "2"
```

Manifest新增完整`factor_metadata`，同时继续保存：

- 父研究样本身份；
- 请求哈希；
- 代码提交；
- 因子、标签和对齐观测文件哈希；
- 数据覆盖和行数指标。

通用加载器兼容：

- M2A旧版`momentum_20` V1数据集；
- M2D通用因子V2数据集。

这样不会要求重新发布已经验证过的M2A产物。

## 下游一致性

V2数据集继续输出与M2A相同的核心文件：

```text
factor_values.parquet
forward_return_labels.parquet
aligned_observations.parquet
validation_report.json
manifest.json
```

因此：

- M2B继续使用同一套Rank IC和五分组公式；
- M2C继续使用同一套MAD缩尾和Z-score公式；
- V2元数据额外阻止错误的因子方向；
- V1旧数据仍能被加载和验证。

## 当前限制

- 当前数据面板只为复权收盘价类因子准备，尚未开放成交额、换手率和基本面输入；
- `reference_date`表达一个历史端点，尚未完整记录滚动窗口内每个观测；
- 一个研究数据集目前只包含一个因子；
- 显式注册需要修改代码，不能热加载插件；
- 通用构建器仍复用`momentum_dataset.py`中的发布和时间对齐函数，模块边界还需后续整理；
- 还没有因子相关性、因子合成、组合和回测。

这些限制是有意保留的。V1首先证明“新增第二个因子不需要复制整条研究流水线”，
下一步再扩展滚动窗口因子和多因子集合。
