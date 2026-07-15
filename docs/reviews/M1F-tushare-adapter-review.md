# M1F：Tushare适配器审核

## 一句话结果

项目已经有一个可测试的Tushare供应商隔离层，能够把证券、日历、日线、涨跌停、复权、停牌和ST响应转换成现有规范表；任何关键响应不完整时整批失败。

## 本步完成了什么

- 新增`TushareProClient`窄协议，真实客户端和假客户端使用同一边界。
- 新增`TushareDataSource`，提供证券主表、交易日历和单日市场批次三个入口。
- 新增稳定`listing_id`、板块映射、沪深市场过滤和有效上市区间筛选。
- 将Tushare成交量从手转为股，成交额从千元转为人民币元。
- 合并日线、涨跌停、复权因子、停牌和ST，同时保留原始未复权价格。
- 增加接口缺列、空响应、重复主键、截断上限、未知代码、漏日线、漏关联数据和时间错误保护。
- Token只从`TUSHARE_TOKEN`读取；测试没有真实凭证和网络依赖。
- 新增20个Tushare相关测试，完整测试共69个，总覆盖率97%。

## 现在怎样理解这一步

可以把适配器理解成“海关”：Tushare给出的字段、单位和错误形式都属于外部世界，只有完成身份映射、单位转换、时间标记和完整性检查后，数据才能进入项目内部。

这一步还没有下载真实数据。它先证明系统知道怎样接收数据，以及面对坏响应时怎样拒绝。真实联网是下一步的小范围验收，不会反过来改变核心契约。

## 与开源项目怎么比较

- Qlib：数据层更强，面向高性能因子查询；本项目当前更强调供应商到可信数据的可审计过程。
- RQAlpha：A股Bundle和数据源更成熟；本项目只实现日频所需的最小边界，便于学习和测试。
- vn.py：Gateway适合实时与实盘，本阶段没有引入，避免为日频批次增加长连接复杂度。
- 本项目：所有供应商响应先转成稳定表，再由同一套Schema和Publisher处理。

## 主要优点

- 下游完全不知道Tushare字段，未来可替换数据源。
- 正常、停牌和ST样本都能通过假客户端重复验证。
- 供应商失败有机器错误码和具体接口名，便于每日任务恢复与告警。
- 不完整批次不会伪装成正常交易日。
- 原有49个测试全部保留，新旧路径共同通过。

## 主要缺点

- 尚未用真实Token验证权限、实际字段类型和接口限流。
- `stock_st`使V1每日状态历史从2016年开始，并需要相应积分。
- 暂时没有重试、分页、原始响应存档和正式发布编排。
- 只支持上交所、深交所普通股票日频数据。

## 本步涉及的文件

| 文件 | 作用 |
|---|---|
| `src/ashare_quant/data/tushare_source.py` | 供应商协议、字段转换、完整性门禁和错误代码 |
| `src/ashare_quant/data/__init__.py` | 对项目其他模块公开适配器类型 |
| `tests/unit/data/test_tushare_source.py` | 假客户端的正常与失败场景测试 |
| `pyproject.toml` | 将Tushare声明为可选依赖，不强迫离线测试安装 |
| `docs/tushare_mapping_v1.md` | 逐接口字段、单位、时间和失败规则 |
| `docs/comparisons/06-tushare-adapter-boundary.md` | 与Qlib、RQAlpha和vn.py的设计比较 |
| `docs/adr/ADR-005-primary-data-source.md` | 更新ST历史和单位决策 |
| `docs/data_contracts.md` | 固定规范表的成交量和成交额单位 |

## 建议审核顺序

1. 先看[本审核文档](M1F-tushare-adapter-review.md)，确认结果和限制。
2. 再看[字段映射](../tushare_mapping_v1.md)，理解数据怎么转换。
3. 想了解为什么不照搬大框架时，看[适配器边界比较](../comparisons/06-tushare-adapter-boundary.md)。
4. 想确认正式决策时，看[ADR-005](../adr/ADR-005-primary-data-source.md)。

日常审核不需要逐行看Python文件。只有对某个转换或失败场景有疑问时，再打开对应代码和测试。

## 验证结果

```text
Ruff: passed
Tests: 69 passed
Coverage: 97%
Git diff whitespace check: passed
```

## 下一步

进入M1G真实联网冒烟测试：安装可选Tushare依赖，在本机环境变量中设置Token，只拉取极小日期范围，保存脱敏请求元数据，核对真实字段、单位、权限和行数。若账号权限不足，按ADR重新评估ST方案，而不是把Token或缺失字段写死到代码中。
