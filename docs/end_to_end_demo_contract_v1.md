# 端到端作品集验收演示契约 V1

## 目的

M5A提供一条可重复执行的命令，从已验证的真实BaoStock研究样本开始，在空输出目录中重新生成：

```text
三个固定因子
-> 多因子目标组合
-> A股执行限价
-> 正常盘前审批与模拟交易
-> 严格缩量审批与模拟交易
-> 账户、T+1、风险、持仓对账、运营告警
-> 验收摘要与检查表
```

演示不重新联网采集。输入样本Manifest已经绑定真实BaoStock Universe与行情版本；验收会显式检查两个父版本的
`source=baostock`。输出目录不复用M2-M4的因子、组合、订单、成交、账户或运营产物。

## 一条命令

固定配置位于`configs/m5a_demo.json`：

```powershell
.\.venv\Scripts\python.exe scripts/run_end_to_end_demo.py `
  --config configs/m5a_demo.json `
  --output-root runtime/m5a-demo
```

正式证据额外显式绑定实现提交：

```powershell
.\.venv\Scripts\python.exe scripts/run_end_to_end_demo.py `
  --config configs/m5a_demo.json `
  --output-root runtime/m5a-final `
  --code-commit 6528a205d70eaa4d84f6deb35435d3600c85f5b0
```

`--output-root`可以是不存在的目录。第一次运行创建全部下游产物；相同命令第二次运行必须复用全部子产物和Demo。

另一台机器可以通过`--input-bundle`与`--input-root`安装固定输入并运行相同验收，详见
[可移交演示输入包契约V1](demo_input_bundle_contract_v1.md)。

## 固定输入

```text
sample_id: csi300-dev-20240520-m1j
analysis: 2024-05-20..2024-06-21
demo sessions: 2024-05-20..2024-05-23
initial cash: 1,000,000.00元
```

固定三个代表性因子：

```text
momentum_20       higher_is_better=true
reversal_5        higher_is_better=true
volatility_20     higher_is_better=false
```

M5A不接受第四个因子。请求模型要求恰好三个唯一数据集ID，避免作品集验收重新打开已经关闭的因子扩展阶段。

## 重建阶段

### 因子

三个因子均调用`FactorDatasetBuilder`，从研究样本重新计算因子值、标签、对齐观测和验证报告。
每个数据集必须产生480行因子值，并绑定同一个研究样本内容哈希。

### 目标组合

`TargetPortfolioBuilder`只读取新生成数据集的无标签因子信号，执行每日MAD缩尾、Z-score、方向调整和等权综合分，
每5个交易日选择Top 5，单股19%，现金预留5%。验收基线为5个调仓日、25行目标持仓。

### 执行限价

`PriceLimitBuilder`从同一研究样本重新生成2024年执行限价。验收基线为1,500行，零不支持行、零观察价格越界。

### 正常运营链

正常链运行4个共同交易日：

- 5月20日收盘生成并批准62,600股；
- 5月21日Broker成交62,600股，账户与目标全部匹配；
- 5月22日无成交，62,600股完成T+1解锁；
- 5月23日继续估值，最终权益1,002,084.96元。

### 严格运营链

严格链只在首日把单笔金额上限设为10万元，次日从父日自动继承。5笔全部缩量，批准并成交32,800股；
执行日账户与Broker一致，同时保留5条目标偏差。信号日与执行日各发布5条WARNING，没有CRITICAL。

## 验收检查

`acceptance_checks.parquet`固定发布16项：

```text
DATA               REAL_BAOSTOCK_PARENTS
DATA               FIXED_SAMPLE_SIZE
LINEAGE            FACTORS_SHARE_SAMPLE
RESEARCH           THREE_FIXED_FACTORS
RESEARCH           FACTOR_ROW_COUNTS
PORTFOLIO          TARGET_POSITION_ROWS
EXECUTION_RULES    PRICE_LIMIT_COVERAGE
NORMAL_TRACK       NORMAL_APPROVAL_AND_FILL
NORMAL_TRACK       NORMAL_RECONCILIATION
NORMAL_TRACK       NORMAL_OPERATIONS_CLEAR
NORMAL_TRACK       NORMAL_FINAL_EQUITY
ACCOUNT            T1_RELEASE
STRICT_TRACK       STRICT_SCALE_AND_FILL
STRICT_TRACK       STRICT_DEVIATIONS_VISIBLE
STRICT_TRACK       STRICT_WARNINGS_VISIBLE
OPERATIONS         NO_CRITICAL_ALERTS
```

每行包含期望值、观察值、证据产物ID和说明。任一检查失败时，Demo状态为`FAIL`，CLI发布失败证据后返回非零退出码。

## 不可变产物

```text
end_to_end_demos/{demo_id}/
  demo_summary.json
  acceptance_checks.parquet
  manifest.json
```

Manifest绑定：

- 验收请求与代码提交；
- 外部真实研究样本；
- 三个新因子数据集；
- 新目标组合与限价；
- 4个正常运营包；
- 2个严格运营包；
- 摘要与检查表文件哈希。

加载时验证所有本地子Manifest文件哈希。重复构建还会重新加载外部样本并比较全部父引用，因此上游身份变化不能
静默复用旧Demo。

## 当前边界

- 演示从已发布研究样本开始，不重新联网采集BaoStock；
- 只演示首个信号周期和后续两个无成交日，不替代24日完整历史回放；
- 固定基线只证明可复现性和工程正确性，不证明策略有效；
- 不启动Web服务、调度器或真实券商连接；
- 输出目录需要可写；本机模式要求上游M1数据与研究样本已存在，包模式则从已验证ZIP安装隔离输入根目录。
