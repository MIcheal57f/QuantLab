# M2D：可扩展价格因子接口与5日反转因子审核

## 一句话结果

项目已经把原来写死在`momentum_20`中的因子计算抽成显式定义接口和注册表，
新增`reversal_5`后完整复用了父数据绑定、未来收益标签、Rank IC、五分组收益、
MAD缩尾、Z-score、不可变Manifest、幂等发布和篡改检测。

工程扩展目标已经完成，但真实短样本不支持该反转假设：原始Rank IC均值和Q5-Q1均为负。

## 这一步解决了什么问题

M2C以前，系统虽然能够正确研究一个动量因子，但还不能回答：

> 新增第二个因子时，是否只需要实现公式，还是必须复制整条流水线？

M2D完成后，新增价格因子的正常路径变成：

```text
定义元数据和公式
-> 注册因子
-> 通用数据集构建
-> 共用标签
-> 共用评价
-> 共用预处理
```

`reversal_5`没有单独复制一个反转数据集构建器、反转评价器或反转预处理器。

## 当前因子接口怎么工作

### 1. 配置选择因子

```text
FactorSpec(kind="reversal", lookback_sessions=5)
```

配置只能选择显式注册的因子，不能执行任意Python代码。

### 2. 因子声明自己的身份

```text
name: reversal_5
category: reversal
lookback_sessions: 5
higher_is_better: true
required_columns:
  - listing_id
  - trading_date
  - adjusted_close
formula: -(adjusted_close(t) / adjusted_close(t-lookback) - 1)
formula_version: 1
```

这些字段会进入V2 Manifest，后续可以知道某次实验究竟用了什么公式和方向。

### 3. 构建器准备输入

构建器重新验证M1J研究样本，只把冻结父版本中的历史行情交给因子实现。
因子计算完成以后才生成未来标签，因此因子实现拿不到标签。

### 4. 下游共用

M2B和M2C改用通用加载器：

- 旧M2A动量V1数据仍能加载；
- 新M2D因子V2数据可以加载；
- V2会额外校验因子方向；
- 两种数据使用相同的Rank IC、分组和预处理公式。

## 真实数据验收

### V2因子数据集

```text
数据集ID: reversal5-forward5-m2d
父研究样本: csi300-dev-20240520-m1j
代码提交: d31ae63
因子: reversal_5
公式: -(P_t / P_t-5 - 1)
分析范围: 2024-05-20..2024-06-21
共同交易日: 75
分析交易日: 24
因子行数: 480
有效因子行数: 480
历史成员行数: 475
非成员行数: 5
标签行数: 380
最终对齐观测: 380
最后可完整计算T+1到T+5标签的因子日: 2024-06-14
第二次相同运行: idempotent_reuse=true
```

非成员行数仍为5，说明通用化没有绕过M2A已经验证的历史股票池过滤。

### 原始反转因子评价

```text
分析ID: reversal5-t1t5-m2d-analysis
评价日期: 19
跳过日期: 0
Rank IC均值: -0.091218
Rank IC样本标准差: 0.288474
未年化ICIR: -0.316209
Rank IC为正比例: 42.11%
Q5-Q1平均未来收益: -1.703145%
Q5-Q1为正比例: 31.58%
```

五组平均未来收益：

| 分组 | 平均T+1到T+5收益 |
|---|---:|
| Q1，反转分数最低 | 1.3435% |
| Q2 | -1.3846% |
| Q3 | -0.9832% |
| Q4 | -1.1118% |
| Q5，反转分数最高 | -0.3597% |

这不是单调分层，Q5也没有优于Q1。当前20只股票、19个日期的小样本不能证明短期反转有效。

### 反转因子预处理

```text
预处理ID: reversal5-mad3-zscore-m2d
源观测: 380
成功日期: 19
跳过日期: 0
缩尾行数: 32
发生缩尾的日期: 15
缩尾比例: 8.421053%
处理后Rank IC均值: -0.090291
处理后未年化ICIR: -0.312592
处理后Q5-Q1: -1.703145%
```

数值正确性：

```text
每日处理后均值最大绝对误差: 1.33e-16
每日处理后样本标准差相对1的最大误差: 2.22e-16
Rank IC发生变化的日期: 7
Q5-Q1发生变化的日期: 0
```

预处理略微改变了并列值和Rank IC，但没有改变当前样本的Q1、Q5组合。
它也没有把一个负结果“处理成有效因子”，这是正常且更可信的结果。

## 与开源项目怎么比较

### Qlib怎么做

Qlib用表达式算子、`Ref`和滚动窗口组织大量特征，再由数据提供层和Handler把
特征、标签、模型数据集与缓存串起来。

优点：

- 适合大量特征和模型实验；
- 表达式组合与缓存能力成熟；
- 研究工作流完整。

缺点：

- 对当前两个因子来说复杂度过高；
- 单个因子使用的历史端点不如本项目逐行字段直观；
- 复制完整表达式系统会偏离“先学清楚时间语义”的目标。

### Zipline Pipeline怎么做

Zipline的`CustomFactor`显式声明输入和窗口，再在`compute`中计算横截面结果。

优点：

- 输入、窗口和计算职责清楚；
- 新增因子不需要自己读取数据；
- 适合构建因子计算图。

缺点：

- 完整Pipeline还包含图执行、掩码、domain和缓存；
- 父数据版本和研究产物审计需要另外设计。

### 我们怎么做

我们借鉴Qlib的“因子与数据集解耦”和Zipline的“输入、窗口、计算分开”，
但只实现显式注册表、小接口和可审计Manifest。

优点：

- 易懂、易测、扩展路径短；
- 不允许配置执行任意代码；
- 因子公式、方向、窗口和版本都可追踪；
- 旧数据不需要重建；
- 下游只有一套确定性公式。

缺点：

- 当前只适合复权收盘价类因子；
- 没有表达式图和缓存；
- 需要手工注册；
- 通用构建器仍调用动量模块中的共享私有函数；
- 还没有证明成交额、波动率或基本面等不同输入类型。

详细比较见[因子扩展接口实现比较](../comparisons/14-factor-extension.md)。

## 本步新增或修改的每个文件

| 文件 | 是干什么的 |
|---|---|
| `src/ashare_quant/research/factor_definitions.py` | 定义因子规格、元数据、统一协议、动量与反转公式以及显式注册表，是本步最核心的“新增因子接口” |
| `src/ashare_quant/research/factor_dataset.py` | 通用V2研究数据集构建器；选择已注册因子，复用父样本、标签、发布、幂等和篡改验证；也提供V1/V2兼容加载器 |
| `src/ashare_quant/research/momentum_dataset.py` | 把原来只服务动量的内部计算流程抽成可接收`FactorDefinition`的共享函数，同时保留旧M2A公开行为 |
| `src/ashare_quant/research/factor_analysis.py` | 改用通用因子数据集加载器，并对V2因子方向做一致性检查；Rank IC和分组公式没有改变 |
| `src/ashare_quant/research/factor_preprocessing.py` | 改用通用加载器，并检查预处理请求中的因子方向是否与V2元数据一致 |
| `src/ashare_quant/research/__init__.py` | 对外集中导出因子定义、通用数据集构建和兼容加载接口 |
| `scripts/build_factor_dataset.py` | 命令行入口；可以用`--factor momentum`或`--factor reversal`和窗口参数构建V2数据集 |
| `tests/unit/research/__init__.py` | 把新的研究单元测试目录标记成Python包，保持测试组织清楚 |
| `tests/unit/research/test_factor_definitions.py` | 手算验证反转公式、注册表和乱序输入拒绝，证明核心公式不是只靠真实大表“跑过去” |
| `tests/integration/research/test_factor_dataset.py` | 验证V2发布、时间端点、V1/V2兼容、幂等复用、篡改检测和因子方向冲突 |
| `tests/integration/research/test_factor_analysis.py` | 适配通用加载器的测试替身，确保原M2B测试继续覆盖同一行为 |
| `tests/integration/research/test_factor_preprocessing.py` | 适配通用加载器的测试替身，确保原M2C测试继续覆盖同一行为 |
| `docs/factor_definition_contract_v1.md` | 固定因子接口、输入、公式、注册、Manifest和当前限制 |
| `docs/comparisons/14-factor-extension.md` | 对比Qlib、Zipline和本项目为何采用不同的因子扩展方式及各自优缺点 |
| `docs/adr/ADR-013-factor-definition-registry.md` | 正式记录为什么V1选择显式注册表，而不是复制流水线、表达式DSL或任意插件 |
| `docs/reviews/M2D-factor-extension-review.md` | 当前阶段主审核入口，也就是本文件；汇总做了什么、真实结果、每个文件和下一步 |
| `docs/INDEX.md` | 把M2D设为当前审核入口，并加入新契约、比较、ADR和审核链接 |
| `README.md` | 更新项目当前状态、第二个因子的真实结果、能力边界和当前审核入口 |

## 主要优点

- 第二个因子完整跑通M2A、M2B、M2C链路，没有复制整套业务代码；
- 因子计算与标签生成有明确边界；
- 因子元数据进入V2 Manifest；
- 旧V1产物继续可用；
- 请求方向写反会显式失败；
- 相同输入幂等复用，产物被修改会失败；
- 手算测试和真实数据运行均通过；
- 负实验结果被原样保留，没有为了展示效果挑选数字。

## 主要缺点

- 当前所谓“通用”只覆盖复权收盘价类因子，不能夸大为完整因子平台；
- 反转只是动量历史收益加负号，尚未验证不同滚动计算形态；
- 数据样本很小，不能给出投资结论；
- 19个相邻日期的T+1到T+5标签相互重叠；
- 通用构建器仍依赖`momentum_dataset.py`的私有函数，后续需要移动到中性模块；
- 一个数据集只有一个因子，尚无相关性矩阵和多因子合成；
- 仍未进入组合、订单、费用、账户和每日模拟。

## 验证结果

```text
Ruff: passed
All tests: 150 passed
Coverage: 93%
factor_definitions.py coverage: 95%
factor_dataset.py coverage: 91%
Real V2 reversal dataset: passed
Real M2B analysis reuse: passed
Real M2C preprocessing reuse: passed
Second identical runs: idempotent reuse passed
Published file tamper detection: passed
```

关键身份：

```text
V2 dataset Manifest content hash:
490b53e2a601680cb08ed430cc5fed569711338971a0dda42ff13b4a0e5caed9

V2 dataset Manifest file SHA-256:
4593a7a4739ee6cf4bfcd12b6cdf399a7fc637e1d13103c91565f8a1b35185ce

V2 dataset request hash:
64744ebab51901bbb03dfc3cb4f1000133ca984ae8ba5b9b6007a8b615f7ff1e

M2B analysis Manifest content hash:
99ac6688c7659bd21f66201becb7a12941447a79002f7b65f45463906f5aa3f8

M2C preprocessing Manifest content hash:
061ed453eb83183ab753d96f8b393e1e9c26122ff470e7c865ee044060f99a2b
```

## 审核时看什么

日常只看本文件。

需要核对接口和限制时看[因子定义与注册契约V1](../factor_definition_contract_v1.md)；
需要理解为什么不直接照搬Qlib或Zipline时看[比较文档](../comparisons/14-factor-extension.md)；
需要看正式取舍时看[ADR-013](../adr/ADR-013-factor-definition-registry.md)。

## 下一步建议

进入M2E：新增`volatility_20`作为第一个真正的滚动窗口统计因子。

这一步应同时扩展审计字段，至少记录：

```text
window_start_date
window_end_date
window_observation_count
```

原因是反转和动量只依赖两个价格端点，仍不足以证明接口能够正确处理整段窗口。
`volatility_20`会验证：

- 每日收益率窗口如何定义；
- 是否需要20还是21个价格点；
- 样本标准差`ddof`如何固定；
- 滚动窗口缺失日如何处理；
- 因子方向“低波动更好”如何进入元数据和评价；
- 通用构建器能否在不复制M2B、M2C的情况下继续扩展。

完成第三个、计算形态不同的因子后，再进入因子相关性和多因子合成会更稳妥。
