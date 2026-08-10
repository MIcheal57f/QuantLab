# AShare Quant System

面向量化开发实习作品集的 **A 股日频量化研究、回测与模拟交易系统**。

项目从真实 BaoStock 历史数据出发，完整覆盖数据治理、Point-in-Time 股票池、因子研究、
组合构建、历史回放、模拟成交、账户账本、风险控制、日终运营和只读可视化。系统强调
**可解释、可复现、可审计、可恢复**，不以一条经过挑选的收益曲线证明策略有效。

> 当前结论：M0-M6A 工程链路已经完成；CSI800 2018-2024 Point-in-Time Universe、Market
> 数据版本和 Historical Research Sample 已于 2026-07-31 正式发布并校验通过。
> CSI800 因子、组合和样本外回测尚未发布，现有 20 股短区间结果仅用于工程验收。

## 目录

- [项目定位](#项目定位)
- [当前状态](#当前状态)
- [CSI800 正式数据](#csi800-正式数据)
- [系统架构](#系统架构)
- [数据血缘](#数据血缘)
- [如何避免未来数据泄露](#如何避免未来数据泄露)
- [研究、组合与执行语义](#研究组合与执行语义)
- [模拟交易与风险控制](#模拟交易与风险控制)
- [可视化观察台](#可视化观察台)
- [快速开始](#快速开始)
- [关键产物导航](#关键产物导航)
- [测试与质量门禁](#测试与质量门禁)
- [已知边界](#已知边界)
- [下一阶段](#下一阶段)

## 项目定位

系统固定在以下边界内：

| 维度 | 当前选择 |
| --- | --- |
| 市场 | 中国 A 股 |
| 频率 | 日频 |
| 数据源 | BaoStock 为 V1 主数据源；保留 Tushare 隔离适配器 |
| 运行形态 | 单机、Python 优先 |
| 存储 | Parquet / JSON / CSV + Manifest + SHA-256 |
| 研究范围 | `momentum_20`、`reversal_5`、`volatility_20` 三个代表性因子 |
| 组合 | 多因子横截面评分、Top N、目标权重、现金预留、定期调仓 |
| 执行 | T 日收盘生成意图，T+1 日模拟成交，A 股 100 股整手与 T+1 卖出约束 |
| 风控 | 盘前审批、事后检查、持仓对账、结构化告警 |
| 前端 | FastAPI 只读快照 API + React / TypeScript / ECharts |
| 非目标 | 高频、实盘券商连接、完整因子库、机构级分布式平台 |

设计参考 Qlib 的研究与实验管理、RQAlpha 的 A 股回测语义、vn.py 的订单/成交边界和
LEAN 的模块划分，但没有复制大型框架。项目只实现作品集需要的完整链路。

## 当前状态

| 阶段 | 能力 | 状态 |
| --- | --- | --- |
| M0 | 项目范围、非目标和工程原则 | 完成 |
| M1 | 数据契约、真实数据源、五表发布、可恢复采集、历史股票池、研究样本绑定 | 完成 |
| M2 | 三个因子、未来收益标签、Rank IC、分组收益、MAD 缩尾、Z-score | 完成并收口 |
| M3 | 多因子评分、Top 5、订单计划、Broker、账户账本、历史回放与绩效 | 完成 |
| M4 | 每日模拟运行、盘前风险闸门、持仓对账、日报、运营包和恢复 | 完成 |
| M5 | 一键端到端验收、架构与血缘、可移交输入包 | 完成 |
| M6A | 专业只读量化观察台 | 完成 |
| CSI800 | 2018-2024 PIT Universe、Market、Historical Sample | 正式发布 |
| CSI800 研究结果 | 三因子重算、2023 验证、2024 样本外组合回测 | 待执行 |

仓库保留两条用途不同的链路：

1. **CSI300 / 20 股演示链**：用于快速回归、完整执行链演示、M3-M6 验收和前端展示。
2. **CSI800 正式数据链**：用于后续中等规模因子研究、组合验证和样本外回测。

两条链不能混淆。README 中所有 `-3.916254%`、`24 个交易日`、`20 只股票`等指标均来自
演示链，不是 CSI800 策略结论。

## CSI800 正式数据

### 时间分区

所有边界集中在 [`configs/csi800_2018_2024.json`](configs/csi800_2018_2024.json)。

| 用途 | 区间 | 共同开市日 | 行情行数 | 使用规则 |
| --- | --- | ---: | ---: | --- |
| 行情预热 | 2017-11-01 至 2017-12-31 | 43 | 43,762 | 只为滚动窗口提供历史，不进入正式评价 |
| 研究集 | 2018-01-01 至 2022-12-31 | 1,215 | 1,419,865 | 因子研究、预处理和组合参数研究 |
| 验证集 | 2023-01-01 至 2023-12-31 | 242 | 306,965 | 验证研究选择，不反向修改研究期结论 |
| 样本外 | 2024-01-01 至 2024-12-31 | 242 | 304,448 | 完整执行回测、成本和风险评估 |
| 正式分析合计 | 2018-01-01 至 2024-12-31 | 1,699 | 2,031,278 | 研究、验证和样本外严格分区 |

包含预热期的 Market 行情共 `2,075,040` 行。

### 数据版本身份

正式版本绑定同一个代码提交：

```text
code_commit = 5dd35f2dfbc99ee8006f7609c0b2f96c62ea2da3
```

| 层级 | 不可变 ID | 状态 | 内容哈希 |
| --- | --- | --- | --- |
| Universe | `csi800-pit-2018-2024-v1` | `PASSED / PUBLISHED` | `d17d8626c34187c2914f8050570dcfe84695fc07c2f30f6a6fdc6028e897985f` |
| Market | `csi800-market-20171101-20241231-v1` | `PASSED / PUBLISHED` | `5ec264587ac1bc026e53b1455f58dc999ceeabe98af70eb76f7f893a4fbbb0c1` |
| Historical Sample | `csi800-history-2018-2024-v1` | `PASSED` | 请求哈希 `a315fb81782130b73d24088da25a4cf23536308335e60cc070c3186b22fe1b16` |

Market Manifest 文件 SHA-256 为：

```text
31adc9ca84560420e459f5e8565422dded90a8c38198ce5de9458ab55badebc2
```

### 数据规模

| 数据集 | 行数 | 说明 |
| --- | ---: | --- |
| `universes` | 1 | CSI800 定义与名义规模 |
| `universe_memberships` | 1,496 | 有效起止日期明确的历史成员区间 |
| Universe `instruments` | 1,308 | 2018-2024 期间出现过的历史上市实体 |
| Market `instruments` | 1,308 | 与历史成员并集严格一致 |
| `trading_calendar` | 5,236 | 上交所、深交所逐自然日记录 |
| `bars_daily` | 2,075,040 | 真实日线 OHLCV 与成交额 |
| `daily_status` | 2,096,230 | 停牌、ST 和可交易状态 |
| `adjustment_factors` | 20,157 | 复权因子历史 |
| Research Sample selected instruments | 1,308 | 确定性的历史成员并集 |

### Point-in-Time 股票池

CSI800 不是用今天的 800 只股票回填过去。系统从 BaoStock 历史 CSI300 与 CSI500 成分记录出发，
在每个成分修订边界构建当时的并集，并执行以下约束：

- CSI300 与 CSI500 同一有效日期不能出现重叠成员；
- 每个成员必须有明确的 `effective_from` 和 `effective_to`；
- 成员区间必须裁剪到真实上市日和退市日；
- 研究日只能使用当日有效成员，不能使用未来调入信息；
- 名义规模是 800，最多允许 1% 的临时空缺；
- 临时空缺必须能由前后完整组合、退市、上市或正常调仓共同解释；
- 无法解释的缺口直接阻止发布。

正式样本在开市日的实际成员数为 `799-800`：

```text
expected_members_per_date = 800
minimum_members_per_date  = 799
maximum_members_per_date  = 800
underfilled_open_days      = 25
configured_minimum         = 792
```

25 个开市日的 799 只不是静默缺数。例如 2021 年 CSI500 曾因退市证券退出、替代证券尚未上市，
在补位前短暂为 499 只。系统保留真实历史状态，不伪造一个提前上市或提前调入的成分股。

### 五张规范市场表

| 表 | 主键/粒度 | 主要字段 |
| --- | --- | --- |
| `instruments` | 一个上市实体一行 | `listing_id`、代码、交易所、上市日、退市日 |
| `trading_calendar` | 交易所 × 自然日 | 是否开市、市场可用时间、系统可用时间 |
| `bars_daily` | 上市实体 × 交易日 | OHLC、前收、成交量、成交额、数据版本 |
| `daily_status` | 上市实体 × 交易日 | 停牌、ST、状态原因、可用时间 |
| `adjustment_factors` | 上市实体 × 生效日 | 后复权因子、市场可用时间、数据版本 |

所有表都经过单表 Schema 和跨表校验。Market 发布只有在 53 个采集块全部成功、五表合并完成、
文件哈希生成且批次验证通过后才会创建最终 Manifest。

### 可恢复采集与证据链

市场数据按 25 只股票一个 chunk 采集，最后一块为 8 只，共 53 块。每块保存：

```text
request identity
-> raw requests.jsonl
-> raw evidence manifest
-> five checkpoint parquet files
-> chunk checkpoint manifest
-> final evidence_index.json
```

真实 CSI800 采集中出现过 BaoStock provider error 和 socket 长时间无响应。最终成功块包含
`c5.r2`、`c34.r2`、`c42.r3`、`c50.r2`、`c52.r2` 等重试记录。恢复时使用相同 `run_id`、
数据版本和请求参数，已经完成的块只校验并复用，未完成块重新采集。失败尝试继续保留作审计，
但最终 Evidence Index 只引用成功证据。

当前限制是 Market 适配器尚未给所有 BaoStock socket 调用增加进程级硬超时；遇到永久挂起时需要终止
当前进程，再运行同一命令。checkpoint 恢复逻辑已经在真实 53 块采集中验证。

### 数据异常与回滚

发布版本不可原地覆盖。假如新采集发现 BaoStock 当日数据异常：

1. 新采集使用新的 `run_id` 和 `data_version`；
2. 单表、跨表或业务校验失败时，不生成可见的正式 Manifest；
3. 已发布旧版本文件和 Manifest 保持不变；
4. 下游配置继续绑定旧版本，即完成逻辑回滚；
5. 修复后发布新版本，再显式切换父 Manifest；
6. 任何父版本变化都会改变下游内容哈希，不能被静默替换。

这里的“回滚”是重新选择一个已经验证的不可变版本，不是修改旧文件。

## 系统架构

```mermaid
flowchart LR
    subgraph Input["输入与时钟"]
        BaoStock["BaoStock\n真实A股数据"]
        Config["显式配置\n日期/因子/组合/风险"]
        HistoryClock["历史交易日时钟"]
        DailyClock["单日推进时钟"]
    end

    subgraph Domain["领域模块"]
        Data["data\n采集/契约/PIT/版本"]
        Research["research\n因子/标签/评价/预处理"]
        Portfolio["portfolio\n评分/排序/Top N/权重"]
        Execution["execution\n订单/风险/Broker/账户/T+1"]
        Valuation["valuation\n收盘估值/盈亏守恒"]
    end

    subgraph Orchestration["编排模式"]
        Backtest["backtest\n历史回放"]
        DailyRun["paper_trading.daily_run\n每日模拟"]
        Operations["paper_trading.operations\n日终运营"]
        Acceptance["acceptance\n端到端验收"]
    end

    Artifact["不可变产物\nParquet/JSON/CSV + Manifest + SHA-256"]
    Dashboard["dashboard\nFastAPI快照 + React观察台"]

    BaoStock --> Data
    Config --> Data
    Config --> Research
    Config --> Portfolio
    Config --> Execution
    Data --> Research --> Portfolio --> Execution --> Valuation
    HistoryClock --> Backtest
    DailyClock --> DailyRun
    Portfolio --> Backtest
    Portfolio --> DailyRun
    Backtest -. "复用" .-> Execution
    Backtest -. "复用" .-> Valuation
    DailyRun -. "复用" .-> Execution
    DailyRun -. "复用" .-> Valuation
    DailyRun --> Operations
    Acceptance -. "重建并验收" .-> Research
    Acceptance -. "重建并验收" .-> Portfolio
    Acceptance -. "重建并验收" .-> Operations
    Data --> Artifact
    Research --> Artifact
    Portfolio --> Artifact
    Execution --> Artifact
    Valuation --> Artifact
    Backtest --> Artifact
    DailyRun --> Artifact
    Operations --> Artifact
    Acceptance --> Artifact
    Artifact --> Dashboard
```

### 模块边界

| 模块 | 负责 | 明确不负责 | 主要实现 |
| --- | --- | --- | --- |
| `data` | 采集、五表契约、PIT Universe、Manifest、样本绑定 | 因子和交易 | [`src/ashare_quant/data`](src/ashare_quant/data) |
| `research` | 因子、标签、Rank IC、分组、MAD、Z-score | 下单和修改账户 | [`src/ashare_quant/research`](src/ashare_quant/research) |
| `portfolio` | 方向调整、多因子评分、Top N、目标权重 | 直接生成实际持仓 | [`target_portfolio.py`](src/ashare_quant/portfolio/target_portfolio.py) |
| `execution` | 订单、盘前风险、限价、Broker、账本、T+1 | 修改因子值 | [`src/ashare_quant/execution`](src/ashare_quant/execution) |
| `backtest` | 用历史时钟串联现有执行链 | 维护每日恢复状态 | [`daily_replay.py`](src/ashare_quant/backtest/daily_replay.py) |
| `paper_trading` | 一次推进一日、对账、告警、下一动作 | 编写第二套交易算法 | [`src/ashare_quant/paper_trading`](src/ashare_quant/paper_trading) |
| `acceptance` | 从已验证样本重建下游并结构化验收 | 联网采集 | [`src/ashare_quant/acceptance`](src/ashare_quant/acceptance) |
| `dashboard` | 加载已验证产物并发布只读快照 | 改订单、账户或风险状态 | [`src/ashare_quant/dashboard`](src/ashare_quant/dashboard) |

核心不变量：**目标不等于订单，订单不等于风险批准，批准不等于成交，成交不等于账户。**

## 数据血缘

```mermaid
flowchart TB
    BaoStock["BaoStock API"] --> Raw["原始请求证据\nrequests.jsonl + raw manifest"]
    Raw --> Canonical["规范市场数据\n5 tables + Manifest"]
    BaoStock --> Universe["CSI800历史Universe\n有界成员区间"]
    Canonical --> Sample["PIT Historical Sample"]
    Universe --> Sample

    Sample --> Factors["momentum_20\nreversal_5\nvolatility_20"]
    Factors --> Evaluation["Rank IC / 分组收益\nMAD / Z-score"]
    Factors --> Target["无标签多因子评分\nTop N目标组合"]

    Target --> Orders["T日收盘订单意图"]
    Orders --> Risk["盘前风险\nPASS/SCALE/REJECT"]
    Risk --> Broker["T+1模拟成交\n滑点/佣金/印花税"]
    Broker --> Ledger["账户账本\n现金/持仓/成本/T+1"]
    Ledger --> Daily["估值/事后风险/持仓对账"]
    Daily --> Ops["运营包\n日报/告警/CSV/下一动作"]

    Target -. "历史时钟" .-> Replay["日频历史回放"]
    Ledger -. "每日父状态" .-> Paper["可恢复每日模拟"]
    Replay --> Artifacts["不可变产物与父链哈希"]
    Paper --> Artifacts
    Ops --> Artifacts
    Artifacts --> Observatory["只读量化观察台"]
```

每个正式 Manifest 至少绑定请求、代码提交、父产物 ID、父 Manifest 内容哈希、文件 SHA-256、
行数和验证结果。加载时重新计算文件哈希并核对父引用，因此血缘关系是可执行约束，不只是文档图。

## 如何避免未来数据泄露

系统从五个层面限制未来信息：

1. **历史成分**：交易日 `t` 只读取覆盖 `t` 的 Universe 成员区间。
2. **上市生命周期**：成员区间裁剪到上市/退市日期，退市后的旧供应商快照不会继续产生样本。
3. **可用时间**：市场字段带 `market_available_at` 和 `system_available_at`，研究截止时间显式校验。
4. **因子与标签分离**：未来收益标签只进入评价支线，目标组合加载器只消费无标签因子数据集。
5. **执行错位**：T 日收盘生成信号和订单，Broker 只能在下一共同交易日 T+1 执行。

```mermaid
sequenceDiagram
    participant M as T日市场收盘
    participant F as 因子与目标组合
    participant R as 盘前风险
    participant B as T+1 Broker
    participant A as 账户账本
    participant O as 日终运营

    M->>F: 只提供T日及以前可用数据
    F->>R: 生成T日订单意图
    R->>B: 发布批准/缩量/拒绝批次
    B->>A: T+1成交结果与费用
    A->>O: 现金、持仓、成本、待结算
    O->>O: 估值、风险、对账、日报
```

研究/验证/样本外分区也是防泄露的一部分：2023 的验证结果不能反向调整 2018-2022 的研究选择，
2024 只用于最终样本外评估。

## 研究、组合与执行语义

### 三个固定因子

项目在三个代表性价格因子后结束 M2，不继续堆技术指标。

| 因子 | 公式 | 窗口 | 方向 |
| --- | --- | --- | --- |
| `momentum_20` | `P(t) / P(t-20) - 1` | 两个复权收盘价端点 | 高值优先 |
| `reversal_5` | `-(P(t) / P(t-5) - 1)` | 两个复权收盘价端点 | 高值优先 |
| `volatility_20` | 20 个连续简单收益率的样本标准差 | 21 个连续复权价格，`ddof=1` | 低值优先 |

`volatility_20` 不年化。窗口内缺失价格不前填、不后填、不跳过，也不缩短窗口。每行因子产物记录
窗口起点、终点和观测数，可复核“21 个价格 -> 20 个收益率 -> 1 个波动率”。

### 因子评价与预处理

- 未来收益标签使用显式 T+1 至 T+5 时间窗口；
- 每日横截面计算 Rank IC；
- 按五分组比较未来收益；
- 每日横截面进行 MAD 缩尾；
- 缩尾后做 Z-score 标准化；
- 原始值、处理值、每日状态和汇总结果分别发布；
- 负结果保持原样，不通过修改方向或过滤样本包装因子。

### 多因子目标组合

现有演示配置执行：

```text
三个因子按方向统一
-> 每日横截面MAD缩尾
-> Z-score
-> 等权综合评分
-> 股票排序
-> 每5个交易日调仓
-> Top 5
-> 每股19%目标权重
-> 预留5%现金
```

目标组合只描述“希望持有什么”，不直接下单，也不修改账户。CSI800 正式数据完成后会复用同一接口，
但 Top N、权重和调仓周期必须在研究期确定、在 2023 验证，不能直接沿用 20 股演示参数并宣称有效。

### 订单与模拟成交

订单计划比较目标数量与账户当前数量：

- 使用 T 日收盘价估算目标股数；
- 数量向下取整到 100 股；
- 卖出优先、买入随后；
- 订单只保存意图，不提前修改现金或持仓；
- Broker 在 T+1 使用执行日价格、滑点和费用模拟成交；
- 停牌、涨停买入、跌停卖出、限价缺失和资金不足都有结构化结果。

M5A 演示策略的默认成本假设为：

| 成本项 | 参数 |
| --- | ---: |
| 不利滑点 | 5 bp |
| 佣金 | 3 bp |
| 最低佣金 | 5 元 |
| 卖出印花税 | 5 bp |

费用由 Broker 计算并进入现金流和成本基础，回测层不会再按换手率重复扣费。

### 回测指标

每日权益来自真实账户状态：

```text
持仓市值 = 收盘价 × 数量
总权益   = 现金 + 持仓市值
总盈亏   = 总权益 - 初始权益
总盈亏   = 累计已实现盈亏 + 未实现盈亏
```

主要指标定义：

```text
daily_return[t]      = equity[t] / equity[t-1] - 1
cumulative_return[t] = equity[t] / initial_equity - 1
drawdown[t]          = equity[t] / running_peak[t] - 1
sharpe               = mean(daily_return) / std(daily_return, ddof=1) * sqrt(252)
turnover              = (buy_notional + sell_notional) / prior_close_equity
```

停牌且没有当日 Bar 时使用最近已知收盘价，并标记 `LAST_CLOSE_CARRY_FORWARD`；完全找不到历史估值价格时
拒绝运行。

### 已完成的短样本工程回放

M3E 在 20 只开发股票、24 个交易日上回放 5 次调仓和 37 笔成交：

| 指标 | 结果 |
| --- | ---: |
| 初始权益 | 1,000,000.00 元 |
| 最终权益 | 960,837.46 元 |
| 区间收益率 | -3.916254% |
| 最大回撤 | 5.215145% |
| Sharpe Ratio | -3.588091 |
| 累计双边换手率 | 5.485672 |
| 总交易成本 | 2,779.54 元 |

这些负结果证明系统会诚实保留费用、回撤和亏损，不证明策略有效，也不能解释为 CSI800 表现。

## 模拟交易与风险控制

### 完整账户状态

账户模块不只是“余额计算”。正式账本包含：

- 现金余额与逐笔现金流水；
- 持仓数量、可卖数量、锁定数量；
- 持仓成本基础与成本分摊；
- 已实现和未实现盈亏；
- T+1 待结算与解锁记录；
- 每次成交的幂等应用记录；
- 账户快照、持仓明细和父 Manifest。

Broker 只发布成交结果，账户模块才应用成交。重复成交 ID 会被拒绝或幂等识别，防止恢复时重复扣款。

### 强制盘前风险闸门

每笔订单只能产生：

- `PASS`：全量批准；
- `SCALE`：按 100 股整手向下缩量；
- `REJECT`：保留原订单和拒绝原因，但批准数量为零。

当前规则覆盖单笔金额、最低预计现金、最大单股权重、最大持仓数、T+1 可卖数量和上游订单状态。
Broker 只能消费风险模块发布的批准批次，不能绕过风险直接读取原订单。

端到端演示保留两条链：

| 链路 | 请求 | 批准 | 成交 | 目标偏差 | WARNING |
| --- | ---: | ---: | ---: | ---: | ---: |
| 正常链 | 62,600 股 | 62,600 股 | 62,600 股 | 0 | 0 |
| 严格链，单笔 10 万元上限 | 62,600 股 | 32,800 股 | 32,800 股 | 5 | 信号日 5 条、执行日 5 条 |

严格链说明风险控制真实改变了成交数量；未达到的原目标没有被删除，而是继续进入持仓偏差和告警。

### 每日模拟状态机

每日模拟每次只推进一个共同交易日：

```text
收盘后读取信号
-> 生成下一交易日订单
-> 盘前风险审批
-> T+1模拟成交
-> 更新完整账户账本
-> T+1解锁
-> 收盘估值
-> 事后风险检查
-> 目标/预期/实际持仓对账
-> 发布日报和运营包
```

每个运行保存 `request.json`、`state.json` 和 `history.jsonl`。父日 ID 决定入站订单、风险审批和账户，
相同请求重复执行会复用相同产物；Broker 后中断可以在下一次执行恢复，风险突破或对账失败会阻止后续发布。

### 日终运营包

运营层不实现第二套交易逻辑，只汇总：

- 当日信号、订单、风险审批与成交；
- 现金、持仓、已实现/未实现盈亏；
- T+1 待结算与解锁；
- 风险检查和分级告警；
- 目标、预期、实际持仓对账；
- 下一操作动作；
- JSON 报告、Parquet 明细和 CSV 对账表。

## 可视化观察台

观察台是实际可运行的前端，不使用 Streamlit。技术栈：

```text
FastAPI + Pydantic
React 19 + TypeScript + Vite
ECharts + Lucide Icons
```

左侧导航包含：

- 系统总览；
- 回测表现；
- 目标组合；
- 订单与执行；
- 账户账本；
- 运营与告警；
- 数据血缘。

后端启动时先加载并校验 M5C Demo 和 M3E 回测产物，再生成带内容哈希的只读快照。浏览器不能修改
订单、账户或风险状态。当前 `configs/m6_dashboard.json` 仍展示演示执行链和 M3E 短回放，尚未接入
CSI800 新研究结果，因为后者还没有生成。

API：

```text
GET /api/v1/health
GET /api/v1/snapshot
```

启动：

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,dashboard]"
npm --prefix frontend ci
npm --prefix frontend run build
.\.venv\Scripts\python.exe scripts/run_dashboard.py --config configs/m6_dashboard.json
```

打开 `http://127.0.0.1:8765`。

## 快速开始

### 环境要求

- Windows PowerShell；
- Git；
- Python 3.11-3.13；
- Node.js 与 npm，仅前端需要；
- 联网重采 CSI800 时需要可访问 BaoStock。

### 安装

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev,baostock,dashboard]"
npm --prefix frontend ci
```

### 重新构建或复用 CSI800 正式数据

`runtime/` 被 `.gitignore` 排除，正式数据需要在本机采集或从受控存储恢复。现有正式版本绑定固定提交，
复用时显式传入该提交：

```powershell
# Universe：已存在时执行不可变身份和文件校验后复用
.\.venv\Scripts\python.exe scripts/run_historical_expansion.py `
  --config configs/csi800_2018_2024.json `
  --stage universe `
  --code-commit 5dd35f2dfbc99ee8006f7609c0b2f96c62ea2da3

# Market + Historical Sample：支持按chunk断点续跑
.\.venv\Scripts\python.exe scripts/run_historical_expansion.py `
  --config configs/csi800_2018_2024.json `
  --stage sample `
  --code-commit 5dd35f2dfbc99ee8006f7609c0b2f96c62ea2da3
```

不要用不同提交覆盖同一个 `data_version`。代码、参数或来源身份变化时，应修改配置中的 `run_id`、
`data_version` 和 `sample_id`，发布新版本。

### 一键端到端工程验收

真实演示输入不进入公开 Git 仓库。固定输入包由项目作者单独提供：

```text
文件: ashare-e2e-m5a-input-v1.zip
SHA-256: f515472ceeea1e40e12295f3a227fe6d127649dfc94ec2fb3bbe522fcf355bec
```

校验并运行：

```powershell
Get-FileHash .\ashare-e2e-m5a-input-v1.zip -Algorithm SHA256

.\.venv\Scripts\python.exe scripts/run_end_to_end_demo.py `
  --config configs/m5a_demo.json `
  --input-bundle .\ashare-e2e-m5a-input-v1.zip `
  --input-root runtime/portable-input `
  --output-root runtime/portable-output
```

预期结果：

```text
status: PASS
passed_checks: 16
failed_checks: 0
```

第二次使用相同输入运行时，输入、子产物和 Demo 三层均应幂等复用。

### 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check .
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

## 关键产物导航

`runtime/` 是可重建的本地证据目录，不进入 Git。查看任一结果时，推荐按
`Manifest -> 摘要 -> 明细文件`的顺序阅读。

### CSI800 正式数据

| 目的 | 路径 |
| --- | --- |
| Universe Manifest | `runtime/csi800/universe/manifests/csi800-pit-2018-2024-v1.json` |
| Universe 原始证据 | `runtime/csi800/universe/raw/baostock/` |
| Market Manifest | `runtime/csi800/market/manifests/csi800-market-20171101-20241231-v1.json` |
| Market 验证报告 | `runtime/csi800/market/reports/csi800-market-20171101-20241231-v1.json` |
| 53 块证据索引 | `runtime/csi800/market/ingestion_runs/csi800-market-20171101-20241231-v1/attempt=0001/evidence_index.json` |
| Market 状态机 | `runtime/csi800/market/ingestion_runs/csi800-market-20171101-20241231-v1/state.json` |
| Historical Sample Manifest | `runtime/csi800/sample/research_samples/csi800-history-2018-2024-v1/manifest.json` |
| Historical Sample 验证报告 | `runtime/csi800/sample/research_samples/csi800-history-2018-2024-v1/validation_report.json` |
| 1,308 只历史实体清单 | `runtime/csi800/sample/research_samples/csi800-history-2018-2024-v1/selected_instruments.parquet` |

### 工程演示链

| 想验证的问题 | 关键产物 |
| --- | --- |
| 因子窗口与时间语义 | `runtime/m5a-final/research_datasets/<dataset-id>/` |
| 多因子如何变成目标持仓 | `runtime/m5a-final/target_portfolios/m5a-three-factor-top5/` |
| 收益、回撤、Sharpe、换手和成本 | `runtime/m3e-final/backtests/three-factor-top5-replay-m3e/` |
| 原订单和盘前风险审批 | `runtime/m5a-final/order_plans/`、`runtime/m5a-final/pretrade_risk/` |
| Broker 成交与费用 | `runtime/m5a-final/broker_simulations/` |
| 现金、持仓、成本和 T+1 | `runtime/m5a-final/account_ledgers/` |
| 每日风险和持仓对账 | `runtime/m5a-final/paper_daily_runs/` |
| 日终告警与下一动作 | `runtime/m5a-final/paper_operations/` |
| 16 项端到端验收 | `runtime/m5a-final/end_to_end_demos/ashare-e2e-m5a/` |
| 可移交包与干净环境输出 | `runtime/m5c-final/` |

## 主要命令入口

| 脚本 | 作用 |
| --- | --- |
| `scripts/run_historical_expansion.py` | CSI800 Universe、Market 和 Historical Sample 总入口 |
| `scripts/ingest_baostock_universe.py` | BaoStock 历史指数成分采集 |
| `scripts/build_historical_research_sample.py` | 历史成员并集行情采集与 PIT 样本绑定 |
| `scripts/build_factor_dataset.py` | 通用因子数据集 |
| `scripts/build_factor_analysis.py` | Rank IC 与分组收益 |
| `scripts/build_factor_preprocessing.py` | MAD 缩尾与 Z-score |
| `scripts/build_target_portfolio.py` | 多因子目标组合 |
| `scripts/build_order_plan.py` | T 日收盘订单意图 |
| `scripts/build_pretrade_risk.py` | 强制盘前风险审批 |
| `scripts/simulate_broker.py` | T+1 模拟成交与费用 |
| `scripts/apply_account_ledger.py` | 账户账本和 T+1 结算 |
| `scripts/run_daily_backtest.py` | 日频历史回放 |
| `scripts/run_daily_paper_trading.py` | 一次推进一个模拟交易日 |
| `scripts/run_paper_operations.py` | 日终运营包 |
| `scripts/run_end_to_end_demo.py` | 从验证样本重建下游并执行 16 项验收 |
| `scripts/run_dashboard.py` | 启动只读观察台 |

## 仓库结构

```text
ashare-quant-system/
├─ configs/                    # 固定运行参数
├─ docs/                       # 契约、ADR、比较、审核与导览
├─ frontend/                   # React / TypeScript 观察台
├─ scripts/                    # CLI编排入口
├─ src/ashare_quant/
│  ├─ data/                    # 数据、PIT、Manifest与发布
│  ├─ research/                # 因子、标签、评价与预处理
│  ├─ portfolio/               # 多因子目标组合
│  ├─ execution/               # 订单、风险、Broker、账户
│  ├─ backtest/                # 历史回放
│  ├─ paper_trading/           # 每日模拟与运营
│  ├─ acceptance/              # 可移交包与端到端验收
│  └─ dashboard/               # 验证快照与FastAPI
├─ tests/                      # unit + integration
└─ runtime/                    # 本地正式产物，Git忽略
```

## 测试与质量门禁

CSI800 正式数据发布后的最终验证：

```text
Python tests: 252 passed
Ruff: All checks passed
Historical Sample binding: PASS
Universe batch validation: PASS
Market five-table validation: PASS
Final file hash verification: PASS
53 checkpoint/evidence manifest hashes: PASS
53 successful requests.jsonl hashes: PASS
PIT member range: 799-800
```

测试覆盖的关键失败场景包括：

- Schema、主键、日期范围和跨表关系错误；
- 当前成分回填历史、重复成员和异常成员空缺；
- 篡改 Manifest、Parquet、原始证据或父哈希；
- 网络失败后的 chunk 恢复；
- 因子窗口缺失、排序错误和非有限值；
- 标签进入目标组合；
- 停牌、涨跌停、资金不足和费用后现金不足；
- T+1 不可卖和解锁；
- Broker 绕过盘前风险；
- 重复成交应用；
- 账户现金、成本和盈亏不守恒；
- 持仓对账不一致、风险突破和恢复后重复执行；
- 前端快照父产物或哈希不一致。

## 关键文档

- [低负担快速导览](docs/focus_friendly_project_guide.md)
- [总架构、数据血缘与产物导航](docs/portfolio_guide.md)
- [文档索引](docs/INDEX.md)
- [项目范围](docs/project_scope.md)
- [数据契约](docs/data_contracts.md)
- [BaoStock 历史股票池映射](docs/baostock_universe_mapping_v1.md)
- [研究样本契约](docs/research_sample_contract_v1.md)
- [因子定义与注册契约 V2](docs/factor_definition_contract_v2.md)
- [目标组合契约](docs/target_portfolio_contract_v1.md)
- [回测契约](docs/backtest_replay_contract_v1.md)
- [每日模拟交易契约](docs/daily_paper_trading_contract_v1.md)
- [盘前风险契约](docs/pretrade_risk_contract_v1.md)
- [日终运营契约](docs/paper_operations_contract_v1.md)
- [M3E 历史回放审核](docs/reviews/M3E-daily-replay-review.md)
- [M5A 端到端验收审核](docs/reviews/M5A-end-to-end-acceptance-review.md)
- [M6A 观察台审核](docs/reviews/M6A-quant-observatory-review.md)

## 已知边界

- CSI800 正式数据已经完成，但 CSI800 三因子、组合和样本外回测尚未发布；
- 现有 M3E 绩效来自 20 股、24 日开发样本，只验证工程链路；
- 不连接真实券商，不执行实盘订单；
- 不支持分钟/逐笔、融资融券、期货、期权或多市场；
- 回测账户尚未完整处理现金分红、送股、配股、拆并股和退市现金结算；
- 2024 执行限价使用有界的 A 股规则推导覆盖表，不是完整历年规则库；
- 没有基准、超额收益、Beta、行业归因和容量冲击模型；
- Broker 是日频全成或拒绝模型，不模拟盘中部分成交、撤单和盘口队列；
- BaoStock 可能出现网络错误和 socket 挂起，当前依赖 checkpoint + 同命令重启恢复；
- 前端是只读观察台，不是交易控制台；
- `runtime/` 不进入 Git，正式数据和演示输入需要受控交付或本机重建。

这些限制会在结果解释中显式保留，不会用文案掩盖。

## 下一阶段

项目不会继续优先增加技术因子。下一阶段按以下顺序推进：

1. 将三个固定因子绑定到 `csi800-history-2018-2024-v1`；
2. 在 2018-2022 研究期生成因子、评价和候选组合参数；
3. 在 2023 验证期冻结并验证组合规则；
4. 在 2024 样本外运行完整订单、成本、账户和风险回放；
5. 增加基准、超额收益和必要的组合风险暴露；
6. 将新的 CSI800 研究和回测 Manifest 接入观察台；
7. 保留演示链作为快速回归，不用它替代正式 CSI800 结论。

## 面试时的一句话介绍

> 我做了一个 A 股日频量化研究与模拟交易系统：从 BaoStock 真实历史数据和 Point-in-Time
> CSI800 股票池开始，完成三个可审计因子的研究、组合构建、T+1 订单与模拟成交、完整账户账本、
> 风险控制、每日恢复、端到端验收和 React 可视化；所有正式产物都通过 Manifest、父链哈希和
> 文件 SHA-256 保证可复现与防篡改。项目重点是完整量化工程链路，而不是包装短样本收益。
