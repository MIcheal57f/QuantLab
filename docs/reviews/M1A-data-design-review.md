# M1A：数据设计审核

状态：已于2026-07-15接受，M1B按本阶段ADR进入实现。

## 本阶段目标

通过固定版本的 Qlib 和 RQAlpha 源码证据，决定本项目的数据表示、存储、证券标识、交易日历、复权、状态、版本和 Point-in-time 规则。本阶段不编写业务代码。

## 完成内容

- 检索Qlib数据门面、Provider、文件存储、Collector、健康检查、PIT和测试。
- 检索RQAlpha DataSource、DataProxy、Bundle、日历、证券实体、复权、状态、执行阶段限制和测试。
- 比较二进制特征文件、HDF5 Bundle和Parquet长表。
- 定义六张核心表和Repository查询契约。
- 决定采用市场时钟与系统时钟分离的PIT规则。

## 新增文件及作用

| 文件 | 作用 |
|---|---|
| `docs/INDEX.md` | 全部文档的导航入口，指出当前应审核哪一份文档。 |
| `docs/reviews/M0-scope-review.md` | 补记M0范围阶段的完成内容、文件和结论。 |
| `docs/research/qlib-data-evidence.md` | 保存Qlib数据层的源码路径、符号、调用链、测试、优缺点和未找到证据。 |
| `docs/research/rqalpha-data-evidence.md` | 保存RQAlpha数据层的源码证据、设计原因、许可注意和适用性。 |
| `docs/comparisons/01-data-architecture.md` | 按相同维度比较Qlib、RQAlpha和本项目的选择。 |
| `docs/data_contracts.md` | 定义后续实现必须遵守的表、字段、主键、时间语义、查询和校验规则。 |
| `docs/adr/ADR-001-data-model.md` | 记录选择Parquet长表、DuckDB和不可变版本的原因及代价。 |
| `docs/adr/ADR-002-point-in-time.md` | 记录市场可见时间、系统获取时间和查询规则。 |
| `docs/reviews/M1A-data-design-review.md` | 当前阶段的统一审核入口。 |

## 修改文件及原因

| 文件 | 修改原因 |
|---|---|
| `README.md` | 将当前状态更新为M1A，并增加文档索引和审核入口。 |

## 开源项目对比摘要

### Qlib

设计重点是特征表达式和AI研究性能。每标的、每字段二进制存储读取快，PIT财务数据能处理修订，但文件布局和多层Provider对个人项目过重。

### RQAlpha

设计重点是事件驱动运行。HDF5 Bundle、交易日历、证券对象、停牌/ST和执行阶段限制适合国内回测，但Bundle、全局环境和多运行模式超出本项目范围。

### 本项目

采用不可变原始数据、Parquet长表、DuckDB查询、上市实体ID、独立状态和复权因子、结构化发布门禁以及双时钟PIT。

优点：透明、可SQL检查、容易版本化，适合单人日频项目。

缺点：需要自己实现Schema、Manifest和校验器；极窄单证券查询性能不如专用存储。

## 关键设计决策

1. 规范数据采用Parquet长表，日线按年份分区。
2. DuckDB用于查询、视图和目录，不作为唯一数据副本。
3. `symbol`不作为永久实体主键，使用 `listing_id`。
4. 保存原始OHLCV和独立复权因子，不覆盖原始价格。
5. 停牌/ST独立保存，不存含糊的 `is_tradable`。
6. 所有查询显式指定 `data_version` 和 `as_of`。
7. 历史回放检查市场可见时间；每日模拟还检查系统获取时间。
8. 校验失败的数据版本不能发布或查询。

## 建议审核顺序

1. 本文件的“关键设计决策”。
2. [数据架构比较](../comparisons/01-data-architecture.md)。
3. [数据契约](../data_contracts.md)。
4. [ADR-001](../adr/ADR-001-data-model.md)和[ADR-002](../adr/ADR-002-point-in-time.md)。
5. 对某项开源结论有疑问时，再查看Qlib/RQAlpha证据文档。

## 验证计划

本阶段没有Python业务代码。交付前执行：

- UTF-8文件检查。
- Markdown相对链接检查。
- 文档中引用的关键源码路径检查。
- Git状态和文件清单检查。

## 已知限制

- 尚未选择真实数据供应商，因此来源字段映射和日线具体发布时间未确定。
- 尚未实测Parquet分区大小和DuckDB查询性能。
- 基本面、行业历史和完整公司行为契约将在对应功能开始前补充。
- 当前ADR是实现基线；实测证据足以推翻时可以新增ADR替代，但不能静默修改。

## 下一步建议

审核通过后进入M1B，只实现最小数据模块：项目依赖、Pydantic/Pandera或等价Schema、Manifest、CSV/Parquet导入、日历查询、Validator、Publisher、Repository和数据测试。不会进入因子、回测或AI模块。
