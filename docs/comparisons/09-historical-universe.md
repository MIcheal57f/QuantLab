# 历史股票池设计比较

## Qlib

Qlib把市场股票池解析成带开始、结束时间的历史Instrument集合，并允许按研究时间范围查询动态成员。
官方数据接口通过`D.instruments(market='csi300')`和`D.list_instruments(...)`
按区间加载股票池。

优点：天然适合历史因子研究，动态股票池和特征查询结合成熟。

缺点：内部Provider、缓存和专用存储层较多；数据供应商原始快照到成员区间的转换过程
不是本项目希望重点展示的部分。

参考：[Qlib Data Retrieval](https://qlib.readthedocs.io/en/latest/start/getdata.html)。

## RQAlpha

RQAlpha强调按当前交易时点取得已上市、未退市的有效证券，并保留证券历史记录，
解决代码复用和退市证券查询问题。

优点：证券实体时间语义清晰，适合事件驱动策略和交易校验。

缺点：活跃证券不等于指数成分；仍需要额外的指数成员历史数据。

参考：[RQAlpha基础API](https://rqalpha.readthedocs.io/zh-cn/latest/api/base_api.html)。

## BaoStock原始接口

BaoStock提供按日期查询沪深300、中证500和上证50成分的接口，并返回
`updateDate,code,code_name`。

优点：不需要账号；历史日期可查询；适合当前个人项目真实运行。

缺点：返回的是快照，不是直接可查询的成员区间；`updateDate`不代表公告时间；
每周快照可能与上一周成员完全相同。

## 本项目

```text
BaoStock历史快照
→ 向后追溯updateDate
→ 比较完整成员集合
→ 合并相同组合
→ 按listing_id生成连续有效区间
→ 三表批次校验
→ Parquet + Manifest
```

采用Qlib的历史有效区间思想，采用RQAlpha的上市实体和日期有效性思想，
同时保留BaoStock原始响应、显式覆盖边界和每日成员数量校验。

### 优点

- 能直接证明某天使用了哪300只股票。
- 被调出股票仍保留在过去区间，降低幸存者偏差。
- 有效区间比每日快照更紧凑。
- 查询范围外直接失败，不会用当前名单补历史或未来。
- 供应商快照和规范表通过Manifest关联。

### 缺点

- 只覆盖三个指数，尚无全A股历史可交易股票池。
- 不能证明指数调整的公告时刻。
- 需要维护Universe与行情两个独立数据版本。
- 当前Universe采集没有M1H同等级别的规范检查点恢复。

## 当前取舍

第一阶段用CSI300作为因子研究主股票池。它提供沪深两市横截面、成员数固定，
而300只股票仍适合单机Pandas和BaoStock日频采集。SSE50样本更小但只覆盖上交所；
CSI500请求和后续行情量更大，留到系统性能得到验证后再启用。
