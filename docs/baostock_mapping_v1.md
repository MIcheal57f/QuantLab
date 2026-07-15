# BaoStock字段映射V1

## 采集范围

V1只接受显式股票代码，例如`sh.600000`和`sz.000001`。这样既能控制匿名服务请求量，
也能避免把`query_all_stock`返回的指数、基金等对象误当普通股票。

## 证券

| BaoStock | 规范字段 | 转换 |
|---|---|---|
| `code` | `source_symbol` | 原样小写保存 |
| `code` | `symbol` | `sh.600000`转为`600000.SH` |
| `ipoDate` | `list_date` | ISO日期 |
| `outDate` | `delist_date` | 空字符串转`null` |
| `type` | `asset_type` | V1只接受`1`，规范值为`COMMON_STOCK` |
| `code_name` | `name` | 去除首尾空白 |

`listing_id`由交易所、六位代码和上市日期组成。板块字段暂时为`null`，避免根据代码规则猜板块历史。

## 交易日历

`query_trade_dates`返回`calendar_date`和`is_trading_day`。BaoStock没有在该接口区分交易所，
V1为当前股票池实际涉及的SSE和SZSE生成对应行，并记录这是供应商限制，不扩展到BSE。

## 日线与状态

请求固定为：

```text
frequency=d
adjustflag=3
fields=date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus,isST
```

| BaoStock | 规范字段 | 转换 |
|---|---|---|
| `date` | `trading_date` | ISO日期 |
| `open/high/low/close` | 同名 | 字符串转浮点，必须满足OHLC规则 |
| `preclose` | `prev_close` | 空字符串保留为`null` |
| `volume` | `volume` | 已是股，不缩放 |
| `amount` | `amount` | 已是人民币元，不缩放 |
| `tradestatus` | `is_suspended` | `0`表示停牌，`1`表示交易 |
| `isST` | `is_st` | 严格接受`0`或`1` |

停牌行只进入`daily_status`，不将空价格转成零，也不生成伪造日线。
BaoStock没有已验证的显式历史涨跌停价，`limit_up`和`limit_down`保持`null`。

## 复权因子

使用逐证券`query_adjust_factor`，从上市日查询到请求结束日。该接口返回上市日和除权除息事件日的稀疏记录。

| BaoStock | 规范字段 | 转换 |
|---|---|---|
| `dividOperateDate` | `effective_date` | 因子生效日 |
| `backAdjustFactor` | `adj_factor` | 累计后复权因子，必须大于0 |

不使用`query_daily_adjust_factor`，因为真实响应中的字段名出现`adjustFacto`截断，且本项目不需要每天重复保存相同累计因子。

## 时间规则

- 历史日线和状态的`market_available_at`固定为交易日16:00 Asia/Shanghai。
- 复权接口没有精确发布时间，V1同样保守到生效日16:00。
- 证券和历史日历使用本系统实际获取时间，避免假装知道其历史发布时刻。
- `system_available_at`统一保存UTC，且不得早于`market_available_at`。

## 失败规则

- 登录、查询、游标迭代或登出错误都有稳定错误码和接口名。
- 缺列、行宽不一致、重复键、非法日期/数字/布尔值都会阻止整个切片返回。
- 开市日缺少股票状态行不会被解释成停牌，而是`MISSING_DAILY_STATUS`。
- 供应商返回的代码、日期范围或复权模式与请求不一致时整批失败。
