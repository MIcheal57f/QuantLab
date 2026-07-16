# Rank IC与分组收益实现比较

## Alphalens

Alphalens的`factor_information_coefficient`按日期分组，并使用Spearman相关计算因子值与
未来收益的IC；`mean_return_by_quantile`按因子分组和日期汇总平均收益、标准差和样本数。

官方源码：

- [Alphalens performance.py](https://github.com/quantopian/alphalens/blob/master/alphalens/performance.py)
- [Alphalens仓库](https://github.com/quantopian/alphalens)

为什么这样设计：Alphalens是因子分析工具，需要用统一输入快速生成IC、分组收益、
换手率、衰减和图表报告。

优点：

- 指标体系成熟，适合快速得到完整tear sheet；
- Spearman IC与分组收益定义清晰；
- 支持分组调整、行业分组、换手率和多周期远期收益；
- 适合用作本项目后续结果的外部对照。

缺点：

- 它自己的清洗和未来收益准备流程可能改变样本，若直接接管M2B输入，
  就可能破坏M2A已经冻结的日期与可用时间语义；
- 结果通常围绕分析表和图表组织，不会自动绑定本项目的M1J/M2A父版本链；
- 对并列值落在分组边界时的确定性审计，不如显式保存每行排名和分组直观；
- 直接依赖工具容易让开发者会调用API，却讲不清每日横截面如何形成。

## Qlib

Qlib的`SigAnaRecord`把IC、ICIR、Rank IC和Rank ICIR纳入实验记录工作流，
适合把模型预测分数和标签统一评价并保存为实验产物。

官方源码与文档：

- [Qlib Recorder文档](https://github.com/microsoft/qlib/blob/main/docs/component/recorder.rst)
- [Qlib benchmark说明](https://github.com/microsoft/qlib/blob/main/examples/benchmarks/README.md)

为什么这样设计：Qlib面向机器学习量化研究，需要让模型训练、预测、信号评价、
回测和实验记录通过同一工作流衔接。

优点：

- 评价指标自然进入实验管理；
- 适合批量比较模型和数据集；
- 与Qlib的Dataset、Recorder和Workflow衔接紧密；
- 后续加入机器学习时很有参考价值。

缺点：

- 设计重点是成熟研究平台中的模型信号，不是教学型逐行审计；
- 为使用完整工作流需要接受较多Qlib对象和配置约定；
- 对当前单因子、单人项目而言，复制Recorder体系复杂度过高；
- 如果只保存汇总指标，出现异常时较难追到具体股票和分组边界。

## 本项目

```text
验证M2A全部文件
→ 只读取aligned_observations
→ 每日平均秩
→ Rank IC
→ 稳定五分组
→ 每日状态与逐行结果
→ 不可变Manifest发布
```

为什么这样设计：本阶段最重要的不是图表数量，而是证明评价没有重新移动日期、
没有改变父样本，并且每个Rank IC和分组结果都能回到具体股票。

优点：

- M2A时间语义不会被外部清洗流程改变；
- 每个分析产物绑定父数据Manifest、请求、代码提交和文件哈希；
- 明确平均秩、分组并列处理、横截面阈值和跳过原因；
- 保存逐股票排名、每日指标、每日分组和汇总四个层次；
- 相同输入可幂等复用，文件被篡改会失败；
- 后续能用Alphalens或Qlib做独立交叉验证。

缺点：

- 当前只有Rank IC和五分组，功能远少于Alphalens；
- 没有图表、行业调整、因子衰减、换手率和多周期分析；
- 显式审计文件更多，存储和维护成本更高；
- 评价实现仍集中在一个较大的模块中，后续增加多因子前需要拆分；
- 自研公式需要持续用手算样本和第三方工具对照。

## 方案比较

| 方案 | 优点 | 缺点 | 当前结论 |
|---|---|---|---|
| 直接依赖Alphalens完成清洗与评价 | 功能丰富、图表成熟 | 可能重新定义M2A样本与日期语义 | 不作为主实现 |
| 复制Qlib Recorder工作流 | 实验管理能力强 | 当前复杂度过高、逐行审计较弱 | 只借鉴工作流思想 |
| 只输出一个汇总JSON | 文件少、实现快 | 无法定位异常日期和股票 | 不采用 |
| 显式逐行、逐日、分组、汇总四层产物 | 可追踪、可测试、可复现 | 文件更多、功能尚少 | V1采用 |

## 当前取舍

本项目借鉴Alphalens的Spearman IC和分组收益定义，借鉴Qlib把评价结果作为正式实验产物
保存的思想，但保留自己的M2A父版本校验、显式并列规则、跳过原因和不可变Manifest。

当前不复制Alphalens完整tear sheet，也不复制Qlib Recorder体系。等本项目拥有通用因子接口、
预处理和多个因子后，再增加与第三方工具的数值交叉验证。
