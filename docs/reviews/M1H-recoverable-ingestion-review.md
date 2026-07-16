# M1H：真实数据可恢复发布审核

## 一句话结果

项目已经把BaoStock真实查询升级为可审计、可恢复、幂等的五表数据发布任务：
原始响应、规范检查点、正式Parquet和最终Manifest形成完整证据链。

## 本步完成了什么

- 每次BaoStock接口调用保存参数、原始字段、原始字符串行、时间和错误结果。
- 每个attempt生成原始证据Manifest并计算SHA-256。
- 网络成功后保存五张规范表检查点，发布失败无需重新联网。
- 新增`CREATED → FETCHING → FETCHED → VALIDATED → PUBLISHING → PUBLISHED`状态机。
- 失败统一进入`FAILED`，状态历史追加保存。
- 五张内存表可以直接进入Parquet发布，不再绕道CSV。
- 最终Manifest schema v2引用原始证据Manifest。
- 发布中断后可以根据所有权日志安全清理本次孤立目录。
- 相同命令再次执行直接幂等复用，不登录BaoStock、不重复写入。
- 新增20个左右的证据、发布和恢复测试，全套测试达到107个。

## 真实验收结果

对两只真实股票、一个交易日执行正式采集：

```text
attempt=1
raw_provider_requests=7
raw_provider_rows=72
instruments=2
trading_calendar=2
bars_daily=2
daily_status=2
adjustment_factors=67
published_parquet_files=5
state=PUBLISHED
```

第二次执行相同命令返回`idempotent_reuse=true`，控制台没有BaoStock登录输出。
五张正式Parquet的行数和SHA-256全部与最终Manifest一致，原始证据Manifest哈希也一致。

## 现在怎样理解这一阶段

M1G解决的是“真实数据能否进入规范表”；M1H解决的是“这批数据以后还能否证明、恢复和重复运行”。
以后研究结果异常时，可以从最终Manifest回到检查点，再回到供应商原始字符串，而不是只能重新下载一遍猜原因。

## 与开源项目怎么比较

- Qlib更擅长记录模型实验与研究产物；本项目把可复现链路提前到供应商原始数据。
- RQAlpha的Bundle让回测消费准备好的数据；本项目公开展示Bundle之前的采集、校验和失败恢复过程。
- vn.py关注实时Gateway和断线重连；本阶段是收盘后批处理，因此选择状态文件和检查点，不引入实时事件线程。
- 通用工作流平台的调度更成熟；本项目暂时用最小状态机换取低部署成本和高可解释性。

## 本步新增或修改的文件

| 文件 | 作用 |
|---|---|
| `src/ashare_quant/data/evidence.py` | 原始请求证据对象、JSONL记录器和证据Manifest |
| `src/ashare_quant/data/ingestion.py` | 采集状态机、检查点、恢复、幂等和发布编排 |
| `src/ashare_quant/data/baostock_source.py` | 在规范化前把真实供应商响应送入证据记录器 |
| `src/ashare_quant/data/publisher.py` | 五表内存发布、证据绑定和发布中断恢复 |
| `src/ashare_quant/data/manifest.py` | 最终Manifest增加原始证据Manifest引用 |
| `scripts/ingest_baostock.py` | 正式真实采集命令入口 |
| `tests/unit/data/test_evidence.py` | 原始证据持久化、哈希、失败和安全路径测试 |
| `tests/integration/data/test_frame_batch_publication.py` | 五表发布、证据篡改和部分移动恢复测试 |
| `tests/integration/data/test_baostock_ingestion.py` | 幂等、供应商失败、检查点复用和请求冲突测试 |
| `.gitignore` | 防止运行状态和真实检查点进入Git |
| `docs/adr/ADR-007-recoverable-ingestion.md` | 正式记录恢复策略和取舍 |
| `docs/ingestion_workflow_v1.md` | 目录、文件、状态和命令说明 |
| `docs/comparisons/08-recoverable-ingestion.md` | 与Qlib、RQAlpha、vn.py和工作流平台比较 |

## 主要优点

- 真实数据版本拥有从原始响应到正式Parquet的可追溯链。
- 供应商失败与发布失败采用不同恢复方式。
- 同一任务可以放心重复执行。
- 篡改检查点或证据会立即失败。
- 不会因为一份同名陌生目录而自动删除用户文件。

## 主要缺点

- 原始、检查点和正式数据会重复占用空间。
- 当前没有文件锁，两个进程不能同时运行同一个run。
- 供应商失败仍按整个切片重试，尚未做到逐股票断点续传。
- 没有自动定时、告警、重试退避和历史清理。
- 当前真实切片仍只有两只股票和一个交易日。

## 验证结果

```text
Ruff: passed
Tests: 107 passed
Coverage: 94%
Dependency check: passed
Real BaoStock publication: passed
Second identical run: idempotent reuse passed
Raw evidence hash: passed
Five Parquet hashes and row counts: passed
Markdown local links: passed
```

## 审核方式

日常只需要看本文。想理解运行目录和恢复方法时看[工作流说明](../ingestion_workflow_v1.md)；
想审核为什么这样设计时看[ADR-007](../adr/ADR-007-recoverable-ingestion.md)；
想看开源项目差异时看[比较文档](../comparisons/08-recoverable-ingestion.md)。

## 下一步

进入M1I：建立正式的股票池/Universe模块。先选择一个规模可控的A股样本池，保存成分的生效区间，
避免幸存者偏差；然后用M1H采集器拉取一个小型多日真实数据集，为第一个20日动量因子做准备。
