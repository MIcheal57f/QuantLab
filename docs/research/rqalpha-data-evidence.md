# RQAlpha 数据层源码证据

## 1. 研究基线

- 仓库：`ricequant/rqalpha`
- Commit：`c5882241780f245108b57fb6685f19435c11ef7f`
- 许可注意：源码声明非商业用途适用Apache 2.0，商业使用另有限制。本项目只研究思想和接口，不复制实现。
- 范围：DataSource、DataProxy、Bundle、日历、证券状态、复权、时间可见性和测试。

## 2. 公开入口与调用关系

策略通过API读取数据，API再通过当前环境中的 `DataProxy` 访问具体 `DataSource`。

证据：

- `rqalpha/interface.py::AbstractDataSource` 定义数据源抽象。
- `rqalpha/data/base_data_source/data_source.py::BaseDataSource` 实现Bundle数据源。
- `rqalpha/data/data_proxy.py::DataProxy` 组合交易日历和证券查询，并代理到DataSource。
- `rqalpha/apis/api_base.py::history_bars` 根据运行频率和执行阶段决定查询截止时间。
- `rqalpha/data/data_proxy.py::history_bars` 解析证券历史后调用DataSource。

主要调用链：

```text
策略 history_bars
→ ExecutionContext与Environment确定当前时间
→ DataProxy.history_bars
→ BaseDataSource.history_bars
→ DayBarStore.get_bars
→ 可选复权
→ numpy结构化数组
```

为什么这样设计：策略不应直接接触存储；回测、模拟和不同数据源可以共享策略API。

优点：执行阶段和数据访问绑定，能够表达“当前时点允许看到什么”。

缺点：依赖全局Environment与ExecutionContext，独立测试和脱离引擎复用的成本较高。

## 3. Bundle与存储

证据：

- `rqalpha/data/base_data_source/data_source.py::BaseDataSource.__init__` 从Bundle路径注册证券、行情、日历、停牌、ST、分红、拆股和复权因子Store。
- 日线行情分别保存在 `stocks.h5`、`indexes.h5`、`futures.h5` 和 `funds.h5`。
- `rqalpha/data/base_data_source/storages.py::DayBarStore` 从HDF5按 `order_book_id` 读取结构化数组。
- 股票行情字段包含OHLC、成交量、成交额、涨停价和跌停价。
- `DateSet` 从独立HDF5保存停牌或ST日期集合。
- `trading_dates.npy` 保存交易日历，`instruments.pk` 保存证券信息。

为什么这样设计：回测需要在本地快速按证券读取连续行情和市场状态，Bundle把运行所需文件集中发布。

优点：面向事件引擎查询直接，股票市场字段完整，停牌/ST/公司行为职责分离。

缺点：HDF5和pickle不方便人工检查或通用SQL分析；并发写入、Schema演进、数据版本和文件级追踪需要额外机制。

## 4. 交易日历与证券实体

证据：

- `rqalpha/data/trading_dates_mixin.py::TradingDatesMixin` 使用排序的 `pd.DatetimeIndex` 和 `searchsorted` 提供区间、前后交易日和日期计数。
- `tests/unittest/test_data/test_trading_dates_mixin.py` 验证交易日计数。
- `rqalpha/data/instruments_mixin.py::get_active_instrument` 按指定时间选择有效证券。
- `get_instrument_history` 返回包含已退市证券的历史记录。
- 文件注释明确说明仅用 `order_book_id` 不能总是唯一定位证券，代码复用时需要 `order_book_id + trading_date`。
- `tests/unittest/test_models/test_instruments.py` 验证上市、退市、交易单位、板块、行业和价格最小变动单位。

为什么这样设计：证券代码可能复用，且策略只能交易当时已上市、未退市的实体。

优点：证券实体具有时间版本，降低代码复用和退市数据错误。

缺点：对象模型字段很多；本项目只需要保留A股日频必需字段和内部上市实体ID。

## 5. 当前时点与历史数据访问

证据：

- `rqalpha/apis/api_base.py::history_bars` 文档明确区分 `before_trading`、日频 `handle_bar` 和分钟 `handle_bar` 可见数据。
- 同一函数在盘前阶段把日线查询截止时间改为上一交易日，并强制 `include_now=False`。
- 日频回测始终禁止 `include_now`。
- `BaseDataSource.history_bars` 使用 `searchsorted(..., side="right")` 截断到传入 `dt`。
- `history_bars` 支持 `skip_suspended`，股票可从过滤后的日线中读取。
- `rqalpha/apis/api_base.py::history_ticks` 文档声明只返回不晚于当前时间的Tick。

为什么这样设计：事件阶段决定当前Bar是否已经结束，不能让盘前逻辑读取当天收盘价。

优点：数据可见性与运行阶段绑定，比仅传开始/结束日期更接近真实交易。

缺点：该机制主要解决行情时间推进；对于财务公告修订、供应商数据修正和完整双时间版本，不等同于通用PIT数据库。

## 6. 复权、停牌与公司行为

证据：

- `rqalpha/data/base_data_source/adjust.py::adjust_bars` 使用除权累计因子对价格和成交量进行反向调整。
- `BaseDataSource.history_bars` 支持 `pre`、`post` 和 `none`，期货与指数不复权。
- `DataProxy.get_dividend` 返回公告日、除权日、派息日和分红金额等字段。
- `DataProxy.get_split` 返回除权日和拆股比例。
- `BaseDataSource.is_suspended`、`is_st_stock` 查询独立日期集合。

为什么这样设计：原始行情、复权因子、公司行为和交易状态具有不同语义，查询时再组合更灵活。

优点：不会把前复权价格误当原始成交价；交易状态可以独立用于撮合和股票池过滤。

缺点：调用者必须理解复权锚点和 `skip_suspended` 的含义；跳过停牌日会改变时间窗口的真实跨度。

## 7. 数据检查

证据：

- `rqalpha/data/bundle/daybar_checker.py::check_daybar` 检查Bundle基础文件和日线文件是否存在。
- 检查HDF5数据集非空、包含日期字段、证券存在、日期唯一，并覆盖上市至退市之间预期交易日。
- `tests/test_bundle/test_daybar_checker.py` 覆盖目录缺失、基础文件缺失、日线文件缺失、未知证券、缺失日期、空数据集和合法Bundle。

为什么这样设计：Bundle是回测运行依赖，缺少日历、证券或连续行情时应在运行前发现。

优点：完整性检查和上市区间结合，能发现静默缺行和未知代码。

缺点：当前检查未覆盖所有OHLC关系、负成交量、价格跳变和供应商来源一致性；异常主要输出文本，未形成统一结构化发布状态。

## 8. 扩展数据源

证据：

- `docs/source/development/data_source.rst` 给出策略直接读取、扩展API和替换基础数据源等方式。
- `BaseDataSourceProtocol` 提供注册日线、证券、分红、拆股、日历和复权Store的方法。

优点：可以替换数据源或注册新Store，而策略API保持稳定。

缺点：完整数据源接口较大；本项目第一版不需要插件发现和运行时动态注册。

## 9. 对本项目的结论

采用：

- API层与存储层分离。
- 交易日历使用排序日期和明确的前后交易日函数。
- 证券实体需要上市区间，不能只依赖显示代码。
- 原始价格、复权因子、停牌/ST和公司行为分离。
- 当前执行阶段必须限制数据截止时间。
- 数据完整性失败应在运行前阻断。

不采用：

- HDF5 Bundle、pickle证券文件和全局Environment。
- 多频率、多品种和动态Store注册体系。
- 直接复制受额外商业许可限制的实现。

## 10. 未找到的证据

- 未找到通用的财务数据修订PIT存储模型。
- 未找到把每次Bundle发布与源请求、文件哈希、代码提交统一绑定的数据版本清单。
- 未找到原始供应商响应的不可变保存契约。
