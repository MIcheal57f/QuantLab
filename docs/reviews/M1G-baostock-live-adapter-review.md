# M1G：BaoStock真实数据适配器审核

## 一句话结果

项目已经在没有账号和Token的情况下完成两只真实A股的端到端采集与五表规范化，
并用87个自动化测试守住原有功能和新适配器边界。

## 本步完成了什么

- 根据开发者客观条件重新打开数据源决策，BaoStock成为V1可运行主路径。
- 实测匿名登录、证券、交易日历、未复权日线、停牌/ST和复权因子接口。
- 新增一次会话加载完整数据切片的`BaoStockDataSource`。
- 股票池改为显式代码列表，不误用混合多资产的全市场清单。
- 停牌日生成状态但不伪造价格；成交量和成交额保持股/人民币元。
- 保留稀疏后复权累计因子，日线始终保存未复权价格。
- 每个上市开市日必须有状态记录，缺失不能伪装成停牌。
- 新增18个专项测试，并运行全部87个测试。
- Tushare适配器仍保留，但变为未来增强和交叉验证来源。

## 现在怎样理解这一阶段

这一步不是“换了一个下载库”。真正的变化是：项目第一次让真实互联网数据通过与假数据完全相同的
Schema和跨表门禁。供应商可以换，但研究、回测和未来账户模块看到的契约不变。

## 与开源项目怎么比较

- Qlib从准备好的研究数据开始，擅长特征查询；本项目当前更强调外部数据进入系统前的证据和门禁。
- RQAlpha的A股Bundle更完整；本项目把数据关系缩小成可读的五张表，便于单人理解和测试。
- vn.py适合实时Gateway；BaoStock是日频请求服务，本阶段不引入事件线程。
- Tushare字段更完整，但当前开发条件无法真实验收；BaoStock可运行，代价是后续必须补涨跌停规则。

## 本步涉及的文件

| 文件 | 作用 |
|---|---|
| `src/ashare_quant/data/baostock_source.py` | 匿名会话、真实接口请求、字段转换、时间与完整性校验 |
| `tests/unit/data/test_baostock_source.py` | 18个正常和失败场景，全部使用可控假客户端 |
| `scripts/smoke_baostock.py` | 可重复运行极小真实数据验收，只输出脱敏行数 |
| `pyproject.toml` | 将BaoStock声明为可选依赖，离线核心测试不被网络绑定 |
| `docs/adr/ADR-006-account-free-primary-source.md` | 记录为什么替代初始Tushare主路径 |
| `docs/baostock_mapping_v1.md` | 逐字段、单位、时间和失败语义 |
| `docs/research/baostock-live-evidence.md` | 真实联网结果和从实测得到的结论 |
| `docs/comparisons/07-baostock-adapter-boundary.md` | 与Qlib、RQAlpha、vn.py和Tushare比较 |

## 主要优点

- 今天就能使用真实数据，不等待账号审批。
- 一个失败不会返回半套数据，供应商问题容易定位到具体接口。
- 真实源和假客户端共用窄协议，自动化测试稳定且不依赖网络。
- 供应商单位、空字符串和游标对象不会进入下游。
- Tushare工作没有被推翻，而是成为第二个适配器和设计对照。

## 主要缺点

- 当前限价字段为空，尚不能完成可信的涨跌停模拟成交。
- 逐证券查询不适合立刻回填全A股，需要批次、限速和恢复机制。
- 原始响应尚未落盘，当前真实冒烟只验证适配和契约。
- 还没有正式选择沪深300/中证500历史成分股。

## 验证结果

```text
BaoStock real smoke: PASSED
Real slice: 2 instruments, 2 bars, 2 status rows, 67 sparse factor rows
Ruff: passed
Tests: 87 passed
Coverage: 95% overall, 91% BaoStock adapter
```

## 审核顺序

日常只看本文即可。想核对决策时看[ADR-006](../adr/ADR-006-account-free-primary-source.md)；
想看真实证据时看[联网证据](../research/baostock-live-evidence.md)；
想理解字段时看[映射文档](../baostock_mapping_v1.md)。不需要逐行阅读Python代码。

## 下一步

进入M1H：把真实BaoStock切片接入现有不可变Parquet发布流程，保存请求参数和原始响应清单，
并为重复运行、网络中断和部分证券失败设计可恢复的采集批次。完成后，真实数据才不只是“能查询”，而是“能发布并复现”。
