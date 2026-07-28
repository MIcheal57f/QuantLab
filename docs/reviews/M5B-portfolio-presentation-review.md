# M5B：作品集架构、血缘与产物导航审核

## 一句话结果

项目现在有一个统一作品集入口，能够用两张可渲染的Mermaid图说明系统模块与真实数据血缘，并能按审核问题导航到数据、研究、
组合、回测、订单、风险、成交、完整账户、每日对账、运营告警和端到端验收产物。

## 交付内容

| 要求 | 交付 | 结果 |
|---|---|---|
| 总架构图 | 输入与时钟、领域模块、运行编排、不可变产物四层图 | 完成 |
| 数据血缘图 | BaoStock到研究样本、因子、目标、订单、风险、成交、账户、运营和验收的父链图 | 完成 |
| 关键产物导航 | 按13个可验证问题列出首要文件、正式位置和阶段审核 | 完成，并由M5C补充可移交性 |
| 面试表达 | 最短演示路径、两条代表性证据链和讲解主线 | 完成 |

统一入口：[AShare Quant System作品集导览](../portfolio_guide.md)。

## 准确性检查

- 历史回放与每日模拟被画成两种编排方式，没有画成两套金融逻辑；
- 研究评价被标为独立支线，未来收益标签没有进入目标组合；
- 目标、订单、风险批准批次、Broker成交和账户是不同产物；
- 账户证据覆盖现金流水、持仓流水、当前持仓和T+1待结算，不只展示最终余额；
- 严格链保留原始订单、缩量决策、实际成交、账户结果和目标偏差；
- M3E负收益被如实保留，不宣称固定短样本证明策略有效；
- `runtime/`被明确说明为可重建但不入Git的本地证据，仓库文档只引用稳定目录与产物类型；
- 每个关键产物都能继续下钻到对应契约、审核和实现模块。

## 作品集边界

M5B没有增加因子、交易规则、回测算法、事件引擎、Web界面或真实券商连接，也没有复制运行产物进Git。
本阶段只组织和解释M0-M5A已经存在且经过验证的事实。

## 验收标准

```text
Mermaid diagrams: 2
Artifact navigation questions: 13
Architecture boundary table: 8 modules
One-command demo entry: present
Tracked runtime binaries: 0
Source changes: 0
Financial logic changes: 0
```

本阶段完成后，README和文档索引都必须把作品集导览及本审核页作为首要入口，所有新增本地Markdown链接必须可解析。

## 验证记录

```text
Mermaid render via Kroki after M5C refresh: 2/2 HTTP 200
Architecture SVG viewBox: 0 0 2758 1112
Lineage SVG viewBox: 0 0 1678.91796875 2022
Formal artifact navigation targets: passed
Local Markdown links: passed
Git diff check: passed
```
