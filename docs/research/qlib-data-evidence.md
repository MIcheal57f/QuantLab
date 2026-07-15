# Qlib 数据层源码证据

## 1. 研究基线

- 仓库：`microsoft/qlib`
- Commit：`d5379c520f66a39953bad76234a7019a72796fd0`
- 许可证：MIT
- 范围：数据入口、存储、日历、标的集合、清洗检查、缓存和 Point-in-time。

## 2. 公开入口与调用关系

Qlib通过统一门面 `D` 暴露日历、标的和特征查询。

证据：

- `qlib/data/__init__.py` 导出 `D`、Provider和缓存类型。
- `qlib/data/data.py:1283-1289` 创建 `Cal`、`Inst`、`FeatureD`、`PITD`、`ExpressionD`、`DatasetD` 和 `D` 包装器。
- `qlib/data/data.py::register_all_wrappers` 根据配置注册具体Provider和缓存实现。
- `qlib/data/data.py::BaseProvider.features` 将查询交给 `DatasetD.dataset`。
- `qlib/data/data.py::DatasetProvider.dataset` 约定返回以 `(instrument, datetime)` 为索引的 `pandas.DataFrame`。

主要调用链：

```text
qlib.init
→ register_all_wrappers
→ D.features
→ DatasetD.dataset
→ ExpressionD.expression
→ FeatureD.feature / PITD.period_feature
→ 文件存储
→ MultiIndex DataFrame
```

为什么这样设计：研究代码只依赖统一查询接口，底层可以替换本地Provider、客户端Provider和缓存层。

优点：研究接口统一，表达式和数据集容易组合，调用方不需要理解文件布局。

缺点：包装器、Provider、表达式和缓存层较多，追踪一次查询需要跨越多层抽象。

## 3. 日历与标的集合

证据：

- `qlib/data/data.py::LocalCalendarProvider.load_calendar` 从后端读取日历并转换为 `pd.Timestamp`。
- `qlib/data/storage/file_storage.py::FileCalendarStorage` 使用 `calendars/<freq>.txt` 保存日历，并支持内存读取缓存。
- `qlib/data/data.py::LocalInstrumentProvider.list_instruments` 使用日历边界裁剪每个标的的有效时间段。
- `qlib/data/storage/file_storage.py::FileInstrumentStorage` 把标的保存为 `instrument/start_datetime/end_datetime` 三列文本。
- `tests/storage_tests/test_storage.py::test_instrument_storage` 验证同一标的可以存在多个有效时间段。

为什么这样设计：指数成分和股票池会随时间变化，不能只保存当前成分列表。

优点：天然支持历史股票池，能够降低幸存者偏差。

缺点：标的代码仍是主要键；对于代码复用、证券实体版本和不同供应商代码映射，没有在该接口中直接解决。

## 4. 特征存储与数据集表示

证据：

- `qlib/data/data.py::LocalFeatureProvider.feature` 按标的、字段和日历索引读取特征。
- `qlib/data/storage/file_storage.py::FileFeatureStorage` 使用 `features/<instrument>/<field>.<freq>.bin` 存储单列浮点数据。
- 文件首个浮点数保存起始日历索引，后续值按照全局日历顺序排列。
- `tests/storage_tests/test_storage.py::test_feature_storage` 验证切片、起始索引、缺失路径和越界行为。
- `scripts/dump_bin.py::DumpDataAll._data_to_bin` 把规范化数据对齐日历后写入二进制特征文件。

为什么这样设计：列式、连续浮点数组适合大量因子表达式计算，并能按字段快速读取。

优点：读取特定字段速度快，内存布局紧凑，适合Qlib的大规模特征研究。

缺点：每个标的和字段都会产生文件；人工检查、通用SQL查询、Schema演进和数据版本管理不直观。

## 5. 数据采集、规范化与健康检查

证据：

- `scripts/data_collector/base.py::BaseCollector`、`BaseNormalize` 和 `Normalize` 把采集与规范化分开。
- `scripts/data_collector/base.py::Run.normalize_data` 将原始目录转换到规范目录。
- `scripts/dump_bin.py` 再将规范数据写入Qlib二进制格式。
- `scripts/check_data_health.py::DataHealthChecker` 检查OHLCV字段存在、缺失数据、异常跳变、复权因子和目录大小写。
- `README.md:281-290` 给出数据健康检查命令。

为什么这样设计：不同数据源采集方式不同，但Qlib核心查询层需要稳定统一的二进制输入。

优点：采集、规范化、服务格式职责分离。

缺点：健康检查以独立脚本形式存在；在当前证据中，没有发现原始数据不可变清单、行级来源追踪或统一版本发布门禁。

## 6. Point-in-time

证据：

- `docs/advanced/PIT.rst` 说明修订后的财务数据若只保留最新版本，会造成历史回测泄漏。
- PIT记录包含 `date`、`period`、`value`、`_next`；其中 `date` 是公开日期，`period` 是财务期间。
- `qlib/data/data.py::LocalPITProvider.period_feature` 将 `cur_time` 转为整数日期，并通过 `searchsorted(..., side="right")` 只读取当时已公开记录。
- 同一函数断言 `end_index <= 0`，禁止直接查询未来PIT数据。
- `tests/test_pit.py::test_query` 验证2019年7月13日和18日发布/修订的数据，只在相应日期后出现。
- `tests/test_pit.py::test_no_exist_data` 验证没有PIT数据的标的返回 `NaN`。

为什么这样设计：财务期间与公开日期不是同一个时间，且同一期间可能发生修订。

优点：可以按历史时点恢复当时可见的财务数据版本。

缺点：官方文档说明当前PIT主要面向季度或年度财务因子，文件格式和表达式机制不适合直接作为本项目的通用数据版本系统。

## 7. 缓存

证据：

- `qlib/data/__init__.py` 导出内存日历缓存、表达式缓存和数据集缓存。
- `qlib/data/data.py::BaseProvider.features` 接受 `disk_cache` 参数。
- `qlib/data/data.py::register_all_wrappers` 可在Expression和Dataset Provider外包装缓存。

优点：重复因子和数据集查询可以复用结果。

缺点：缓存键、底层数据版本和代码版本如果没有共同约束，可能返回陈旧结果；本项目必须把数据版本纳入缓存或产物标识。

## 8. 相关测试

| 测试 | 覆盖内容 |
|---|---|
| `tests/test_get_data.py` | `D.features`字段和非空结果。 |
| `tests/storage_tests/test_storage.py` | 日历、标的、特征存储的读写、切片和异常。 |
| `tests/test_pit.py` | PIT公开日期、修订、缺失数据和表达式。 |
| `tests/data_mid_layer_tests/` | Loader、Dataset、Handler、Processor等中间层。 |

## 9. 对本项目的结论

采用：

- 统一研究查询接口。
- 股票池和标的有效区间具有时间范围。
- 采集、规范化和研究数据分层。
- PIT必须区分事件期间和公开时间。
- 数据版本必须参与实验与缓存标识。

不采用：

- 每标的、每字段二进制文件布局。
- 完整表达式系统和多层Provider包装器。
- 只面向季度/年度财务数据的PIT文件格式。

## 10. 未找到的证据

- 未找到统一的原始数据不可变manifest作为核心数据层契约。
- 未找到将供应商请求、响应哈希、代码版本和规范数据文件绑定为一个数据版本的核心实现。
- 未找到健康检查在所有数据发布前强制阻断的统一门禁。
