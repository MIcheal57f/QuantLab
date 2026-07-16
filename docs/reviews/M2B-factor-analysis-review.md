# M2B：Rank IC与五分组收益审核

## 一句话结果

项目已经只基于经过验证的M2A对齐观测，完成每日Rank IC、五分组未来收益、
日期状态记录和不可变分析发布；所有380条真实观测均可追到具体排名和分组。

## 本步完成了什么

- 新增M2A绑定加载器，复用前重新验证全部父文件；
- 使用每日平均秩计算Spearman Rank IC；
- 用`listing_id`稳定处理因子并列时的分组边界；
- 默认分为Q1到Q5，保证每日分组数量最多相差1；
- 新增横截面不足、常量因子和常量标签的明确跳过原因；
- 分离固定方向的Q5-Q1和因子方向化的偏好价差；
- 输出逐股票排名、每日指标、每日分组、五组汇总和每日状态；
- 保存紧凑分析摘要；
- 用Manifest绑定M2A父版本、参数、代码提交、规则和全部文件哈希；
- 支持相同分析幂等复用，并拒绝被篡改的结果；
- 新增5项M2B聚焦测试，全部项目测试增加到138项。

## 真实验收

```text
分析ID: momentum20-t1t5-m2b
父数据集: momentum20-forward5-m2a
代码提交: 3dd7133
评价范围: 2024-05-20..2024-06-14
源观测: 380
源日期: 19
成功评价日期: 19
跳过日期: 0
带排名和分组的观测: 380
每日Rank IC记录: 19
每日五分组记录: 95
五组汇总记录: 5
第二次相同运行: idempotent_reuse=true
```

## 真实指标

```text
Rank IC均值: 0.051942
Rank IC样本标准差: 0.321697
未年化ICIR: 0.161464
Rank IC为正比例: 57.89%
Q5-Q1平均未来收益: 1.705690%
Q5-Q1为正比例: 73.68%
```

| 分组 | 平均日未来收益 | 正收益日期比例 | 观测数 |
|---|---:|---:|---:|
| Q1 | -0.7776% | 31.58% | 76 |
| Q2 | -0.8559% | 15.79% | 76 |
| Q3 | -0.8705% | 21.05% | 76 |
| Q4 | -0.9200% | 26.32% | 76 |
| Q5 | 0.9281% | 52.63% | 76 |

这个结果只能说明在当前小样本中，高动量组的T+1到T+5平均标签高于低动量组。
20只股票和19个评价日远远不足以证明动量长期有效。

## 怎么计算

```text
每天取全部有效股票
→ 因子值使用平均秩
→ 标签值使用平均秩
→ 两列秩计算Pearson相关
→ 得到当天Spearman Rank IC
```

五分组按因子值从低到高排列。因子值并列时，Rank IC仍使用相同平均秩，
但分组边界使用`listing_id`作为稳定次序，确保重复运行不会随机换组。

详细公式、跳过规则和输出字段见[因子评价契约](../factor_analysis_contract_v1.md)。

## 与开源项目怎么比较

- Alphalens同样按日期计算Spearman IC，并按因子分组统计未来收益；
  它的tear sheet更成熟，但直接使用其清洗流程可能改变M2A已经冻结的样本。
- Qlib的`SigAnaRecord`把IC、ICIR、Rank IC和Rank ICIR纳入实验工作流；
  它适合模型批量实验，但当前项目更强调逐股票审计和父版本绑定。
- 本项目先自己实现最小指标，并保存七层次清晰的产物；功能较少，
  但每个汇总数字都能回到日期和股票，后续再用成熟工具交叉验证。

详细优缺点见[Rank IC与分组收益实现比较](../comparisons/12-factor-analysis.md)。

## 本步新增或修改的每个文件

| 文件 | 作用 |
|---|---|
| `src/ashare_quant/research/momentum_dataset.py` | 新增安全加载已发布M2A数据集的入口，并验证所有M2A文件哈希 |
| `src/ashare_quant/research/factor_analysis.py` | 实现Rank IC、确定性五分组、跳过规则、汇总、发布、复用和篡改检测 |
| `src/ashare_quant/research/__init__.py` | 对外公开M2A绑定加载器和M2B分析类型 |
| `scripts/build_factor_analysis.py` | 提供命令行入口，根据M2A数据集生成M2B分析产物 |
| `tests/integration/research/test_factor_analysis.py` | 验证手算Rank IC、分组数量、并列值、因子方向、跳过和篡改场景 |
| `tests/integration/research/test_momentum_dataset.py` | 验证M2A绑定加载器会检查父产物且拒绝被修改文件 |
| `tests/integration/data/test_research_sample.py` | 按当前Ruff格式器整理旧M1J测试夹具，只改排版，不改测试行为 |
| `docs/factor_analysis_contract_v1.md` | 定义评价公式、并列规则、阈值、输出和使用限制 |
| `docs/comparisons/12-factor-analysis.md` | 对比Alphalens、Qlib和本项目的实现取舍 |
| `docs/adr/ADR-011-factor-analysis-semantics.md` | 记录为何选择显式每日横截面和多层不可变产物 |
| `docs/reviews/M2B-factor-analysis-review.md` | 本阶段日常审核入口，也就是当前文件 |
| `docs/INDEX.md` | 把M2B设为当前审核入口并链接新文档 |
| `README.md` | 更新项目状态、真实指标和当前限制 |

## 主要优点

- 评价阶段不重新计算或移动M2A日期；
- 父数据被修改时不会静默继续；
- Rank IC公式、并列秩和分组边界有固定规则；
- 每个被跳过的日期都有原因代码；
- 因子方向只作用于偏好价差，不改变原始统计；
- 汇总、每日结果和逐股票结果可以相互核对；
- 相同输入幂等，发布文件被篡改会失败；
- 手算小样本和真实数据运行都通过。

## 主要缺点

- 样本太小，结果不能当作投资结论；
- 当前原始因子尚未缩尾、标准化或中性化；
- 没有因子衰减、换手率、月度稳定性和图表；
- `factor_analysis.py`已经较大，后续应拆分统计、发布和Schema；
- 还没有第二个因子，无法比较或合成多因子；
- T+1到T+5标签重叠，当前分组收益不能连乘成净值；
- 尚未进入组合、交易成本和模拟执行。

## 验证结果

```text
Ruff: passed
All tests: 138 passed
Coverage: 92.81%
M2B module coverage: 90%
Real M2A artifact verification: passed
Real M2B build: passed
Second identical run: idempotent reuse passed
Published file tamper detection: passed
```

关键身份：

```text
M2B Manifest content hash:
4bd74cef73bf2482266b2e1326e89b25987e8d349810776f9f5766e64027f59f

M2B Manifest file SHA-256:
601fad8fc8353819dcf630c00fd86c6912a4a83c2b4c063c3f64a2951738c6d8

Request hash:
58aae007242ba0b10ef4e4516b807b5f68138caff00d1dfccd93d0069755cd13
```

## 审核方式

日常只看本文。需要核对公式、并列和分组规则时读
[因子评价契约](../factor_analysis_contract_v1.md)；需要理解为什么不直接依赖Alphalens或
Qlib时读[比较文档](../comparisons/12-factor-analysis.md)；需要看正式决策时读
[ADR-011](../adr/ADR-011-factor-analysis-semantics.md)。

## 下一步

进入M2C：实现按每日横截面运行的因子预处理管线。

第一版只加入MAD缩尾和Z-score标准化，同时保留原始值与处理后值，比较处理前后的
Rank IC和分组结果。暂不增加第二个因子，不做中性化，也不进入组合和回测。
