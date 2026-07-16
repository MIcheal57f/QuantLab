# 数据契约

## 1. 目的

本文件定义M1数据模块必须提供的表、字段、主键、时间语义和失败规则。后续Python Schema、Parquet布局、DuckDB视图和测试都以此为准。

## 2. 通用约定

- 交易日期使用 `date`，语义为 `Asia/Shanghai` 市场交易日，不使用无时区的午夜时间冒充事件时刻。
- 审计时间使用带UTC时区的 `timestamp`。
- 所有已发布数据版本不可原地修改；修正数据必须产生新版本。
- 所有研究和模拟查询必须显式传入 `data_version` 和 `as_of`。
- 价格在数据层保留供应商原始精度；规范成交量统一为股，规范成交额统一为人民币元。供应商单位转换必须发生在适配器边界；账户金额精度在执行模块另行定义。
- 缺失值保留为 `null`，不能用零代表缺失。

## 3. 两类标识

### `symbol`

供人阅读的规范证券代码，例如供应商代码映射后的A股代码。它可能在极端情况下被复用，不能单独作为永久实体主键。

### `listing_id`

表示一次具体上市实体的内部稳定ID。由交易所、证券代码和上市日期确定，其他事实表只引用 `listing_id`。

这样做借鉴了RQAlpha“代码加交易日期才能唯一定位证券”的修正，同时避免让运行时每次查询都重新消解证券历史。

## 4. `instruments`

一行表示一次上市实体。

| 字段 | 类型 | 约束/语义 |
|---|---|---|
| `listing_id` | string | 主键，稳定且不可变。 |
| `symbol` | string | 规范显示代码。 |
| `ticker` | string | 交易所内证券代码，保留前导零。 |
| `exchange` | enum | `SSE`、`SZSE`或`BSE`。 |
| `asset_type` | enum | V1固定为 `COMMON_STOCK` 或 `INDEX`。 |
| `name` | string | 证券简称，允许随版本更新。 |
| `list_date` | date | 上市日期。 |
| `delist_date` | date/null | 退市日期；未退市为null。 |
| `board` | string/null | 主板、创业板、科创板、北交所等。 |
| `lot_size` | int32 | 默认交易单位，必须大于0。 |
| `price_tick` | decimal/string | 最小价格变动单位。 |
| `currency` | string | V1固定为 `CNY`。 |
| `source` | string | 来源标识。 |
| `source_symbol` | string | 来源系统中的证券代码。 |
| `market_available_at` | timestamp | 市场参与者可知该记录的时间。 |
| `system_available_at` | timestamp | 本系统实际获取该记录的时间。 |
| `data_version` | string | 发布版本。 |

唯一约束：`(data_version, exchange, ticker, list_date)`。

## 5. `trading_calendar`

一行表示一个交易所的一个自然日。

| 字段 | 类型 | 约束/语义 |
|---|---|---|
| `exchange` | enum | `SSE`、`SZSE`或`BSE`。 |
| `calendar_date` | date | 自然日。 |
| `is_open` | bool | 是否交易日。 |
| `session_open` | time/null | 日频系统用于文档与运行时检查。 |
| `session_close` | time/null | 收盘时间。 |
| `market_available_at` | timestamp | 日历信息公开时间；历史静态日历可使用版本规则。 |
| `system_available_at` | timestamp | 本系统获取时间。 |
| `data_version` | string | 发布版本。 |

主键：`(data_version, exchange, calendar_date)`。

## 6. `bars_daily`

保存原始日线，不保存含糊的“默认复权价”。

| 字段 | 类型 | 约束/语义 |
|---|---|---|
| `listing_id` | string | 外键到 `instruments`。 |
| `trading_date` | date | 交易日。 |
| `open` | float64 | 原始开盘价，必须大于0。 |
| `high` | float64 | 原始最高价。 |
| `low` | float64 | 原始最低价。 |
| `close` | float64 | 原始收盘价，必须大于0。 |
| `prev_close` | float64/null | 来源提供的昨收价。 |
| `volume` | float64 | 成交股数，不得小于0。 |
| `amount` | float64/null | 人民币成交额，单位元，不得小于0。 |
| `limit_up` | float64/null | 当日涨停价。 |
| `limit_down` | float64/null | 当日跌停价。 |
| `market_available_at` | timestamp | 该日线完整公开的时间。 |
| `system_available_at` | timestamp | 本系统获取时间。 |
| `source` | string | 来源。 |
| `source_row_id` | string/null | 来源记录标识或请求批次。 |
| `data_version` | string | 发布版本。 |

主键：`(data_version, listing_id, trading_date)`。

OHLC约束：`high >= max(open, close)`、`low <= min(open, close)`、`high >= low`。

## 7. `daily_status`

保存独立于行情的证券状态。

| 字段 | 类型 | 约束/语义 |
|---|---|---|
| `listing_id` | string | 上市实体。 |
| `trading_date` | date | 交易日。 |
| `is_suspended` | bool | 当日是否停牌。 |
| `is_st` | bool | 当日是否ST或风险警示。 |
| `status_reason` | string/null | 来源提供的状态说明。 |
| `market_available_at` | timestamp | 状态公开时间。 |
| `system_available_at` | timestamp | 本系统获取时间。 |
| `source` | string | 来源。 |
| `data_version` | string | 发布版本。 |

主键：`(data_version, listing_id, trading_date)`。

不存储单一 `is_tradable` 字段，因为可以买、可以卖和可以估值是不同问题。执行模块将根据停牌、涨跌停、方向和价格分别判断。

## 8. `adjustment_factors`

保存复权因子，不覆盖原始价格。

| 字段 | 类型 | 约束/语义 |
|---|---|---|
| `listing_id` | string | 上市实体。 |
| `effective_date` | date | 因子生效日。 |
| `adj_factor` | float64 | 累计复权因子，必须大于0。 |
| `market_available_at` | timestamp | 因子可用于市场计算的时间。 |
| `system_available_at` | timestamp | 本系统获取时间。 |
| `source` | string | 来源。 |
| `data_version` | string | 发布版本。 |

主键：`(data_version, listing_id, effective_date)`。

查询层必须显式指定 `price_mode=raw|forward|backward`；研究默认值将在实现ADR中决定，不能隐藏在数据文件中。

## 9. `universes`

一行表示一个有界历史股票池定义。

| 字段 | 类型 | 约束/语义 |
|---|---|---|
| `universe_id` | string | 股票池稳定标识，例如`CSI300`。 |
| `name` | string | 展示名称。 |
| `universe_type` | enum | `INDEX_CONSTITUENTS`或`STATIC_RESEARCH`。 |
| `benchmark_symbol` | string/null | 对应基准指数代码。 |
| `expected_member_count` | int32 | 任一覆盖日期应有的成员数量，必须大于0。 |
| `coverage_start` | date | 本数据版本能够证明的最早成员日期。 |
| `coverage_end` | date | 本数据版本能够证明的最晚成员日期。 |
| `source` | string | 成分来源。 |
| `source_identifier` | string | 来源接口或外部股票池标识。 |
| `market_available_at` | timestamp | 股票池定义最早可用于市场判断的时间。 |
| `system_available_at` | timestamp | 本系统实际获取时间。 |
| `data_version` | string | 发布版本。 |

主键：`(data_version, universe_id)`。

`coverage_start`和`coverage_end`是硬边界。查询模块不得把最后一期成员名单向覆盖区间之外静默延伸。

## 10. `universe_memberships`

一行表示一次上市实体在一个股票池中的连续有效区间。

| 字段 | 类型 | 约束/语义 |
|---|---|---|
| `universe_id` | string | 外键到`universes`。 |
| `listing_id` | string | 外键到`instruments`，不直接使用可能复用的股票代码。 |
| `effective_from` | date | 在本发布覆盖范围内开始属于股票池的日期。 |
| `effective_to` | date | 在本发布覆盖范围内最后属于股票池的日期。 |
| `market_available_at` | timestamp | 该成员资格可用于历史决策的最早时间。 |
| `system_available_at` | timestamp | 本系统实际获取时间。 |
| `source` | string | 成分来源。 |
| `data_version` | string | 发布版本。 |

主键：`(data_version, universe_id, listing_id, effective_from)`。

批次必须保证：

- 成员引用已知股票池和上市实体。
- 成员区间位于股票池覆盖范围以及证券上市、退市范围内。
- 同一股票在同一股票池中的区间不得重叠。
- 覆盖范围内任一日期的有效成员数等于`expected_member_count`。
- 研究查询必须同时指定`universe_id`、`on_date`、`data_version`和`as_of`。

## 11. `data_versions`

一行表示一次可用于研究或模拟的数据发布。

| 字段 | 类型 | 约束/语义 |
|---|---|---|
| `data_version` | string | 主键。 |
| `created_at` | timestamp | 版本生成时间。 |
| `source` | string | 数据供应商。 |
| `datasets` | json | 包含的表和日期范围。 |
| `source_request_hash` | string | 请求参数和来源标识哈希。 |
| `source_evidence_manifest` | file manifest/null | 原始供应商证据Manifest的路径、大小和SHA-256。真实来源发布必须填写。 |
| `manifest_hash` | string | 文件清单及内容哈希。 |
| `row_counts` | json | 各表行数。 |
| `min_date` | date/null | 最早交易日。 |
| `max_date` | date/null | 最晚交易日。 |
| `code_commit` | string | 规范化代码版本。 |
| `validation_status` | enum | `PENDING`、`PASSED`或`FAILED`。 |
| `validation_report_path` | string | 结构化校验报告。 |

只有 `PASSED` 版本可以被Repository加载。

M1H开始，真实供应商发布使用Manifest schema v2，并将原始证据Manifest纳入最终内容哈希。

## 12. `ingestion_runs`

记录一次采集、规范化和发布过程。

| 字段 | 类型 | 语义 |
|---|---|---|
| `run_id` | string | 主键。 |
| `source` | string | 数据源。 |
| `dataset` | string | 数据集。 |
| `started_at` | timestamp | 开始时间。 |
| `finished_at` | timestamp/null | 结束时间。 |
| `status` | enum | `CREATED`、`FETCHED`、`NORMALIZED`、`VALIDATED`、`PUBLISHED`或`FAILED`。 |
| `raw_manifest_path` | string | 原始响应清单。 |
| `error_code` | string/null | 失败代码。 |
| `error_message` | string/null | 失败信息。 |

当前实现将状态进一步细分为`CREATED`、`FETCHING`、`FETCHED`、`VALIDATED`、
`PUBLISHING`、`PUBLISHED`和`FAILED`，并通过`state.json`保存当前状态、`history.jsonl`
追加保存历史。原始响应和规范检查点的具体契约见[采集与发布工作流V1](ingestion_workflow_v1.md)。

## 13. Repository查询契约

计划中的核心接口：

```python
load_bars(
    listing_ids,
    start_date,
    end_date,
    *,
    data_version,
    as_of,
    price_mode="raw",
)
```

返回按 `trading_date, listing_id` 排序的长表。以下情况必须失败：

- `data_version`不存在或未通过校验。
- 请求日期不在版本覆盖范围。
- 行情引用不存在的 `listing_id`。
- 记录的 `market_available_at > as_of`。
- 同一主键存在重复行。
- 指定交易日的数据覆盖低于配置阈值。

股票池查询接口：

```python
members(
    universe_id,
    on_date,
    *,
    data_version,
    as_of,
)
```

返回`on_date`当天属于股票池的上市实体。查询日期超出覆盖区间、成员尚未在`as_of`
可见、成员数量不符或引用缺失时必须失败，不能回退到当前成分名单。

## 14. 数据校验分级

### 核心市场批次校验

`instruments`、`trading_calendar`、`bars_daily`和`daily_status`必须作为同一批次通过以下关系检查：

- 行情和状态引用的`listing_id`必须存在于证券表。
- 行情和状态日期必须位于对应上市实体的上市、退市区间内。
- 行情和状态日期必须是该证券交易所的开市日。
- 每一条日线必须有相同`listing_id, trading_date`的状态记录。
- 四张表必须使用同一`data_version`；含`source`字段的表还必须与发布来源一致。

状态表可以包含没有日线的开市日，例如停牌日，因此不要求每条状态都有行情。是否允许停牌占位行情将在真实数据源字段语义确定后决定，当前不做未经证据支持的推断。

### 阻断发布

- Schema或类型错误。
- 主键重复。
- OHLC关系错误。
- 负成交量或成交额。
- 行情日期不是对应交易所交易日。
- 行情落在上市前或退市后。
- 缺少日历、证券或版本清单。
- 数据可见时间晚于调用 `as_of` 却被返回。

### 生成告警

- 零成交量但未标记停牌。
- 价格或成交量异常跳变。
- 个别证券缺少成交额或昨收价。
- 股票池覆盖率相较上一版本显著下降。

告警是否升级为阻断由配置决定，但报告必须结构化保存。

## 15. 延后定义

- 基本面事实表和公告修订表在加入价值/质量因子前定义。
- 行业分类历史在实现行业中性化前定义。
- 分红、拆股等公司行为的完整表在回测处理现金分红前定义。
- 实际供应商字段映射在选择数据源后单独记录。
