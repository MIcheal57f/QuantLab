# 因子与标签时间对齐比较

## Qlib

Qlib使用表达式系统、DataLoader、DataHandler和Dataset组织Feature、Label和时间分段。
官方Alpha158示例把标签写成：

```text
Ref($close, -2) / Ref($close, -1) - 1
```

这明确表达了T日形成研究输入后，标签使用T+1到T+2的收益。
Qlib的`Ref`约定正数读取过去、负数读取未来。

官方证据：

- [Qlib Data Layer](https://qlib.readthedocs.io/en/latest/component/data.html)
- [Qlib Alpha158 handler](https://github.com/microsoft/qlib/blob/main/qlib/contrib/data/handler.py)
- [Qlib Alpha158工作流配置](https://github.com/microsoft/qlib/blob/main/examples/benchmarks/LSTM/workflow_config_lstm_Alpha158.yaml)

为什么这样设计：成熟研究平台需要用统一表达式快速组合大量特征和标签，
再交给DataHandler做缺失值、标准化和训练分段。

优点：

- 表达式紧凑，增加特征和标签速度快；
- Feature、Label和训练分段能进入统一工作流；
- 缓存和Processor适合大规模机器学习研究。

缺点：

- 日期端点、窗口缺失和数据可用时间隐藏在表达式与Provider内部；
- 初学者容易只看到结果列，忽略T、T+1和成交时间的区别；
- 直接复制完整表达式引擎会增加当前单人项目的复杂度。

Qlib Alpha158中的`ROC20`使用“过去价格/当前价格”的方向。
本项目采用更常见、也更便于解释的“当前价格/过去价格-1”，因此不能只按名称比较数值方向。

## RQAlpha

RQAlpha的核心价值不在因子表达式，而在事件阶段和数据可见性。
策略在不同回测阶段只能访问当时允许的数据，未来行情不应通过当前API泄漏。

为什么这样设计：事件驱动系统必须先确定当前时间，再决定策略可以读取哪些市场状态。

优点：

- 与后续回测、订单和账户时间线容易衔接；
- 能帮助区分“今天形成信号”和“未来实现收益”；
- 适合A股日频交易规则。

缺点：

- 它不是专门的横截面因子数据集构建器；
- 如果只在策略回调里临时计算标签，不利于研究产物复现和单独审计。

## 本项目

```text
已验证M1J父样本
→ 公共交易日日历面板
→ 独立计算momentum_20
→ 独立计算forward_return_t1_t5
→ 历史Universe与状态过滤
→ 仅在最后一步生成aligned_observations
→ 不可变Manifest发布
```

为什么这样设计：M2A的目标不是支持上百种表达式，而是让第一个因子的每个日期端点都能被人手检查，
并为后续回测和每日模拟建立明确的时间语义。

### 优点

- 因子和标签物理分表，降低误把未来数据当特征的风险；
- 保存`lag_date`、`label_start_date`、`label_end_date`和两个可用时间；
- 停牌不会改变窗口长度；
- 历史成员退出后仍保留审计行，但不能进入训练观测；
- 每个产物都绑定父样本、代码提交和文件哈希；
- 后续可用同一对齐表实现Rank IC和分层收益。

### 缺点

- 显式面板比简单`groupby().shift()`占用更多内存；
- 当前每新增一种因子仍需编写确定性代码；
- 没有Qlib表达式缓存和Processor生态；
- 当前小样本只适合验证工程正确性，不适合做统计结论。

## 方案比较

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| 一张宽表同时计算因子和标签 | 实现最快 | 容易把未来列带入特征处理 | 不采用 |
| 直接复制Qlib表达式引擎 | 扩展能力强 | 当前复杂度过高，时间细节不直观 | 不采用 |
| 因子表、标签表、对齐表分离 | 时间边界清楚，可逐行审核 | 文件更多，需要维护Manifest | V1采用 |
| 每次分析临时重新`shift` | 少一个持久化步骤 | 不同分析可能产生不同日期语义 | 不采用 |

## 当前取舍

本项目借鉴Qlib“Feature与Label明确分组”和RQAlpha“按当前时间限制可见数据”的思想，
但使用显式Parquet、日期列、可用时间和Manifest实现一个更小、更容易面试讲清楚的版本。

