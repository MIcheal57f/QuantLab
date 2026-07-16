# M1I：历史股票池与幸存者偏差防护审核

## 一句话结果

项目已经能够从BaoStock真实历史快照构建有界CSI300成员区间，
按指定日期返回当时的300只股票，而不是把今天的成分名单带回过去。

## 本步完成了什么

- 新增`universes`股票池定义表。
- 新增`universe_memberships`成员有效区间表。
- 支持`CSI300`、`CSI500`和`SSE50`三个BaoStock历史股票池。
- 从结束日期根据`updateDate`向过去追溯，不逐日暴力查询。
- 相同成员快照自动合并，只保留真正变化的组合。
- 保留成员、调入成员和调出成员分别生成正确连续区间。
- 无参数调用一次`query_stock_basic`解析所有涉及的上市实体。
- 新增股票池、证券引用、区间重叠和每日成员数量校验。
- 新增`UniverseRepository.members`历史日期查询。
- 将五表专用发布器小幅泛化，支持带独立校验器的三表Universe批次。
- 新增真实采集命令和发布成功后的幂等复用。

## 真实验收

范围：

```text
股票池：CSI300
覆盖日期：2024-05-20..2024-06-21
BaoStock快照请求：5
证券主数据请求：1
供应商原始行：10345
不同成分组合：2
涉及上市实体：312
成员区间：312
正式Parquet：3
```

2024-06-14与2024-06-18查询都严格返回300只股票。系统识别出2024-06-17调整：

```text
调出12只：
000069.SZ 000877.SZ 002202.SZ 300763.SZ
600606.SH 600754.SH 601155.SH 601615.SH
603290.SH 603486.SH 688065.SH 688561.SH

调入12只：
000807.SZ 001965.SZ 300418.SZ 300442.SZ 300832.SZ
600026.SH 600027.SH 600161.SH 600415.SH
603296.SH 688009.SH 688082.SH
```

相同命令第二次运行返回`idempotent_reuse=true`，没有BaoStock登录输出。

## 为什么这一步重要

如果直接拿今天的CSI300名单回测2024年，后来被调出的股票会从过去消失，
样本只剩更容易存活到今天的公司。M1I让股票池也成为有版本、有日期、有证据的数据，
因子研究才能明确回答“在当时，我实际可以从哪些股票中选择”。

## 与开源项目怎么比较

- Qlib直接支持动态Instrument股票池；本项目采用同样的有效区间思想，但公开展示从BaoStock快照到区间的转换和校验。
- RQAlpha擅长按交易日期解析有效上市实体；本项目把这套日期身份检查用于指数成分。
- BaoStock只返回历史快照；本项目增加向后追溯、集合去重、连续区间、覆盖边界和不可变发布。

## 本步新增或修改的文件

| 文件 | 作用 |
|---|---|
| `src/ashare_quant/data/universe.py` | 三表跨表校验和按日期查询Repository |
| `src/ashare_quant/data/baostock_universe.py` | BaoStock历史快照追溯、去重和成员区间转换 |
| `src/ashare_quant/data/schema.py` | 新增`universes`和`universe_memberships`Schema |
| `src/ashare_quant/data/publisher.py` | 允许发布配置好的精确表集合和批次校验器 |
| `src/ashare_quant/data/baostock_source.py` | BaoStock客户端协议补充三个指数成分接口 |
| `src/ashare_quant/data/__init__.py` | 对外公开Universe接口 |
| `scripts/ingest_baostock_universe.py` | 真实历史股票池采集和发布命令 |
| `tests/unit/data/test_universe.py` | 引用、区间、人数和历史查询测试 |
| `tests/unit/data/test_baostock_universe.py` | 快照追溯、集合变化、主数据缺失和异常测试 |
| `tests/integration/data/test_universe_publication.py` | 三表Parquet与Manifest发布测试 |
| `docs/baostock_universe_mapping_v1.md` | BaoStock字段和历史追溯规则 |
| `docs/adr/ADR-008-historical-universe.md` | 股票池区间设计决策 |
| `docs/comparisons/09-historical-universe.md` | 与Qlib、RQAlpha和原始BaoStock比较 |
| `docs/data_contracts.md` | 正式补充两张股票池表的字段、主键和查询契约 |
| `docs/research/baostock-live-evidence.md` | 记录三个指数接口和真实12进12出探测结果 |
| `docs/INDEX.md` | 将M1I设为当前审核入口并加入新文档链接 |
| `README.md` | 更新项目当前状态和已完成能力 |

## 主要优点

- 明确阻止当前成分名单回填历史。
- 查询任意覆盖日期都必须得到恰好300只成员。
- 成员区间引用稳定`listing_id`，能处理代码复用。
- 三表仍使用原始证据、Parquet哈希和最终Manifest。
- 真实跨调仓数据已经验证，而不只是人工测试样本。

## 主要缺点

- `updateDate`不是公告时间，不能提前预测指数调整。
- 当前只支持三个指数成分股票池。
- Universe和行情是两个独立数据版本，实验必须同时固定。
- Universe发布前没有规范检查点，发布失败后需重新获取快照。
- 当前尚未用这312只股票拉取多日日线，因子模块还没有开始。

## 验证结果

```text
Ruff: passed
Tests: 121 passed
Coverage: 94%
Real CSI300 history: passed
Historical member count: 300 before and after rebalance
Detected rebalance: 12 removed and 12 added
Raw evidence requests: 6
Raw evidence rows: 10345
Parquet hashes: passed
Manifest schema: v2
Second identical run: idempotent reuse passed
```

## 审核方式

日常只看本文。想看字段映射和追溯算法时读[映射文档](../baostock_universe_mapping_v1.md)；
想看为什么不用当前名单或每日快照时读[ADR-008](../adr/ADR-008-historical-universe.md)；
想看开源项目差异时读[比较文档](../comparisons/09-historical-universe.md)。

## 下一步

进入M1J：使用已发布的CSI300历史Universe选择一个确定性开发样本，
通过M1H采集器获取至少40个交易日的真实行情和状态，建立Universe版本与行情版本的绑定清单，
为第一个20日动量因子和未来5日收益标签准备数据。
