# M2A：20日动量与未来收益标签审核

## 一句话结果

项目已经在M1J真实样本上生成第一个可复现研究数据集：
20日动量只读取T日及以前数据，未来收益明确使用T+1到T+5，并按每日历史CSI300成员过滤。

## 本步完成了什么

- 新增可验证加载M1J样本及两个父数据版本的公开入口；
- 建立选中证券 × 公共交易日的完整价格面板；
- 使用当日生效复权因子计算复权收盘价；
- 实现`momentum_20`；
- 实现`forward_return_t1_t5`；
- 因子、标签和最终对齐观测分表发布；
- 保存因子日期、滞后日期、标签起止日期和数据可用时间；
- 每个研究日重新检查历史CSI300成员；
- 停牌窗口端点缺失时不跳到更早价格；
- 新增不可变Manifest、文件哈希、请求哈希和幂等复用；
- 新增5项聚焦测试，并通过全项目132项测试。

## 真实验收

```text
数据集ID: momentum20-forward5-m2a
父样本ID: csi300-dev-20240520-m1j
代码提交: c409877
分析范围: 2024-05-20..2024-06-21
共同交易日: 75
分析交易日: 24
股票数: 20
因子行: 480
有效因子行: 480
历史成员行: 475
退出指数审计行: 5
可用因子行: 475
标签行: 380
最终对齐观测: 380
最后有完整T+5标签的因子日: 2024-06-14
第二次相同运行: idempotent_reuse=true
```

真实动态成员验证：

```text
601155.SH
2024-06-17..2024-06-21
universe_member=false
eligible=false
共5行
```

## 公式和时间线

```text
T-20                         T             T+1                  T+5
 |                           |              |                     |
滞后复权收盘价 ───────→ 当前复权收盘价   标签起点复权收盘价 ─→ 标签终点复权收盘价
 |___________________________|              |_____________________|
        momentum_20                    forward_return_t1_t5
```

```text
momentum_20(T) = adjusted_close(T) / adjusted_close(T-20) - 1
label(T) = adjusted_close(T+5) / adjusted_close(T+1) - 1
```

标签直到T+5数据到齐才可用于训练或评价，不能在T日进入任何特征处理。

## 与开源项目怎么比较

- Qlib用表达式、DataHandler和Dataset快速组织大量Feature与Label，扩展能力更强；
  本项目当前用显式日期列和三张Parquet，让第一条时间链路更容易审核。
- Qlib Alpha158同样把标签放到未来区间；本项目把T+1和T+5直接保存成列，
  不要求审核者理解负数`Ref`语义。
- RQAlpha强调按回测阶段限制数据可见性；本项目把相同思想提前落实为
  `factor_available_at`和`label_available_at`，为后续回测共用。
- 本项目没有复制Qlib表达式引擎或RQAlpha事件引擎，只吸收当前步骤需要的时间边界。

详细优缺点见[因子与标签时间对齐比较](../comparisons/11-factor-label-alignment.md)。

## 本步新增或修改的每个文件

| 文件 | 作用 |
|---|---|
| `pyproject.toml` | 让测试目录可以作为包导入，从而复用M1J集成造数工具 |
| `src/ashare_quant/data/research_sample.py` | 新增安全加载已发布M1J样本和两个父版本的入口 |
| `src/ashare_quant/data/__init__.py` | 对外公开新的父版本与绑定样本类型和加载函数 |
| `src/ashare_quant/research/__init__.py` | 作为研究模块的公开API入口 |
| `src/ashare_quant/research/momentum_dataset.py` | 完成价格面板、因子、标签、历史成员过滤、校验、发布和复用 |
| `scripts/build_momentum_dataset.py` | 提供一条命令生成M2A研究数据集 |
| `tests/__init__.py` | 标记顶层测试包，支持共享测试工具 |
| `tests/integration/__init__.py` | 标记集成测试包 |
| `tests/integration/data/__init__.py` | 让M2A复用M1J的数据发布夹具 |
| `tests/integration/research/__init__.py` | 标记研究集成测试包 |
| `tests/integration/research/test_momentum_dataset.py` | 手算公式、时间泄漏、停牌窗口、动态成员、幂等和篡改测试 |
| `docs/factor_label_contract_v1.md` | 定义公式、字段、日期、可用时间、产物和使用限制 |
| `docs/comparisons/11-factor-label-alignment.md` | 对比Qlib、RQAlpha和本项目的设计取舍 |
| `docs/adr/ADR-010-factor-label-time-semantics.md` | 记录为什么选择显式面板和三表分离 |
| `docs/reviews/M2A-momentum-label-review.md` | 当前阶段的一页审核入口 |
| `docs/INDEX.md` | 把M2A设为当前审核入口并链接新文档 |
| `README.md` | 更新项目当前状态和真实M2A结果 |

## 主要优点

- 因子计算代码不读取未来标签；
- 日期偏移按市场交易日而不是股票非空行；
- 每个价格端点和可用时间都能逐行追踪；
- 退出指数的股票不会静默留在研究样本；
- 同一产物绑定父数据、参数、代码提交和文件哈希；
- 研究输出能直接作为后续IC分析的唯一对齐输入；
- 小样本手算测试与真实样本运行同时通过。

## 主要缺点

- 20只股票、19个有标签交易日不足以判断动量是否有效；
- 当前没有缩尾、标准化、Rank IC、分层收益或因子衰减；
- 单文件研究构建模块仍较集中，增加更多因子时需要拆分公共计算组件；
- 当前使用内存中的完整面板，全CSI300长区间前要评估性能；
- 当前只完成研究数据，不包含目标组合、订单或账户。

## 验证结果

```text
Ruff: passed
M2A focused tests: 5 passed
All tests: 132 passed
Coverage: 93.13%
M2A module coverage: 91%
Real M1J sample build: passed
Dynamic Universe filter: passed
T+1..T+5 label alignment: passed
Second identical run: idempotent reuse passed
```

关键身份：

```text
M2A Manifest content hash:
6042558cad5a01f5c0e62ed61c0a20cff294b92a42094123d73d0d8145deb1fa

M2A Manifest file SHA-256:
aaa3b21f90e619dabadb06d6165544d18a6889716246500da45d613943592aa3

Request hash:
43115ca5e67bae7ab8bf8652db6fee512cef8b40155b4f70dcda9609019b7366
```

## 审核方式

日常只看本文。需要核对公式、时间和输出字段时读
[因子与标签契约](../factor_label_contract_v1.md)；需要看为什么不直接复制Qlib表达式引擎时读
[比较文档](../comparisons/11-factor-label-alignment.md)；需要看正式决策时读
[ADR-010](../adr/ADR-010-factor-label-time-semantics.md)。

## 下一步

进入M2B：只基于`aligned_observations.parquet`实现每日Rank IC、IC汇总和五分组收益。
先验证评价公式、横截面最小样本数量和缺失日处理，不先增加第二个因子，也不先做回测。

