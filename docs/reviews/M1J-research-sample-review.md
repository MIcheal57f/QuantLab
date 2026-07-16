# M1J：可复现研究开发样本审核

## 一句话结果

项目已经从2024-05-20当天的真实CSI300历史成员中确定性选出20只开发样本，
采集75个交易日行情，并用一个不可变Manifest绑定Universe、行情和代码版本。

## 本步完成了什么

- 新增不依赖输入行顺序的SHA-256确定性选样。
- 选样只读取指定日期的历史Universe成员，不读取当前成分名单。
- 新增父Manifest、父Parquet和原始证据哈希复核。
- 新增Universe证券与行情证券精确一致性检查。
- 新增共同交易日、历史行情、未来行情和每日状态覆盖门禁。
- 新增研究样本Manifest、验证报告和选中证券Parquet。
- 新增一条命令完成选样、M1H真实行情采集和最终绑定。
- 支持相同命令重复运行时同时复用行情版本和研究样本。

## 真实验收

```text
样本ID：csi300-dev-20240520-m1j
Universe版本：v20240621-csi300-m1i-final
行情版本：v20240621-csi300-dev20-m1j
代码提交：054d61a
选样日期：2024-05-20
行情范围：2024-03-01..2024-06-21
选中股票：20
上交所：13
深交所：7
共同交易日：75
选样日及以前交易日：52
选样日以后交易日：23
最少历史行情：52
最少未来行情：23
bars_daily：1500
daily_status：1500
trading_calendar：226
adjustment_factors：312
BaoStock请求：61
供应商原始行：1945
```

选中名单：

```text
002938.SZ 600104.SH 601155.SH 601818.SH 000538.SZ
300059.SZ 600061.SH 600176.SH 002920.SZ 600029.SH
600570.SH 600309.SH 601766.SH 300223.SZ 300308.SZ
601788.SH 601236.SH 601838.SH 600023.SH 300122.SZ
```

第二次相同运行返回：

```text
market_ingestion_reuse=true
idempotent_reuse=true
```

没有再次登录BaoStock，也没有产生新的供应商请求。

## 为什么这一步重要

如果只把20个代码写进配置文件，别人无法知道它们是否来自当时的CSI300、
是否经过人工挑选、行情是否后来被替换。M1J把选样规则和两个父数据版本一起锁定，
让第一个因子实验从一开始就具有可追溯身份。

这批20只股票不是为了证明策略有效，而是为了让因子、标签和回测模块在真实数据上
快速开发。正式因子结论仍要扩大到完整动态CSI300。

## 与开源项目怎么比较

- Qlib用Dataset组织Instrument、Feature、Label和时间分段，适合成熟研究工作流；
  本项目当前只实现进入Dataset之前的可审计样本绑定。
- RQAlpha用Bundle准备事件回测数据，适合稳定运行；本项目借鉴“运行前准备完整”，
  但使用Parquet和逐文件哈希，便于人工审核。
- 本项目没有复制两套框架，而是用一份轻量Manifest连接M1I历史股票池和M1H行情发布。

## 本步新增或修改的文件

| 文件 | 作用 |
|---|---|
| `src/ashare_quant/data/research_sample.py` | 确定性选样、父版本校验、覆盖门禁和样本Manifest发布 |
| `src/ashare_quant/data/__init__.py` | 对外公开研究样本接口 |
| `scripts/build_research_sample.py` | 一条命令完成选样、真实行情采集和样本绑定 |
| `tests/integration/data/test_research_sample.py` | 验证确定性、幂等、篡改阻断、证券一致和交易日门禁 |
| `docs/research_sample_contract_v1.md` | 说明样本字段、产物、校验规则和使用限制 |
| `docs/comparisons/10-research-sample-binding.md` | 与Qlib Dataset、RQAlpha Bundle和其他选样方式比较 |
| `docs/adr/ADR-009-research-sample-binding.md` | 记录为什么采用确定性小样本和双父版本绑定 |
| `docs/reviews/M1J-research-sample-review.md` | 当前阶段的一页审核入口 |
| `docs/INDEX.md` | 将M1J设为当前审核入口 |
| `README.md` | 更新项目状态和真实样本结果 |

## 主要优点

- 样本不是人工挑选，能够从父Universe自动重建。
- Universe和行情版本都记录文件哈希、内容哈希、源请求哈希和代码提交。
- 父文件被修改后，即使文件路径不变也不能进入研究。
- 20只股票包含真实跨交易所数据，且有完整预热和未来区间。
- 重复运行不会重新下载或覆盖现有样本。
- 采集集合与每日历史Universe的区别被明确保留。

## 主要缺点

- 20只股票不具有完整CSI300横截面代表性。
- 稳定哈希没有主动控制行业、市值或交易所比例。
- 研究样本元数据发布中断时没有独立状态机，部分目录会阻止静默重建。
- 当前只准备了原始规范数据，还没有正式Feature和Label表。
- 选样名单中的`601155.SH`在2024-06-17被调出CSI300，后续研究必须按日期过滤。

## 验证结果

```text
Ruff: passed
Tests: 127 passed
Coverage: 94%
Research-sample integration tests: 6 passed
Real sample selection: passed
Real market acquisition: passed
Parent Manifest binding: passed
All five market file hashes: passed
Selected instrument file hash: passed
Second identical run: idempotent reuse passed
```

关键身份：

```text
Universe Manifest content hash:
cbf6ed674db38d2370313aef033d904fced0688c2b902ed64b1021dc003510ad

Market Manifest content hash:
6d44edd0aea74d4dfa96ff67b41854d68302a855c22400b1dd0ed571d0696c5a

Research Sample Manifest content hash:
e0b0de4b4361dffc28a8b42c039def80a1b45af54532cf6368b9bebb11510e1e
```

## 审核方式

日常只看本文。想看样本文件和门禁时读[样本契约](../research_sample_contract_v1.md)；
想看为什么不用手工名单、完整CSI300或直接复制Qlib Dataset时读
[比较文档](../comparisons/10-research-sample-binding.md)；
想看正式决策和边界时读[ADR-009](../adr/ADR-009-research-sample-binding.md)。

## 下一步

进入M2A：在这份绑定样本上实现第一个20日动量因子和未来5日收益标签，
重点验证因子日期、价格窗口、标签开始日和历史Universe过滤，不先做多因子或机器学习。
