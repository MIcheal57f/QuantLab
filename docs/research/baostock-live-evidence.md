# BaoStock真实联网证据

## 验证环境

- 日期：2026-07-15。
- 客户端：BaoStock 0.9.3，安装自PyPI。
- 凭证：没有个人账号、Token或API Key；使用客户端匿名`login()`。
- 目标：验证真实接口形状和最小端到端数据切片，不评价行情数值是否适合投资。

## 接口实测

| 接口 | 结果 | 真实字段或行数 |
|---|---|---|
| `login` | 成功 | `0: success` |
| `query_all_stock(2026-07-14)` | 成功 | 7303行，字段`code,tradeStatus,code_name`；包含指数，不能直接当股票池 |
| `query_trade_dates` | 成功 | 字段`calendar_date,is_trading_day` |
| `query_stock_basic(sh.600000)` | 成功 | 字段`code,code_name,ipoDate,outDate,type,status` |
| `query_history_k_data_plus` | 成功 | 未复权OHLC、昨收、成交量、成交额、交易状态和ST字段 |
| `query_adjust_factor` | 成功 | 字段`code,dividOperateDate,foreAdjustFactor,backAdjustFactor,adjustFactor` |
| `query_daily_adjust_factor` | 成功但不用 | 实际字段出现`adjustFacto`截断 |
| `logout` | 成功 | `0: success` |

## 最小端到端验收

对`sh.600000`和`sz.000001`在2026-07-14运行项目适配器：

```text
instrument_rows=2
calendar_rows=2
bar_rows=2
status_rows=2
adjustment_factor_rows=67
validation=PASSED
```

67条复权记录是两只股票从上市以来的稀疏累计因子，不是单日重复数据。
真实价格值没有写入文档或Git仓库。

## 从实测得出的设计改变

1. 不使用`query_all_stock`自动定义股票池，因为它混合指数等资产。
2. 采用显式代码列表，证券类型仍由`query_stock_basic.type`再次校验。
3. 行情以股和人民币元进入规范表，不做Tushare的手/千元换算。
4. 停牌与ST从同一历史行生成状态，停牌空OHLC不转成零。
5. 复权使用逐证券稀疏接口，不采用字段存在截断的全市场日接口。
6. 未找到历史涨跌停价接口，规范字段保持缺失并把执行规则留到专门阶段。

## M1I历史指数成分补充

2026-07-16真实验证：

| 接口 | 历史日期 | 结果 |
|---|---|---|
| `query_hs300_stocks` | 2024-06-14 | 300行，字段`updateDate,code,code_name` |
| `query_hs300_stocks` | 2024-06-18 | 300行，识别2024-06-17的12进12出 |
| `query_zz500_stocks` | 2024-06-14 | 500只历史成分可查询 |
| `query_sz50_stocks` | 2024-06-14 | 50只历史成分可查询 |
| `query_stock_basic()` | 无代码参数 | 8845行证券主数据，可一次映射历史成分 |

正式M1I发布从2024-06-21向前追溯5个沪深300快照，共记录6次供应商请求和
10345行原始响应。5个周度快照合并为2套真正不同的成员组合。

## 官方与本地证据

- [BaoStock PyPI](https://pypi.org/project/baostock/)
- [BaoStock官网](https://www.baostock.com/)
- [BaoStock复权因子说明](https://www.baostock.com/helpdocs/pdf/BaoStock%E5%A4%8D%E6%9D%83%E5%9B%A0%E5%AD%90%E7%AE%80%E4%BB%8B.pdf)
- 本地安装包函数：`query_history_k_data_plus`、`query_stock_basic`、`query_trade_dates`、`query_adjust_factor`
- 可重跑脚本：`scripts/smoke_baostock.py`
