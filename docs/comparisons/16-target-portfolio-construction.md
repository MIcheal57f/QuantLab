# 目标组合构建实现比较

## Qlib

Qlib通常由模型或表达式产生预测分数，再由策略层按分数生成持仓。它擅长研究数据集、
实验记录和信号到策略的衔接。本项目借鉴“研究产物是组合输入”，但不引入模型训练、
工作流编排或完整数据Handler。

## RQAlpha

RQAlpha把策略信号放进完整回测环境，并由账户、费用和交易规则决定实际结果。本项目当前
只实现目标权重，刻意不把“选中股票”直接当作成交；A股订单和账户语义留给M3B以后。

## vn.py

vn.py明确区分策略、订单、成交和事件。本项目采用同样的职责边界：M3A输出目标，后续模块
才能创建订单，Broker Simulator才能创建成交。

## LEAN

LEAN把Alpha、Portfolio Construction、Risk Management和Execution分层。本项目借鉴这种
边界，但只保留A股、日频、单机所需的最小对象和不可变文件，不实现通用插件生态。

## 本项目的选择

```text
Verified factor_values
-> daily MAD/Z-score
-> direction adjustment
-> weighted composite score
-> deterministic rank
-> Top N equal-weight target
```

优势：

- 输入不依赖未来标签；
- 每个综合分可拆回三个因子贡献；
- 同分排序、调仓间隔、现金预留均确定；
- 父数据、参数和结果全部可审计。

限制：

- 只有等权因子和等权持仓；
- 还没有行业约束、优化器或风险预算；
- 目标权重不是订单、成交或回测净值。

这些限制符合当前阶段。优先完成执行与账户闭环，比增加组合优化复杂度更重要。
