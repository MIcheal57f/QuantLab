# AShare Quant System 作品集导览

## 阅读目标

本页回答三个问题：系统由哪些模块组成，数据如何从真实A股来源流到研究、回测和模拟交易，以及审核者应从哪里找到关键证据。

项目边界保持为A股、日频、单机、Python优先。它展示的是一条可解释、可复现、可恢复的量化工程链路，不连接真实券商，
也不以短样本收益证明策略有效。

## 系统总架构图

```mermaid
flowchart LR
    subgraph Inputs["输入与时钟"]
        BaoStock["BaoStock<br/>证券与日行情"]
        Bundle["M5C固定输入包<br/>私下交付 + SHA-256"]
        Config["显式配置<br/>日期、因子、组合与风险参数"]
        HistoryClock["历史交易日时钟"]
        DailyClock["单日推进时钟"]
    end

    subgraph Domains["领域模块"]
        Data["data<br/>采集、校验、版本与PIT样本"]
        Research["research<br/>因子、标签、评价与预处理"]
        Portfolio["portfolio<br/>多因子评分与目标组合"]
        Execution["execution<br/>订单、盘前风险、Broker、账户与T+1"]
        Valuation["valuation<br/>收盘估值与账户守恒"]
    end

    subgraph Modes["运行编排"]
        Backtest["backtest<br/>历史日期快速回放"]
        DailyRun["paper_trading.daily_run<br/>每次推进一个交易日"]
        Operations["paper_trading.operations<br/>对账、告警与下一动作"]
        Acceptance["acceptance<br/>一键重建与结构化验收"]
    end

    Artifacts["不可变产物<br/>Parquet / JSON / CSV + Manifest + SHA-256"]
    Dashboard["dashboard<br/>只读快照 API + React 量化观察台"]

    BaoStock --> Data
    Bundle -. "安全安装已验证父版本" .-> Data
    Config --> Data
    Config --> Research
    Config --> Portfolio
    Config --> Execution
    Data --> Research
    Research --> Portfolio
    Portfolio --> Execution
    Execution --> Valuation

    HistoryClock --> Backtest
    DailyClock --> DailyRun
    Portfolio --> Backtest
    Portfolio --> DailyRun
    Backtest -. "调用共享领域逻辑" .-> Execution
    Backtest -. "调用共享领域逻辑" .-> Valuation
    DailyRun -. "调用共享领域逻辑" .-> Execution
    DailyRun -. "调用共享领域逻辑" .-> Valuation
    DailyRun --> Operations

    Acceptance -. "重建" .-> Research
    Acceptance -. "重建" .-> Portfolio
    Acceptance -. "重建正常与严格链" .-> Operations

    Data --> Artifacts
    Research --> Artifacts
    Portfolio --> Artifacts
    Execution --> Artifacts
    Valuation --> Artifacts
    Backtest --> Artifacts
    DailyRun --> Artifacts
    Operations --> Artifacts
    Acceptance --> Artifacts
    Artifacts --> Dashboard
```

### 模块边界

| 模块 | 负责 | 明确不负责 | 主要实现 |
|---|---|---|---|
| 数据 | BaoStock适配、五张规范表、数据版本、历史股票池、point-in-time研究样本 | 因子计算和账户状态 | [ingestion.py](../src/ashare_quant/data/ingestion.py)、[research_sample.py](../src/ashare_quant/data/research_sample.py) |
| 研究 | 三个代表性因子、未来收益标签、Rank IC、分组收益、MAD缩尾、Z-score | 下单和修改账户 | [factor_dataset.py](../src/ashare_quant/research/factor_dataset.py)、[factor_analysis.py](../src/ashare_quant/research/factor_analysis.py) |
| 组合 | 因子方向、等权评分、Top N、目标权重和现金预留 | 直接产生真实持仓 | [target_portfolio.py](../src/ashare_quant/portfolio/target_portfolio.py) |
| 执行 | 订单意图、100股取整、风险通过/拒绝/缩量、涨跌停、费用、成交和T+1账本 | 修改因子值或静默抹去偏差 | [order_plan.py](../src/ashare_quant/execution/order_plan.py)、[pretrade_risk.py](../src/ashare_quant/execution/pretrade_risk.py)、[broker.py](../src/ashare_quant/execution/broker.py)、[account_ledger.py](../src/ashare_quant/execution/account_ledger.py) |
| 历史回放 | 替换为历史时钟，逐调仓周期复用组合与执行核心 | 维护每日恢复状态 | [daily_replay.py](../src/ashare_quant/backtest/daily_replay.py) |
| 每日模拟 | 一次推进一个共同交易日，保存状态机、日报、估值、风险和持仓对账 | 批量重写历史或绕过盘前风险 | [daily_run.py](../src/ashare_quant/paper_trading/daily_run.py) |
| 运营 | 从父日解析状态，汇总盘前、成交、账户、偏差、告警和下一动作 | 实现第二套交易逻辑 | [operations.py](../src/ashare_quant/paper_trading/operations.py) |
| 验收 | 从真实已验证样本重建下游链路并发布16项结构化检查 | 重新联网采集或引入演示专用金融算法 | [end_to_end.py](../src/ashare_quant/acceptance/end_to_end.py) |

架构的核心不变量是：目标不等于订单，订单不等于成交，成交不等于账户；历史回放与每日模拟只替换时钟和编排方式，
不能复制或改写这些领域规则。

## 数据血缘图

```mermaid
flowchart TB
    BaoStock["BaoStock API"]
    Raw["原始请求证据<br/>requests.jsonl + raw manifest"]
    Canonical["规范数据版本<br/>instruments / calendar / bars / status / adjustment factors"]
    Universe["历史股票池<br/>有界成员区间"]
    Sample["PIT研究样本<br/>父Universe + 父行情Manifest"]
    Portable["M5C可移交输入包<br/>19文件 + 逐文件SHA-256"]

    Factors["三个因子数据集<br/>momentum_20 / reversal_5 / volatility_20"]
    Evaluation["研究评价支线<br/>Rank IC / 分组收益 / MAD / Z-score"]
    Target["目标组合<br/>按日MAD + Z-score + 方向调整 + Top 5"]
    Limits["A股执行限价覆盖表"]

    Orders["T日收盘订单意图"]
    Pretrade["盘前风险决策<br/>批准 / 拒绝 / 100股缩量"]
    Broker["T+1 Broker结果<br/>成交 / 拒绝 / 跳过 + 费用"]
    Ledger["完整账户账本<br/>现金、持仓、流水、待结算"]
    Daily["收盘估值、事后风险<br/>目标/预期/实际持仓对账"]
    Ops["运营包<br/>日报、告警、CSV对账、下一动作"]

    Replay["M3E历史回放<br/>24日净值、回撤、Sharpe、换手与成本"]
    Demo["M5A端到端验收<br/>summary + 16 checks + manifest"]
    Observatory["M6A量化观察台<br/>回测 / 组合 / 执行 / 账户 / 运营 / 血缘"]

    BaoStock --> Raw --> Canonical
    BaoStock --> Universe
    Universe --> Sample
    Canonical --> Sample
    Universe --> Portable
    Canonical --> Portable
    Sample --> Portable
    Sample --> Factors
    Portable -. "目标机验证安装" .-> Factors
    Factors --> Evaluation
    Factors --> Target
    Sample --> Limits

    Target --> Orders --> Pretrade --> Broker --> Ledger --> Daily --> Ops
    Limits --> Broker
    Target --> Daily
    Ledger -. "下一交易日父账户" .-> Orders

    Sample -. "历史行情" .-> Replay
    Target -. "目标" .-> Replay
    Limits -. "执行约束" .-> Replay

    Sample --> Demo
    Factors --> Demo
    Target --> Demo
    Limits --> Demo
    Ops --> Demo
    Replay --> Observatory
    Demo --> Observatory
```

研究评价是独立证据支线：未来收益标签用于评价因子，不进入目标组合。目标组合只读取无标签因子信号，并在调仓日完成横截面
MAD缩尾、Z-score、方向调整和等权合成。交易时间语义是T日收盘生成意图，T+1日使用当日行情模拟成交，再由账户模块更新现金、
持仓、成本和待结算数量。

每个正式产物的Manifest都保存请求、父产物ID、父Manifest内容哈希、文件哈希和行数。加载器会重新校验本地文件及父引用，
因此血缘不是只画在文档里的逻辑关系。

## 关键产物导航

`runtime/`是可重建的本地证据目录，不进入Git。仓库内长期保存契约、审核结论和重建命令；正式Parquet/JSON/CSV由对应命令生成。
阅读任何产物时先看`manifest.json`确认身份和父链，再查看摘要，最后下钻明细表。

| 想验证的问题 | 首要产物 | 正式位置 | 对应审核 |
|---|---|---|---|
| 数据是否来自真实BaoStock，版本是否冻结 | 数据版本Manifest、原始请求证据、研究样本Manifest | `runtime/m1j-final/manifests/v20240621-csi300-dev20-m1j.json`、`runtime/m1j-final/raw/baostock/m1j-csi300-dev20-20240301-20240621/`、`runtime/m1j-final/research_samples/csi300-dev-20240520-m1j/` | [M1J审核](reviews/M1J-research-sample-review.md) |
| 因子是否有明确时间和窗口语义 | `factor_values.parquet`、`aligned_observations.parquet`、`validation_report.json` | `runtime/m5a-final/research_datasets/<dataset-id>/`；ID为`m5a-momentum20`、`m5a-reversal5`、`m5a-volatility20` | [M2E审核](reviews/M2E-rolling-volatility-review.md) |
| 因子评价是否独立且可复现 | `analysis_summary.json`、`daily_metrics.parquet`、`quantile_summary.parquet` | `runtime/m2b-final/factor_analyses/momentum20-t1t5-m2b/`和`runtime/m2e-final/factor_analyses/volatility20-t1t5-m2e-analysis/` | [M2B审核](reviews/M2B-factor-analysis-review.md) |
| 多因子如何变成目标持仓 | `factor_score_components.parquet`、`composite_scores.parquet`、`target_positions.parquet` | `runtime/m5a-final/target_portfolios/m5a-three-factor-top5/` | [M3A审核](reviews/M3A-target-portfolio-review.md) |
| 回测是否计算净值、回撤、Sharpe、换手和成本 | `performance_summary.json`、`daily_values.parquet`、`rebalance_events.parquet` | `runtime/m3e-final/backtests/three-factor-top5-replay-m3e/` | [M3E审核](reviews/M3E-daily-replay-review.md) |
| 原订单是否经过强制盘前风险审批 | `order_intents.parquet`、`risk_decisions.parquet`、`broker_orders.parquet` | `runtime/m5a-final/order_plans/ashare-e2e-m5a-strict-20240520-orders/`和`runtime/m5a-final/pretrade_risk/ashare-e2e-m5a-strict-20240520-pretrade-risk/` | [M4B审核](reviews/M4B-pretrade-risk-review.md) |
| Broker实际成交了什么，费用如何落地 | `execution_outcomes.parquet` | `runtime/m5a-final/broker_simulations/ashare-e2e-m5a-strict-20240521-broker/` | [M3C审核](reviews/M3C-broker-simulation-review.md) |
| 账户是否不只是余额计算 | `account_snapshot.json`、`cash_ledger.parquet`、`position_ledger.parquet`、`positions.parquet`、`pending_settlements.parquet` | `runtime/m5a-final/account_ledgers/ashare-e2e-m5a-strict-20240521-account/` | [M3D审核](reviews/M3D-account-ledger-review.md) |
| 每日运行能否发现风险和持仓偏差 | `daily_report.json`、`risk_checks.parquet`、`position_reconciliation.parquet`、`valuation_positions.parquet` | `runtime/m5a-final/paper_daily_runs/ashare-e2e-m5a-strict-20240521/` | [M4A审核](reviews/M4A-daily-paper-run-review.md) |
| 中断后是否可恢复、重复运行是否幂等 | `state.json`、`request.json`、`history.jsonl` | `runtime/m5a-final/paper_run_journals/ashare-e2e-m5a-strict-20240521/` | [M4A审核](reviews/M4A-daily-paper-run-review.md) |
| 操作人员每天看什么 | `operations_report.json`、`alerts.parquet`、`position_reconciliation.csv` | `runtime/m5a-final/paper_operations/ashare-e2e-m5a-ops-strict-20240521/` | [M4C审核](reviews/M4C-paper-operations-review.md) |
| 整条链路是否通过统一验收 | `demo_summary.json`、`acceptance_checks.parquet`、`manifest.json` | `runtime/m5a-final/end_to_end_demos/ashare-e2e-m5a/` | [M5A审核](reviews/M5A-end-to-end-acceptance-review.md) |
| 新机器能否在没有原`runtime/`时复现 | `bundle_manifest.json`、正式ZIP SHA-256、干净环境Demo | `runtime/m5c-final/ashare-e2e-m5a-input-v1.zip`和`runtime/m5c-final/demo-output/` | [M5C审核](reviews/M5C-portable-delivery-review.md) |

### 两条代表性证据链

正常链证明基线流程守恒：请求、批准和成交均为62,600股，账户与目标无偏差，最终权益为1,002,084.96元，运营层零WARNING。

严格链证明风险不是报告装饰：原订单仍请求62,600股，盘前风险按单笔10万元上限把5笔订单缩量为32,800股；Broker只能消费批准批次，
账户与实际成交一致，未达到的5个原目标继续进入持仓偏差和WARNING，全链没有CRITICAL。

M3E的24日历史回放总收益为-3.9163%、最大回撤为5.2151%、Sharpe为-3.5881。保留负结果是有意的：该阶段验证回放、成本、
换手和账户归因是否正确，不把短样本包装成有效策略。

## 最短演示路径

1. 阅读本页两张图，先确认系统边界和血缘。
2. 阅读[M5A审核](reviews/M5A-end-to-end-acceptance-review.md)，查看固定身份、16项验收和不可变哈希。
3. 从项目作者处取得固定输入包，核对SHA-256后，在空输入和输出目录重建M2-M4下游产物：

```powershell
.\.venv\Scripts\python.exe scripts/run_end_to_end_demo.py `
  --config configs/m5a_demo.json `
  --input-bundle .\ashare-e2e-m5a-input-v1.zip `
  --input-root runtime/portable-input `
  --output-root runtime/portable-output
```

4. 先打开`runtime/portable-output/end_to_end_demos/ashare-e2e-m5a/demo_summary.json`和`acceptance_checks.parquet`，再沿Manifest下钻正常链或严格链。输入包格式和公开分发边界见[可移交演示输入包契约](demo_input_bundle_contract_v1.md)。
5. 需要完整回测指标时转到[M3E审核](reviews/M3E-daily-replay-review.md)；需要每日恢复和运营控制时转到[M4A审核](reviews/M4A-daily-paper-run-review.md)与[M4C审核](reviews/M4C-paper-operations-review.md)。

## 面试讲解主线

建议先讲“为什么这样分层”，再讲指标。核心叙述可以压缩为：真实BaoStock数据经过契约校验和point-in-time样本绑定；三个代表性因子完成研究闭环后停止扩因子；
无标签信号进入多因子目标组合；订单、盘前风险、Broker和账户严格分离；同一领域逻辑同时服务历史回放与每日模拟；最后以正常/严格双链和不可变Manifest证明守恒、风险约束、
T+1、对账、恢复与幂等。策略短样本表现为负，因此项目价值落在工程正确性而不是收益宣传。

更细的字段、状态和失败规则由[文档索引](INDEX.md)中的契约、ADR和阶段审核负责，本页不复制它们。
