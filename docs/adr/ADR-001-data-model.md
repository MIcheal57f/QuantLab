# ADR-001：数据模型与存储

## 状态

已接受。起草日期：2026-07-14，接受日期：2026-07-15。

## 背景

项目需要保存A股日频行情、证券、交易日历、状态和复权因子，并支持Pandas研究、DuckDB检查、固定数据版本和每日模拟。数据规模适合单机，不需要独立数据库服务器。

## 候选方案

### 方案A：Qlib式按标的、字段保存二进制文件

优点：单列读取快，适合大量特征表达式。

缺点：文件数量多，Schema、SQL检查、来源追踪和版本管理不直观。

### 方案B：RQAlpha式HDF5 Bundle

优点：集中存储，按证券读取直接，适合事件引擎。

缺点：通用查询、并发更新和Schema演进较复杂；Bundle版本与原始来源还需额外设计。

### 方案C：不可变原始层 + Parquet长表 + DuckDB目录

优点：列式压缩、跨工具读取、SQL校验、内容哈希和不可变版本都比较直接。

缺点：单证券查询未必最优；需要控制分区和小文件数量；修订必须发布新版本。

## 决策

选择方案C。

## 目录模型

```text
data/
├── raw/<source>/<dataset>/<ingestion_run_id>/
├── normalized/<dataset>/version=<data_version>/year=<YYYY>/
├── manifests/<data_version>.json
└── catalog/
    └── data_catalog.duckdb
```

- 原始层保存供应商响应或原始文件，不修改。
- 规范层使用数据契约中的长表Schema。
- 日线只按年份分区，第一版不按证券分区，避免大量小文件。
- DuckDB保存目录、视图和检查查询，不作为唯一数据副本。
- Manifest记录每个文件的相对路径、大小、内容哈希、行数、日期范围和Schema版本。

## 关键模型决定

- 使用 `listing_id` 表示一次上市实体，`symbol`只用于显示和查找。
- 保存原始OHLCV和独立复权因子，不覆盖原始价格。
- 停牌/ST独立于行情保存。
- `can_buy`、`can_sell`由执行模块计算，不存储单一 `is_tradable`。
- 所有Repository查询必须指定 `data_version`。

## 后果

- M1B需要实现Manifest、Schema、Validator、Publisher和Repository。
- 任何数据修正都会生成新版本，占用额外空间，但旧实验可以复现。
- 数据源切换只影响采集和字段映射，规范表与研究接口保持稳定。
- 如果未来实测性能不足，先增加DuckDB索引视图或研究缓存，再评估专用存储；不预先复制Qlib二进制格式。
