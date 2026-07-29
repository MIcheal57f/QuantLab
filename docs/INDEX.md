# 文档索引

## 当前审核入口

- [M6A：专业只读量化观察台审核](reviews/M6A-quant-observatory-review.md)

每完成一个阶段，先阅读对应的审核文档，再按审核文档给出的顺序查看证据、比较、契约和 ADR。

## 作品集导览

- [低负担快速导览：写给第一次了解项目、注意力容易分散的读者](focus_friendly_project_guide.md)
- [总架构图、数据血缘图与关键产物导航](portfolio_guide.md)
- [M6A：专业只读量化观察台审核](reviews/M6A-quant-observatory-review.md)
- [M5C：可移交输入包与干净环境交付审核](reviews/M5C-portable-delivery-review.md)
- [M5B：作品集架构、血缘与产物导航审核](reviews/M5B-portfolio-presentation-review.md)
- [M5A：一键端到端作品集验收审核](reviews/M5A-end-to-end-acceptance-review.md)

第一次接触量化或不适合长时间连续阅读时，先看低负担快速导览；已经了解量化流程时，
直接阅读完整作品集导览。需要字段级语义时，再进入下方契约、ADR和阶段审核。

## 项目范围

- [项目范围](project_scope.md)
- [M0：范围审核](reviews/M0-scope-review.md)
- [ADR-000：项目边界](adr/ADR-000-project-boundary.md)

## 开源源码证据

- [Qlib 数据层证据](research/qlib-data-evidence.md)
- [RQAlpha 数据层证据](research/rqalpha-data-evidence.md)
- [真实 A 股数据源官方证据](research/real-data-source-evidence.md)
- [BaoStock真实联网证据](research/baostock-live-evidence.md)
- [A股日频执行规则证据](research/a-share-execution-rule-evidence.md)

证据文档用于核实结论是否真的来自源码。普通审核不需要逐行阅读；当比较文档中的判断有疑问时，再沿文件路径和符号回到源码。

## 比较与决策

- [项目定位比较](comparisons/00-project-positioning.md)
- [数据架构比较](comparisons/01-data-architecture.md)
- [数据校验与版本清单实现比较](comparisons/02-data-validation-foundation.md)
- [数据导入与发布流水线比较](comparisons/03-data-ingestion-publication.md)
- [跨表校验与批次版本比较](comparisons/04-cross-table-batch.md)
- [真实A股数据源选型比较](comparisons/05-real-data-source-selection.md)
- [Tushare适配器边界比较](comparisons/06-tushare-adapter-boundary.md)
- [BaoStock适配器边界比较](comparisons/07-baostock-adapter-boundary.md)
- [可恢复采集设计比较](comparisons/08-recoverable-ingestion.md)
- [历史股票池设计比较](comparisons/09-historical-universe.md)
- [研究样本与父数据版本绑定比较](comparisons/10-research-sample-binding.md)
- [因子与标签时间对齐比较](comparisons/11-factor-label-alignment.md)
- [Rank IC与分组收益实现比较](comparisons/12-factor-analysis.md)
- [因子预处理实现比较](comparisons/13-factor-preprocessing.md)
- [因子扩展接口实现比较](comparisons/14-factor-extension.md)
- [从因子研究转向组合与回测的实现比较](comparisons/15-research-to-portfolio-transition.md)
- [目标组合构建实现比较](comparisons/16-target-portfolio-construction.md)
- [订单计划边界实现比较](comparisons/17-order-plan-boundary.md)
- [执行限价与Broker边界实现比较](comparisons/18-execution-limit-and-broker-boundary.md)
- [账户账本边界实现比较](comparisons/19-account-ledger-boundary.md)
- [日频历史回放边界实现比较](comparisons/20-daily-replay-boundary.md)
- [每日模拟编排实现比较](comparisons/21-daily-paper-run-orchestration.md)
- [盘前风险闸门实现比较](comparisons/22-pretrade-risk-gate.md)
- [日终运营控制包实现比较](comparisons/23-paper-operations-control-bundle.md)
- [端到端演示边界实现比较](comparisons/24-end-to-end-demo-boundary.md)
- [可移交演示数据边界比较](comparisons/25-portable-demo-delivery-boundary.md)
- [ADR-001：数据模型与存储](adr/ADR-001-data-model.md)
- [ADR-002：Point-in-time](adr/ADR-002-point-in-time.md)
- [ADR-003：数据发布协议](adr/ADR-003-data-publication.md)
- [ADR-004：核心市场数据批次](adr/ADR-004-market-data-batch.md)
- [ADR-005：V1真实A股主数据源](adr/ADR-005-primary-data-source.md)
- [ADR-006：无账号可运行的V1主数据源](adr/ADR-006-account-free-primary-source.md)
- [ADR-007：可恢复的真实数据采集与发布](adr/ADR-007-recoverable-ingestion.md)
- [ADR-008：历史股票池使用有界成员区间](adr/ADR-008-historical-universe.md)
- [ADR-009：研究开发样本绑定Universe与行情父版本](adr/ADR-009-research-sample-binding.md)
- [ADR-010：因子与标签使用显式交易日和可用时间](adr/ADR-010-factor-label-time-semantics.md)
- [ADR-011：因子评价使用显式每日横截面与不可变产物](adr/ADR-011-factor-analysis-semantics.md)
- [ADR-012：因子预处理采用每日横截面MAD缩尾与Z-score](adr/ADR-012-factor-preprocessing-semantics.md)
- [ADR-013：价格因子使用显式定义接口与注册表](adr/ADR-013-factor-definition-registry.md)
- [ADR-014：滚动波动率使用固定收益窗口与逐行审计](adr/ADR-014-rolling-volatility-window-audit.md)
- [ADR-015：三个代表性因子后结束M2并进入组合与回测](adr/ADR-015-close-factor-stage-enter-portfolio.md)
- [ADR-016：目标组合从无标签因子信号构建](adr/ADR-016-label-free-target-portfolio.md)
- [ADR-017：订单计划与Broker成交严格分离](adr/ADR-017-plan-orders-before-broker-execution.md)
- [ADR-018：缺失显式限价时使用有界推导覆盖表](adr/ADR-018-bounded-price-limit-derivation.md)
- [ADR-019：Broker结果与账户账本分离](adr/ADR-019-broker-outcomes-before-account-ledger.md)
- [ADR-020：完整账户账本与T+1解锁](adr/ADR-020-account-ledger-conservation-and-t1.md)
- [ADR-021：日频回放复用订单、Broker和账户父链](adr/ADR-021-reuse-execution-chain-for-daily-replay.md)
- [ADR-022：每日模拟每次只推进一个共同交易日](adr/ADR-022-one-session-recoverable-paper-run.md)
- [ADR-023：Broker只消费盘前风险批准批次](adr/ADR-023-enforced-pretrade-risk-gate.md)
- [ADR-024：日终运营从父日解析状态并发布控制包](adr/ADR-024-parent-resolved-paper-operations.md)
- [ADR-025：作品集演示从真实验证样本重建下游产物](adr/ADR-025-rebuild-demo-from-verified-sample.md)
- [ADR-026：真实演示数据使用私下交付的哈希验证输入包](adr/ADR-026-private-hash-verified-demo-input-bundle.md)

## 数据契约

- [数据契约](data_contracts.md)
- [Contract CSV v1输入格式](contract_csv_v1.md)
- [Tushare Pro字段映射V1](tushare_mapping_v1.md)
- [BaoStock字段映射V1](baostock_mapping_v1.md)
- [采集与发布工作流V1](ingestion_workflow_v1.md)
- [BaoStock历史股票池映射V1](baostock_universe_mapping_v1.md)
- [研究开发样本契约V1](research_sample_contract_v1.md)
- [因子与标签契约V1](factor_label_contract_v1.md)
- [因子评价契约V1](factor_analysis_contract_v1.md)
- [因子预处理契约V1](factor_preprocessing_contract_v1.md)
- [因子定义与注册契约V1](factor_definition_contract_v1.md)
- [因子定义与注册契约V2](factor_definition_contract_v2.md)
- [多因子评分与目标组合契约V1](target_portfolio_contract_v1.md)
- [账户快照与订单意图契约V1](order_plan_contract_v1.md)
- [执行限价覆盖表契约V1](execution_price_limit_contract_v1.md)
- [Broker模拟执行契约V1](broker_simulation_contract_v1.md)
- [账户账本与T+1结算契约V1](account_ledger_contract_v1.md)
- [日频历史回放与绩效契约V1](backtest_replay_contract_v1.md)
- [每日模拟交易运行契约V1](daily_paper_trading_contract_v1.md)
- [盘前订单风险审批契约V1](pretrade_risk_contract_v1.md)
- [模拟交易日终运营包契约V1](paper_operations_contract_v1.md)
- [端到端作品集验收演示契约V1](end_to_end_demo_contract_v1.md)
- [可移交演示输入包契约V1](demo_input_bundle_contract_v1.md)

数据契约是后续代码实现的依据。代码字段、主键、时间语义和校验规则必须与该文档保持一致；改变契约前必须先修改文档和对应 ADR。

## 已完成阶段

- [M1A：数据设计审核](reviews/M1A-data-design-review.md)
- [M1B：最小数据工程骨架审核](reviews/M1B-data-foundation-review.md)
- [M1C：CSV到Parquet发布审核](reviews/M1C-data-publication-review.md)
- [M1D：市场数据批次发布审核](reviews/M1D-market-batch-review.md)
- [M1E：真实数据源选型审核](reviews/M1E-data-source-selection-review.md)
- [M1F：Tushare适配器审核](reviews/M1F-tushare-adapter-review.md)
- [M1G：BaoStock真实数据适配器审核](reviews/M1G-baostock-live-adapter-review.md)
- [M1H：真实数据可恢复发布审核](reviews/M1H-recoverable-ingestion-review.md)
- [M1I：历史股票池与幸存者偏差防护审核](reviews/M1I-historical-universe-review.md)
- [M1J：可复现研究开发样本审核](reviews/M1J-research-sample-review.md)
- [M2A：20日动量与未来收益标签审核](reviews/M2A-momentum-label-review.md)
- [M2B：Rank IC与五分组收益审核](reviews/M2B-factor-analysis-review.md)
- [M2C：MAD缩尾与Z-score因子预处理审核](reviews/M2C-factor-preprocessing-review.md)
- [M2D：可扩展价格因子接口与5日反转因子审核](reviews/M2D-factor-extension-review.md)
- [M2E：20日波动率、窗口审计与M2收口审核](reviews/M2E-rolling-volatility-review.md)
- [M3A：多因子评分与目标组合审核](reviews/M3A-target-portfolio-review.md)
- [M3B：账户快照与T+1订单意图审核](reviews/M3B-order-plan-review.md)
- [M3C：执行限价与Broker模拟成交审核](reviews/M3C-broker-simulation-review.md)
- [M3D：完整账户账本与T+1结算审核](reviews/M3D-account-ledger-review.md)
- [M3E：日频历史回放与绩效审核](reviews/M3E-daily-replay-review.md)
- [M4A：可恢复每日模拟交易运行审核](reviews/M4A-daily-paper-run-review.md)
- [M4B：强制盘前订单风险闸门审核](reviews/M4B-pretrade-risk-review.md)
- [M4C：模拟交易日终运营与复盘收口审核](reviews/M4C-paper-operations-review.md)
- [M5A：一键端到端作品集验收审核](reviews/M5A-end-to-end-acceptance-review.md)
- [M5B：作品集架构、血缘与产物导航审核](reviews/M5B-portfolio-presentation-review.md)
- [M5C：可移交输入包与干净环境交付审核](reviews/M5C-portable-delivery-review.md)
- [M6A：专业只读量化观察台审核](reviews/M6A-quant-observatory-review.md)
