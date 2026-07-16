# 因子与标签契约 V1

## 1. 目的

本契约定义第一个可复现研究数据集：

```text
20个交易日动量因子
+
T+1到T+5的未来收益标签
```

它只负责生成可审计的因子值、标签值和两者的对齐观测，不负责判断因子有效，
也不负责选股、回测或下单。

## 2. 父数据

当前真实产物固定使用：

```text
sample_id: csi300-dev-20240520-m1j
dataset_id: momentum20-forward5-m2a
analysis_range: 2024-05-20..2024-06-21
code_commit: c409877
```

构建前必须重新验证研究样本 Manifest、Universe 父版本、行情父版本和所有父文件哈希。
任何父文件发生变化都会阻止研究数据集继续生成或复用。

## 3. 交易日语义

窗口按照选中证券所在交易所的共同开市日计数，不按照某只股票实际拥有的行情行数计数。

这样做意味着：

- 股票在某个公共交易日停牌时，该日仍占一个窗口位置；
- 如果20日前的窗口端点没有可用价格，因子值为空；
- 系统不会跳过停牌日，再向前寻找更早的价格；
- T+1和T+5同样是明确的市场交易日位置。

这比直接对每只股票使用`groupby().pct_change(20)`更严格，因为后者可能跳过缺失行情，
把“20条有效记录”错误当成“20个市场交易日”。

## 4. 价格口径

每个交易日的研究价格为：

```text
adjusted_close(t) = raw_close(t) * effective_adjustment_factor(t)
```

复权因子按`effective_date`向后匹配，但必须存在于当前已验证的父数据版本中。
因子的可用时间是以下三者的最晚时间：

```text
当日行情可用时间
当日交易状态可用时间
当前生效复权因子可用时间
```

## 5. 动量因子

```text
momentum_20(t)
= adjusted_close(t) / adjusted_close(t-20) - 1
```

其中`t-20`表示20个共同交易日以前，不是20条非空股票行情以前。

因子日期是`t`，因子最早只能在`t`日收盘相关数据全部到齐后使用。

## 6. 未来收益标签

```text
forward_return_t1_t5(t)
= adjusted_close(t+5) / adjusted_close(t+1) - 1
```

明确保存：

```text
factor_date = t
label_start_date = t+1
label_end_date = t+5
label_available_at = t+5数据实际可用时间
```

标签不是在因子日可见的数据。任何训练或评价流程都必须保证
`label_available_at > factor_available_at`。

## 7. 历史股票池与可用性

因子表保留全部选中证券的审计行，但`eligible=true`必须同时满足：

- 因子值有效；
- 当日仍属于历史CSI300；
- 默认当日未停牌；
- 默认当日不是ST。

因此，样本中的`601155.SH`在2024-06-17退出CSI300后仍保留行情和因子审计行，
但`universe_member=false`且`eligible=false`，不会进入对齐观测。

## 8. 发布产物

```text
research_datasets/<dataset_id>/
├── factor_values.parquet
├── forward_return_labels.parquet
├── aligned_observations.parquet
├── validation_report.json
└── manifest.json
```

### `factor_values.parquet`

保存因子计算的输入端点、复权价格、因子值、可用时间、历史成员状态和可用性。
即使某行不是历史成员或因子无效，也尽量保留审计记录。

### `forward_return_labels.parquet`

单独保存未来区间、起止价格、标签值和标签实际可用时间。
因子计算代码不读取这张表。

### `aligned_observations.parquet`

只包含同时满足以下条件的记录：

- 因子有效且`eligible=true`；
- T+1和T+5价格完整；
- 标签时间严格晚于因子时间。

后续Rank IC和分层收益只能读取这张对齐表，不能自行重新移动日期。

### `validation_report.json`

保存覆盖指标、父样本身份、请求哈希和验证结果。

### `manifest.json`

保存完整参数、代码提交、父样本哈希、四个产物文件哈希和覆盖指标。
同一个`dataset_id`只能对应一组完全相同的输入。

## 9. 当前真实结果

```text
共同交易日: 75
分析交易日: 24
选中证券: 20
因子行: 480
有效因子行: 480
历史成员行: 475
退出指数审计行: 5
可用因子行: 475
完整标签行: 380
最终对齐观测: 380
最后一个有T+5标签的因子日: 2024-06-14
```

## 10. 使用限制

- 20只开发样本不足以证明动量因子在CSI300中有效。
- 当前只完成原始因子和标签，没有缩尾、标准化、IC或分层收益。
- 当前标签按收盘复权价定义，未来组合回测的实际成交价会由执行模块单独定义。
- 当前历史数据没有独立的显式涨跌停价格来源，不能据此完成交易执行判断。

