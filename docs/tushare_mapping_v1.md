# Tushare Pro字段映射V1

## 目的

本文说明Tushare原始响应如何转换为项目已经冻结的规范表。研究、回测、风控和模拟账户只能读取规范表，不能直接依赖`ts_code`、`vol`等供应商字段。

## 适配器入口

`TushareDataSource`提供三个公开操作：

| 操作 | 输入 | 输出 |
|---|---|---|
| `load_instruments` | 数据版本、实际获取时间 | `instruments` |
| `load_calendar` | 日期范围、数据版本、实际获取时间 | `trading_calendar` |
| `load_market_day` | 单个交易日、证券主表、数据版本、实际获取时间 | `bars_daily`、`daily_status`、`adjustment_factors` |

真实客户端只允许通过`TUSHARE_TOKEN`环境变量创建。单元测试注入假客户端，不依赖网络、账号或Token。

## 接口与表的对应关系

| Tushare接口 | 使用字段 | 项目输出 |
|---|---|---|
| `stock_basic` | `ts_code,symbol,name,market,exchange,list_date,delist_date` | `instruments` |
| `trade_cal` | `exchange,cal_date,is_open` | `trading_calendar` |
| `daily` | `open,high,low,close,pre_close,vol,amount` | `bars_daily`基础行情 |
| `stk_limit` | `up_limit,down_limit` | `bars_daily.limit_up/limit_down` |
| `adj_factor` | `adj_factor` | `adjustment_factors` |
| `suspend_d` | 停牌记录与时间段 | `daily_status.is_suspended`和原因 |
| `stock_st` | ST股票记录与类型 | `daily_status.is_st`和原因 |

## 证券标识

供应商代码仍保存为`source_symbol`，例如`600000.SH`。系统稳定标识按以下格式生成：

```text
SSE:600000:19991110
```

它由交易所、六位代码和上市日期组成。这样即使代码在很久以后被重新使用，也不会把两次上市混成同一资产。

当前只接受`SSE`和`SZSE`。Tushare返回的`.BJ`数据会被明确排除在V1范围之外；沪深代码若不在当天有效证券主表中则整批失败，不能静默丢弃。

## 单位统一

Tushare日线的`vol`单位是手，项目规范表的`volume`单位固定为股：

```text
volume = vol * 100
```

Tushare日线的`amount`单位是千元，项目规范表的`amount`单位固定为人民币元：

```text
amount = amount * 1000
```

价格保持供应商原始精度，规范日线保存未复权价格。复权因子单独进入`adjustment_factors`，避免模拟成交误用复权价格。

## 每日完整性规则

`load_market_day`只有在组成当天数据的接口全部成功后才返回结果：

1. 每条日线必须有涨跌停价格。
2. 每条日线必须有复权因子。
3. 每个有效证券必须有日线，或者有明确停牌记录。
4. 每个供应商代码必须能映射到唯一有效`listing_id`。
5. 每个接口的业务主键不能重复。
6. 返回行数达到已知接口上限时按“可能被截断”处理，整批失败。

适配器不发布Parquet。它只返回通过单表Schema校验的DataFrame，之后仍需通过`MarketDataBatchValidator`和现有Publisher发布，避免供应商适配器绕过项目门禁。

## 时间语义

| 数据 | `market_available_at`策略 |
|---|---|
| 证券主表 | 使用本系统实际成功获取时间，作为保守可见时间 |
| 交易日历 | 使用本系统实际成功获取时间 |
| 日线和涨跌停合并结果 | 当日16:00 Asia/Shanghai |
| 复权因子 | 当日09:20 Asia/Shanghai |
| 停牌与ST合并状态 | 使用本系统实际成功获取时间 |

`system_available_at`统一转换成UTC有时区时间。传入无时区时间、或在保守发布时间之前声称已获取当日日线，都会失败。

## ST历史边界

V1使用`stock_st`直接获得每天的ST状态。该接口的官方历史从2016年开始，并存在积分门槛，所以当前适配器拒绝2016年以前的每日批次。

这样做的优点是日常运行按一天拉取，语义直接，边界容易测试。缺点是账号权限要求高，历史起点受限。`namechange`保留为未来的历史回填候选，但在名称区间、公告可见时间和边界日没有完成独立验证前，不允许自动替代`stock_st`。

## 主要失败代码

| 错误代码 | 含义 |
|---|---|
| `MISSING_TUSHARE_TOKEN` | 未设置环境变量 |
| `PROVIDER_REQUEST_FAILED` | 网络、权限或供应商调用失败 |
| `MISSING_PROVIDER_COLUMNS` | 返回结构与已验证契约不一致 |
| `PROVIDER_RESPONSE_LIMIT_REACHED` | 返回行数可能达到截断上限 |
| `UNKNOWN_SOURCE_SYMBOL` | 供应商代码不在有效证券主表 |
| `UNEXPLAINED_MISSING_BAR` | 有效且未停牌证券缺少日线 |
| `MISSING_RELATED_PROVIDER_ROW` | 日线缺少限价或复权因子 |
| `SOURCE_NOT_YET_AVAILABLE` | 获取时间早于保守发布时间 |
| `UNSUPPORTED_ST_HISTORY` | 请求日期早于2016年 |

错误同时保存`endpoint`，以后日志可以直接指出失败来自`daily`、`stk_limit`还是其他接口。

## 当前没有做什么

- 没有真实联网拉取和原始响应落盘，等待账号Token进行小范围冒烟测试。
- 没有自动重试和限流器，避免在失败语义未验证前掩盖问题。
- 没有把Tushare直接接入Publisher，原始响应保存和批次发布将在真实冒烟后完成。
- 没有跨数据源自动补洞；BaoStock和AKShare只能用于独立核对报告。
