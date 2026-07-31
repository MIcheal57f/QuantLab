# AShare Quant System

面向量化开发实习作品集的 A 股日频量化研究与模拟交易系统。

项目从真实历史数据开始，逐步覆盖数据治理、因子研究、组合构建、
历史回放、每日模拟订单、风险检查、账户更新、持仓对账和复盘报告。
核心目标是证明系统设计、数据正确性、交易时间语义、测试与故障恢复能力，
而不是展示一条经过挑选的高收益曲线。

## 当前状态

`M6A - 专业只读量化观察台已完成；CSI800 2018-2024扩容基础设施已完成，正式数据发布进行中`

当前仓库同时保留两条用途不同的链路：

- 已完成的CSI300/20股链路用于快速回归、端到端演示和可移交作品集验收。
- 新的point-in-time CSI800链路用于扩大研究覆盖面，并形成研究、验证、样本外严格分离的正式结果。

旧链路中的短区间指标和回测结果不能解释为CSI800长期策略表现；在新的Universe、Market和
Research Sample Manifest全部发布前，也不能对外宣称CSI800扩容已经产生正式研究结论。

## CSI800历史扩容

扩容使用BaoStock历史CSI300与CSI500成分记录，在每个成分修订边界构建当时的CSI800并集。
系统强制两个子指数无重叠，并按供应商当日实际成分构建并集，不允许使用当前成分名单回填历史。
800是名义规模；退市与替代证券上市之间的短暂空缺只有在前后完整组合和上市生命周期能共同解释
时才允许，且最多不超过1%。历史样本Manifest会记录实际日成员数范围和空缺交易日数。
历史样本V2绑定研究期间出现过的全部成员，并允许股票中途进入、退出、上市或退市；因子面板只在
真实上市生命周期内生成状态行，最终是否可选仍由当日point-in-time成员关系决定。

固定数据边界如下：

| 用途 | 区间 | 使用方式 |
| --- | --- | --- |
| 行情预热 | 2017-11-01至2017-12-31 | 为20日窗口提供至少21个共同开市日 |
| 研究集 | 2018-01-01至2022-12-31 | 因子研究、预处理和组合参数研究 |
| 验证集 | 2023-01-01至2023-12-31 | 因子与组合验证，不回写研究选择 |
| 样本外 | 2024-01-01至2024-12-31 | 完整执行回测、交易成本和风险评估 |

本阶段只复用`momentum_20`、`reversal_5`和`volatility_20`，不继续增加技术因子。
2023年暂按因子与组合层验证处理；当前显式涨跌停推导规则只覆盖2024年，因此完整执行回测放在
2024样本外区间。

所有参数集中在[`configs/csi800_2018_2024.json`](configs/csi800_2018_2024.json)。
联网采集前安装BaoStock依赖，然后按阶段运行：

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,baostock]"

# 先发布2018-2024 point-in-time CSI800 Universe
.\.venv\Scripts\python.exe scripts/run_historical_expansion.py `
  --config configs/csi800_2018_2024.json `
  --stage universe

# 再按历史成员并集分块采集行情并发布Research Sample V2
.\.venv\Scripts\python.exe scripts/run_historical_expansion.py `
  --config configs/csi800_2018_2024.json `
  --stage sample
```

市场行情按25只股票一块持久化五张规范表。每个完成块都绑定请求身份、原始证据和文件哈希；网络或
发布中断后只补未完成块，所有块通过校验后才合并发布一个不可变Market Manifest。原20股采集入口
保持兼容；`scripts/ingest_baostock.py`仅在显式传入`--chunk-size`时启用分块运行器。

截至当前版本，CSI800扩容代码、配置和恢复测试已经完成，但真实CSI800 Universe与Market Manifest
尚未成功发布。一次实际Universe回溯已保存358条provider请求证据，随后因BaoStock单次请求长时间
阻塞而停止；系统没有生成或暴露半成品Manifest。正式结果必须等待Universe、Market和历史样本三层
父链全部校验通过。

## 可视化观察台

观察台不是独立计算器，也不修改订单、账户或风险状态。Python 服务启动时通过现有绑定加载器校验 M5C Demo 与 M3E 回测产物，浏览器只读取一个带内容哈希的快照。左侧导航覆盖系统总览、回测表现、目标组合、订单与执行、账户账本、运营与告警及数据血缘。

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,dashboard]"
npm --prefix frontend install
npm --prefix frontend run build
.\.venv\Scripts\python.exe scripts/run_dashboard.py --config configs/m6_dashboard.json
```

打开 `http://127.0.0.1:8765`。默认配置读取 `runtime/m5c-final/demo-output` 与 `runtime/m3e-final`；这些目录必须先存在并通过各自 Manifest/Hash 校验。API 只提供 `GET /api/v1/health` 和 `GET /api/v1/snapshot`。

## 快速验收

环境要求：Windows PowerShell、Git、Python 3.11至3.13。首次安装：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

固定包演示只需要核心依赖；`baostock`可选依赖仅在重新联网采集时需要。

真实BaoStock演示输入不进入公开Git仓库，由项目作者单独提供`ashare-e2e-m5a-input-v1.zip`。运行前核对：

```powershell
Get-FileHash .\ashare-e2e-m5a-input-v1.zip -Algorithm SHA256
```

预期SHA-256：`f515472ceeea1e40e12295f3a227fe6d127649dfc94ec2fb3bbe522fcf355bec`。

一条命令安装输入包并重建研究到运营链：

```powershell
.\.venv\Scripts\python.exe scripts/run_end_to_end_demo.py `
  --config configs/m5a_demo.json `
  --input-bundle .\ashare-e2e-m5a-input-v1.zip `
  --input-root runtime/portable-input `
  --output-root runtime/portable-output
```

预期输出为`status: PASS`、`passed_checks: 16`、`failed_checks: 0`。先查看
`runtime/portable-output/end_to_end_demos/ashare-e2e-m5a/demo_summary.json`和`acceptance_checks.parquet`，
再沿同目录`manifest.json`下钻关键产物。没有Git元数据的源码归档需要额外传入`--code-commit`。

当前已完成项目边界、数据契约、五张规范表Schema、不可变Manifest、
CSV/Parquet批次发布，以及Tushare和BaoStock两个隔离的数据适配器。
BaoStock路径不需要个人账号，已完成可恢复的五表行情采集，并发布2024-05-20至
2024-06-21的真实CSI300历史股票池。系统识别出2024-06-17的12进12出，
能够按日期返回当时恰好300只成员，避免使用当前名单回填历史。

当前又从2024-05-20历史成员中确定性选择20只开发样本，采集2024-03-01至
2024-06-21的75个真实交易日，使用研究样本Manifest绑定Universe、行情、
源请求和代码提交。在此基础上已生成480行20日动量、380行T+1到T+5标签和
380条最终对齐观测。系统明确识别`601155.SH`自2024-06-17退出CSI300后的
5条非成员记录，并阻止其进入研究观测。

当前已基于这380条固定观测完成19个交易日的Rank IC和五分组评价。Rank IC均值为
0.051942，未年化ICIR为0.161464，Q5-Q1平均T+1到T+5未来收益为1.705690%。
所有排名、分组、每日状态和汇总都以不可变分析产物发布，并绑定M2A父数据版本。

当前又完成每日横截面MAD缩尾与Z-score标准化。380条观测全部保留，19个日期全部处理成功，
其中36条观测在17个日期被缩尾。处理后Rank IC均值为0.054970，未年化ICIR为0.173122，
Q5-Q1平均未来收益仍为1.705690%。这个小样本差异只用于验证预处理和比较链路，
不能用来宣称因子质量已经提高。

当前已把动量专用计算抽成显式因子定义与注册接口，并新增`reversal_5`短期反转因子。
新的V2研究数据集完整保存公式、窗口、方向和依赖字段，同时继续复用M2B评价与M2C预处理。
真实样本中的反转Rank IC均值为-0.091218，未年化ICIR为-0.316209，Q5-Q1平均未来收益为
-1.703145%；预处理后仍为负。这个结果说明扩展链路能够诚实保留不支持研究假设的结果，
不能解释为反转因子有效。

当前又完成`volatility_20`滚动波动率因子。V3数据集逐行记录窗口起止日期和观测数；
所有480个有效因子行都由21个连续复权价格形成20个日收益率，并使用`ddof=1`样本标准差。
真实短样本Rank IC均值为-0.026315，低波动减高波动平均未来收益为-1.323359%；预处理后
结论未改变。这个负结果被原样保存，不能解释为低波动因子有效。

M2研究基础设施阶段至此结束，不再优先增加更多技术因子。当前已直接从三个无标签因子
数据集构建等权综合分，完成每5个交易日Top 5选股、每股19%目标权重和5%现金预留。
真实产物覆盖24个信号日和5次调仓，最后信号日为2024-06-21。组合层只输出目标权重，
不直接生成订单或修改账户。20只股票和19个评价日只用于
验证公式与工程正确性，不能用于宣称任何因子长期有效。相邻日期的T+1到T+5标签存在
重叠，也不能把分组收益直接连乘成策略净值。显式历史涨跌停价仍是进入模拟执行前必须补齐的已知缺口。

当前又从首个Top 5目标和100万元空仓账户生成5笔T+1买入意图。订单按T日收盘价估算并
向下取整到100股，执行日由交易日历确定为2024-05-21；预计买入945,538元，成本前保留
54,462元。订单仍只是计划，没有直接修改账户。

当前又为缺少显式涨跌停价的BaoStock样本发布独立执行限价覆盖表。2024-03-01至
2024-06-21共1,500行，其中主板1,200行按10%、创业板300行按20%推导；所有观察日高低价
都位于推导区间内。该规则只支持当前2024长期上市样本，不回写原始行情，也不泛化为完整
历年规则库。

首批5笔订单已由Broker按2024-05-21开盘价和5bp不利滑点模拟执行，5笔全部成交，买入金额
943,464.00元，佣金283.04元，费用后暂算现金56,252.96元。停牌、涨停买入、跌停卖出、
限价缺失和费用后现金不足均有结构化拒绝测试。Broker只发布成交结果，不直接修改账户。

当前又把这5笔成交应用到完整账户账本。日终现金56,252.96元，持有5只股票共62,600股，
持仓成本基础943,747.04元；成本与现金合计严格回到初始100万元。所有买入在2024-05-21
锁定且不可卖，5条待结算记录指定2024-05-22解锁。现金流水、持仓流水、成本分摊、已实现
盈亏、重复成交防护和账户快照均已实现。

当前又完成2024-05-20至2024-06-21的24交易日日频历史回放。5次目标调仓逐次经过订单、
Broker和账户父链，共成交37笔；每日权益使用现金加收盘持仓市值，不使用成本基础冒充净值。
真实区间收益率为-3.916254%，最大回撤5.215145%，Sharpe为-3.588091，累计双边换手率
5.485672，总交易成本2,779.54元。期末已实现亏损18,238.71元、未实现亏损20,923.83元，
与总亏损39,162.54元严格一致。该结果证明回放与归因链路能够诚实保留负结果，不证明策略有效。
M3组合与回测阶段至此完成。

当前又把同一链路拆成每天只推进一个共同交易日的可恢复模拟运行。2024-05-20收盘运行只生成
5月21日订单；5月21日运行执行5笔成交、更新完整账户并完成5只股票的目标/预期/实际持仓对账；
5月22日没有成交，仍沿用父账户、完成62,600股T+1解锁、收盘估值、风险检查和日报。三天18项
风险检查全部通过，权益与M3E同日期结果完全一致。固定测试证明Broker后中断可在第二次尝试恢复，
也证明风险突破会阻止下一信号订单、账户对账不一致会禁止发布。

当前又在订单计划与Broker之间加入不可绕过的盘前风险审批。正常策略5笔订单全部`PASS`，Broker从批准
批次成交62,600股，结果与M3/M4A一致；严格单笔10万元上限使5笔订单全部按100股缩量，Broker只能成交
批准的32,800股。严格账户与Broker数量完全一致，同时相对原目标保留5条`EXECUTION_DEVIATION`并在日报
标记`ATTENTION`。正式正常链又覆盖到2024-05-23，保留无成交日、T+1解锁、连续估值、事后风险、持仓对账
和恢复日志；6个正式日运行重跑全部幂等复用。M4B没有改写原订单意图，也没有把风险拒绝静默删除。

当前又完成面向日终操作的薄运营层。执行下一日时只需提供父日ID，系统会从父Manifest自动解析入站订单、
风险审批、有效账户和策略，再复用完整每日运行。正常4日链发布零告警；严格链在信号日发布5条盘前缩量告警，
执行日成交32,800股并发布5条目标偏差告警。每个运营日同时保存完整日报、盘前与成交摘要、分级告警、
下一动作和CSV持仓对账。正常与严格共6个运营日完全重跑时，日运行和运营包两层都幂等复用。

当前又完成一键端到端验收。固定配置从真实BaoStock研究样本开始，在空输出目录重新计算`momentum_20`、
`reversal_5`和`volatility_20`各480行，重新生成25行Top 5目标持仓、1,500行执行限价，以及正常4日和
严格2日运营链。16项检查覆盖数据来源、父链、因子、组合、限价、成交、账户、T+1、风险缩量、持仓偏差、
运营告警和最终权益，正式结果16项全部通过；相同命令第二次运行时全部子产物和Demo均幂等复用。

当前又完成作品集表达层。统一导览用总架构图说明领域模块与历史回放、每日模拟的共享关系，用数据血缘图说明
BaoStock、point-in-time样本、因子、组合、订单、风险、成交、完整账户、运营包和端到端验收之间的父链，
并按审核问题导航到正式Manifest、摘要和明细产物。导航明确展示现金与持仓流水、T+1待结算和持仓对账，
不把系统简化为余额或收益计算。

当前又完成可移交交付。正式真实输入被导出为19个文件、1.14 MB的确定性ZIP，每个成员都有大小和SHA-256；
安装器拒绝路径穿越、额外文件、篡改和资源超限，并在原子安装前重新验证完整研究样本父链。实现提交的无Git源码归档
在独立Python 3.11环境安装后，从该ZIP重建出16/16 PASS；相同命令第二次运行时输入、子产物和Demo三层均幂等复用。

## 关键文档

- [低负担快速导览：第一次了解项目从这里开始](docs/focus_friendly_project_guide.md)
- [CSI800 2018-2024固定配置](configs/csi800_2018_2024.json)
- [项目范围](docs/project_scope.md)
- [文档索引](docs/INDEX.md)
- [作品集导览：总架构、数据血缘与关键产物](docs/portfolio_guide.md)
- [当前阶段审核入口](docs/reviews/M6A-quant-observatory-review.md)
- [可移交演示输入包契约V1](docs/demo_input_bundle_contract_v1.md)
- [一键端到端验收审核](docs/reviews/M5A-end-to-end-acceptance-review.md)
- [端到端作品集验收演示契约V1](docs/end_to_end_demo_contract_v1.md)
- [模拟交易日终运营包契约V1](docs/paper_operations_contract_v1.md)
- [盘前订单风险审批契约V1](docs/pretrade_risk_contract_v1.md)
- [每日模拟交易运行契约V1](docs/daily_paper_trading_contract_v1.md)
- [盘前风险闸门实现比较](docs/comparisons/22-pretrade-risk-gate.md)
- [日终运营控制包实现比较](docs/comparisons/23-paper-operations-control-bundle.md)
- [端到端演示边界实现比较](docs/comparisons/24-end-to-end-demo-boundary.md)
- [每日模拟编排实现比较](docs/comparisons/21-daily-paper-run-orchestration.md)
- [ADR-023：Broker只消费盘前风险批准批次](docs/adr/ADR-023-enforced-pretrade-risk-gate.md)
- [ADR-024：日终运营从父日解析状态并发布控制包](docs/adr/ADR-024-parent-resolved-paper-operations.md)
- [ADR-025：作品集演示从真实验证样本重建下游产物](docs/adr/ADR-025-rebuild-demo-from-verified-sample.md)
- [ADR-022：每日模拟每次只推进一个交易日](docs/adr/ADR-022-one-session-recoverable-paper-run.md)
- [与 Qlib、RQAlpha 的定位比较](docs/comparisons/00-project-positioning.md)
- [ADR-000：项目边界](docs/adr/ADR-000-project-boundary.md)

## 核心原则

- 历史回放与每日模拟共享同一套策略、风控、订单和账户逻辑。
- 所有金融计算和账户变更由确定性代码执行。
- AI只负责配置草拟、代码检索和结果解释，不能绕过校验或风控。
- 每个模块先明确数据契约和时间语义，再实现代码和测试。
- 项目保持单市场、日频、单机和可解释，避免复制机构级平台复杂度。
