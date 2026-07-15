# 数据架构比较

## 1. 比较范围

本文件比较固定版本的 Qlib、RQAlpha 和本项目拟采用的数据架构。详细源码证据见：

- [Qlib 数据层证据](../research/qlib-data-evidence.md)
- [RQAlpha 数据层证据](../research/rqalpha-data-evidence.md)

## 2. 逐项比较

| 维度 | Qlib | RQAlpha | 本项目决策 |
|---|---|---|---|
| 主要用途 | 大规模特征与AI研究 | 事件驱动回测和交易运行 | A股日频研究到每日模拟 |
| 公开入口 | `D.calendar/instruments/features` | 策略API + `DataProxy` | 小型 `DataRepository` 接口 |
| 研究返回结构 | `(instrument, datetime)` MultiIndex DataFrame | numpy结构化数组/Bar对象 | `(trading_date, listing_id)` 长表DataFrame |
| 日历 | 文本文件，Provider读取 | `trading_dates.npy` + Mixin | Parquet日历表 + Repository函数 |
| 证券有效期 | 标的对应一个或多个时间段 | 证券对象按上市日期版本化 | 独立 `listing_id`，代码与上市实体分离 |
| 行情存储 | 每标的每字段二进制文件 | 按资产类型集中HDF5 | 按数据版本和年份分区的Parquet |
| 复权 | `$factor`作为特征参与查询 | 独立累计因子，查询时调整 | 保存原始价和因子，查询时显式选择模式 |
| 停牌/ST | 通常表现为字段/过滤逻辑 | 独立日期集合 | 独立 `daily_status` 表 |
| 数据采集 | Collector → Normalize → Dump | Bundle下载/更新 | Raw → Normalize → Validate → Publish |
| 数据检查 | 字段、缺失、跳变、因子 | 文件、证券、日期唯一和覆盖 | 合并两者，并输出结构化问题与发布门禁 |
| PIT | 专用季度/年度财务PIT | 行情按执行阶段限时 | 通用双时间字段 + 固定数据版本 |
| 缓存 | 多层表达式/数据集缓存 | Store和方法级LRU | M1不做结果缓存，先保证版本正确 |
| 版本追踪 | 实验层较强，原始数据版本需外部管理 | Bundle整体更新，缺少通用版本清单 | 每次发布生成不可变manifest和内容哈希 |

## 3. 为什么不选择Qlib二进制布局

Qlib布局适合按标的和字段进行高吞吐特征读取，但本项目第一阶段更需要可检查、可查询和可追踪。

优点：单列读取快、存储紧凑、适合表达式引擎。

缺点：文件数量多，SQL分析不方便，数据来源与版本不直观，实现成本超过个人日频项目收益。

## 4. 为什么不选择RQAlpha HDF5 Bundle

RQAlpha Bundle适合事件引擎本地按证券读取，且包含A股运行所需的日历和状态数据。

优点：集中、读取快、运行依赖明确。

缺点：HDF5不利于通用查询和增量版本化，并发写入和Schema升级更复杂；pickle也不适合作为长期公共数据契约。

## 5. 为什么选择Parquet长表与DuckDB

本项目预计是数千万行以内的A股日频数据，单机列式文件已经足够。Parquet便于压缩、跨工具读取和按列扫描；DuckDB可以直接查询Parquet，不要求单独运行数据库服务。

优点：

- 数据文件可独立校验和哈希。
- 能直接用SQL检查重复、覆盖率和异常。
- Pandas、DuckDB和后续分析工具都能读取。
- 数据版本可以通过不可变目录和manifest固定。

缺点：

- 单标的极窄查询不一定比专用二进制/HDF5快。
- 分区不当会产生大量小文件。
- 更新不能原地修改，必须发布新版本。

这些缺点对单机日频项目可接受，而且“不能原地修改”反而有利于实验复现。

## 6. 我们采用的组合方案

```text
外部数据源
→ immutable raw payload
→ typed normalized tables
→ validation gate
→ immutable published data version
→ DuckDB views / DataRepository
→ research dataset or daily simulation
```

采用Qlib的：研究门面、历史股票池、PIT意识和数据分层。

采用RQAlpha的：交易日历、证券上市实体、状态分离、复权查询和运行前完整性检查。

本项目新增的重点：不可变manifest、两种可见时间、结构化校验结果和发布门禁。

## 7. 已知代价

- 第一版需要自己实现Schema和校验器。
- 数据供应商确定后，还要编写字段映射和更新时间规则。
- Parquet版本目录会占用额外空间，需要后续设计保留策略。
- 当前设计保证研究和模拟的时间正确性，但不承诺生产级实时数据延迟。
