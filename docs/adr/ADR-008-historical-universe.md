# ADR-008：历史股票池使用有界成员区间

## 状态

已接受，2026-07-16。

## 背景

因子研究不能使用今天的沪深300名单回测过去。这样会删除后来退市或被调出的股票，
产生幸存者偏差。`instruments`只回答证券何时上市和退市，不能回答它何时属于某个研究股票池。

BaoStock提供沪深300、中证500和上证50历史日期快照，并返回快照`updateDate`。

## 候选方案

### 只保存当前成分列表

优点：实现最简单，下载一次即可。

缺点：历史回测会把未来名单带回过去，是不可接受的幸存者偏差。

### 每个日期保存完整成员快照

优点：按日期查询直观，容易与供应商响应对照。

缺点：300只股票连续保存会大量重复；区间边界和成员变化不够清晰。

### 保存股票池定义和成员有效区间

优点：紧凑表达历史变化；适合按日期查询；与Qlib的历史Instrument区间思想一致；
可以明确拒绝覆盖范围之外的查询。

缺点：需要验证区间重叠、成员数量和上市实体引用；从快照转换区间时必须保留原始证据。

## 决策

采用第三种方案，发布以下三表：

```text
instruments
universes
universe_memberships
```

Universe数据版本与行情数据版本独立。后续实验必须同时记录
`universe_data_version`和`market_data_version`，二者通过稳定`listing_id`连接。

## 获取算法

从结束日期反向查询BaoStock：

```text
end_date
→ 当前快照及updateDate
→ updateDate - 1日
→ 上一快照
→ 直到覆盖start_date
```

相邻快照成员集合完全相同时合并；集合变化后生成新的组合区间；最后再按股票合并连续成员资格。

## 查询规则

`UniverseRepository.members`必须接收：

```text
universe_id
on_date
data_version
as_of
```

查询超出覆盖区间、成员在`as_of`尚不可见、成员数与定义不一致或上市实体缺失时立即失败。
禁止使用最后一期名单填充未知未来日期。

## 后果

### 正面

- 回测能够使用每个历史日期真实有效的指数成员。
- 被调出股票不会从过去样本中消失。
- 300只成员跨一次12进12出只需要312条成员区间，而不是每日重复保存。
- 原始BaoStock快照、三张Parquet和最终Manifest可以互相追溯。
- 同一发布器继续提供不可变版本、哈希和中断所有权保护。

### 负面

- BaoStock的`updateDate`是快照生效日期，不是公告时间，不能用于提前预测指数调仓。
- 当前只支持BaoStock提供的三个指数股票池。
- Universe采集成功但发布失败时尚未建立独立检查点，重试需要重新获取快照。
- 行情和Universe使用独立版本，实验配置必须同时固定两者。

## 证据

- [BaoStock历史股票池映射V1](../baostock_universe_mapping_v1.md)
- [历史股票池开源设计比较](../comparisons/09-historical-universe.md)
- [M1I审核](../reviews/M1I-historical-universe-review.md)
