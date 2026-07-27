# 端到端演示边界实现比较

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| 只展示已有最终报告 | 最快 | 不能证明空目录可重建 | 拒绝 |
| 每次从网络采集开始 | 覆盖最上游 | 网络与数据快照不稳定，演示时间不可控 | 拒绝 |
| 写一套简化Demo算法 | 输出可定制 | 与正式系统逻辑分叉，证明力最低 | 拒绝 |
| 只重跑正常交易链 | 结果简洁 | 无法展示风险强制性和异常可见性 | 拒绝 |
| 验证真实样本并重建全部下游，正常/严格双链 | 可复现且覆盖完整工程边界 | 依赖已发布M1样本 | 采用 |

Qlib的实验与记录思想用于绑定验收配置、输入身份和输出指标；RQAlpha的回测规则思想用于固定交易日、限价与T+1；
vn.py的订单/成交/账户分离让每个验收结果有明确证据来源；LEAN的模块边界保证Demo只调用正式构建器，不实现专用
交易内核。

真正的端到端不是“所有代码都塞进同一个函数”，而是每一阶段的正式模块可以按父链被重新调用：

```text
verified BaoStock sample
-> FactorDatasetBuilder x3
-> TargetPortfolioBuilder
-> PriceLimitBuilder
-> DailyOperationsBuilder normal x4
-> DailyOperationsBuilder strict x2
-> immutable acceptance checks
```

演示刻意不重新联网，因为可复现作品集需要固定输入快照。它也不复用下游正式产物，因为空目录重建才是本阶段
需要新增的证明。
