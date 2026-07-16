# M2C：MAD缩尾与Z-score因子预处理审核

## 一句话结果

项目已经基于经过验证的380条M2A真实观测，实现每日横截面MAD缩尾和Z-score标准化，
完整保留原始值、处理过程和父版本，并使用同一套M2B公式比较处理前后的Rank IC与五分组结果。

## 本步完成了什么

- 新增可配置的每日横截面因子预处理请求；
- 每日使用中位数与MAD计算稳健缩尾边界；
- 缩尾后使用样本标准差执行Z-score；
- 保留每只股票的原始值、缩尾值、处理后值和是否被裁剪；
- 保存每日中位数、MAD、上下界、裁剪数量、均值和标准差；
- 明确横截面不足、零MAD和零标准差的跳过原因；
- 抽取M2B公共评价函数，避免原始/处理后使用两套公式；
- 使用共同成功日期比较原始和处理后Rank IC、ICIR与Q5-Q1；
- 用Manifest绑定M2A父数据、请求、代码提交和四个输出文件；
- 支持相同请求幂等复用，并拒绝被篡改的发布文件；
- 新增5项M2C聚焦测试，全部项目测试增加到143项。

## 真实验收

```text
预处理ID: momentum20-mad3-zscore-m2c
父数据集: momentum20-forward5-m2a
代码提交: 74a77dd
处理范围: 2024-05-20..2024-06-14
源观测: 380
源日期: 19
成功预处理日期: 19
跳过日期: 0
发布观测: 380
缩尾观测: 36
发生缩尾的日期: 17
缩尾比例: 9.473684%
第二次相同运行: idempotent_reuse=true
```

标准化数值检查：

```text
每日处理后均值最大绝对误差: 7.77e-17
每日处理后样本标准差与1的最大误差: 2.22e-16
```

这说明公式执行正确，不说明因子预测能力已经得到可靠改善。

## 真实指标比较

| 指标 | 原始因子 | 处理后因子 | 差值 |
|---|---:|---:|---:|
| Rank IC均值 | 0.051942 | 0.054970 | +0.003027 |
| Rank IC样本标准差 | 0.321697 | 0.317521 | -0.004176 |
| 未年化ICIR | 0.161464 | 0.173122 | +0.011658 |
| Rank IC为正比例 | 57.89% | 57.89% | 0 |
| Q5-Q1平均未来收益 | 1.705690% | 1.705690% | 0 |
| Q5-Q1为正比例 | 73.68% | 73.68% | 0 |

19个日期中有11个日期的Rank IC变化。原因不是Z-score提升排序，而是MAD缩尾把部分极端值
压到同一边界，产生新的并列值。当前真实样本中Q5和Q1成员没有因此改变，所以Q5-Q1保持不变。
测试中另外构造了极端样本，证明缩尾也可能改变分组成员和Q5-Q1。

## 怎么计算

```text
每天读取原始因子横截面
→ 计算中位数
→ 计算MAD = median(abs(x - median))
→ robust_scale = MAD × 1.4826
→ 按median ± 3 × robust_scale缩尾
→ 对缩尾结果计算每日Z-score
→ 保存原始值、边界、缩尾值和处理后值
→ 原始与处理后分别运行同一套M2B评价
```

详细公式、跳过规则和输出字段见[因子预处理契约](../factor_preprocessing_contract_v1.md)。

## 与开源项目怎么比较

### Qlib怎么做

Qlib使用Processor组织特征处理。`CSZScoreNorm`按日期做横截面标准化；
`RobustZScoreNorm`使用中位数和MAD做稳健标准化与裁剪。

这样设计的优点是处理器可组合、适合大量特征和模型实验，并能接入完整Dataset工作流。
缺点是全局拟合处理器必须严格限制拟合期，而且默认不会像本项目一样保存每只股票的原始值、
边界和裁剪原因。

### Alphalens怎么做

Alphalens更偏向接收一个已经准备好的因子，再完成分位数、IC、换手率和图表分析。
优点是分析成熟，缺点是它不是可审计的因子预处理引擎。

Alphalens对未来收益提供的Z-score过滤还明确带有前视偏差警告，所以本项目绝不使用未来标签分布
决定因子缩尾或标准化。

### 我们为什么这样做

当前是单人、A股日频、学习和求职项目，优先级是时间正确、过程可解释和结果可追踪。
因此借鉴Qlib的每日横截面处理思想，但把MAD边界、缩尾和Z-score拆开保存；
借鉴Alphalens的分位数分析，但不让它重新清洗M2A样本或决定特征预处理。

详细优缺点见[因子预处理实现比较](../comparisons/13-factor-preprocessing.md)。

## 本步新增或修改的每个文件

| 文件 | 作用 |
|---|---|
| `src/ashare_quant/research/factor_preprocessing.py` | M2C核心模块：定义请求、状态、Manifest和结果类型，执行每日MAD缩尾、Z-score、处理前后评价、发布、幂等复用和篡改检测 |
| `scripts/build_factor_preprocessing.py` | 命令行入口：接收父数据集、MAD参数和输出目录，构建M2C并输出紧凑JSON结果 |
| `tests/integration/research/test_factor_preprocessing.py` | 验证参数下限、手算MAD与Z-score、零MAD跳过、并列值影响、幂等和篡改检测 |
| `src/ashare_quant/research/factor_analysis.py` | 把M2B内部评价计算与父版本引用改成公共函数，使原始和处理后因子确定复用同一公式 |
| `src/ashare_quant/research/__init__.py` | 对外公开M2C构建器、请求、结果、Manifest以及共享评价入口 |
| `tests/integration/research/test_factor_analysis.py` | 跟随公共函数重命名更新测试调用，原有M2B行为不变 |
| `docs/factor_preprocessing_contract_v1.md` | 固定M2C公式、时间语义、跳过规则、输出结构和使用限制 |
| `docs/comparisons/13-factor-preprocessing.md` | 对比Qlib、Alphalens和本项目的预处理设计与取舍 |
| `docs/adr/ADR-012-factor-preprocessing-semantics.md` | 记录为何选择每日横截面MAD缩尾加Z-score，而不是全区间拟合或直接依赖外部框架 |
| `docs/reviews/M2C-factor-preprocessing-review.md` | 本阶段主审核入口，也就是当前文件 |
| `docs/INDEX.md` | 把M2C设为当前审核入口并加入新文档链接 |
| `README.md` | 更新项目当前状态、真实M2C结果和已知限制 |

## 主要优点

- 每个日期只使用当天因子值，没有跨日期拟合；
- 不使用未来标签选择边界或参数；
- 不删除被缩尾或跳过的股票，原始行全部保留；
- 每个处理后值都能追到中位数、MAD、上下界和原始值；
- 原始和处理后评价共享相同代码与共同日期；
- 父数据被修改时不会静默继续；
- 相同输入幂等，发布文件被篡改会失败；
- 手算边界测试和真实数据运行均通过。

## 主要缺点

- 样本只有20只股票和19个日期，指标差异不能作为投资结论；
- 当前参数是固定经验规则，还没有更大样本稳健性分析；
- MAD缩尾可能制造并列值并改变排序；
- 每日Z-score会隐藏因子绝对水平的时间变化；
- 当前没有缺失值填充、行业中性化、市值中性化或正交化；
- `factor_preprocessing.py`较大，后续应拆分计算、Schema和发布；
- 仍然只有一个因子，尚未证明接口可以支持不同因子；
- 尚未进入组合、订单、费用和每日模拟执行。

## 验证结果

```text
Ruff: passed
All tests: 143 passed
Coverage: 93%
M2C module coverage: 91%
Real M2A artifact verification: passed
Real M2C build: passed
Second identical run: idempotent reuse passed
Published file tamper detection: passed
```

关键身份：

```text
M2C Manifest content hash:
c37f747cced173864b1dc3993ebc21c9689a42b79fa68441bf8920f3733bd44b

M2C Manifest file SHA-256:
384f5cf5c129bd525af9f5df21a56c3019172d1a6e14662e113312aae10c3c1e

Request hash:
974ea93e57b30f6060669a489527b42a59d766a6adb7cc311f59da6ba784f2fe
```

## 审核方式

日常只看本文。需要核对公式和跳过规则时读
[因子预处理契约](../factor_preprocessing_contract_v1.md)；需要理解为什么不直接使用Qlib或
Alphalens时读[比较文档](../comparisons/13-factor-preprocessing.md)；需要看正式决策时读
[ADR-012](../adr/ADR-012-factor-preprocessing-semantics.md)。

## 下一步建议

进入M2D：先抽出通用因子定义和注册接口，再新增一个`reversal_5`短期反转因子。

第二个因子必须走与动量完全相同的M2A对齐、M2B评价和M2C预处理链路，证明当前系统不是
只为`momentum_20`写死的。暂不做多因子合成、组合或回测；先把“新增一个因子是否只需要
实现因子公式”这个扩展目标做实。
