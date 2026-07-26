# 执行限价覆盖表契约 V1

## 目的

BaoStock没有经过验证的显式历史涨跌停价格，因此规范行情中的`limit_up`和`limit_down`
继续保持`null`。M3C新增独立执行限价覆盖表，根据有界规则推导价格并记录规则版本、板块来源、
适用状态和失败原因。它是Broker的执行输入，不是对供应商原始字段的回填。

## 输入与绑定

请求包含：

```text
price_limit_id
parent_sample_id
start_date
end_date
rule_version = CN_A_SHARE_2024_V1
code_commit
```

产物绑定研究样本Manifest、市场数据父版本和代码提交。相同ID只能对应完全相同的请求与父产物，
已发布Parquet发生变化时必须失败。

## V1适用范围

规则故意保持有界：

| 条件 | 处理 |
|---|---|
| 日期 | 只支持2024-01-01至2024-12-31 |
| 资产 | 只支持`COMMON_STOCK` |
| 上市时间 | 只支持2023-01-01以前上市的长期交易证券 |
| 沪市主板 | `600/601/603/605`，普通股10%，风险警示股5% |
| 深市主板及原中小板 | `000/001/002/003`，普通股10%，风险警示股5% |
| 创业板 | `300/301`，20%；风险警示状态不降为5% |

科创板、北交所、B股、新股无涨跌停阶段、2024年以外日期和无法验证的代码前缀不在V1范围。
这些组合必须标记`UNSUPPORTED`，Broker不得回退为自由成交。

板块来源记为`VALIDATED_EXCHANGE_TICKER_PREFIX`。这是当前样本缺少历史`board`字段时的有界
替代方案，不能泛化为完整历史板块主数据。

## 推导公式

所有中间计算使用十进制数：

```text
raw_limit_up = prev_close * (1 + limit_rate)
raw_limit_down = prev_close * (1 - limit_rate)
limit = ROUND_HALF_UP(raw_limit / price_tick) * price_tick
```

`prev_close`使用BaoStock日线返回的前收盘/除权参考值。当前样本有10行该值与上一观察日实际
收盘不同，覆盖公司行动后的参考价变化；不能用上一行`close`自行替代。

## 状态与交叉检查

每个股票交易日只能有一行：

- `SUPPORTED`：所有规则和字段完整，且观察日最高价不高于推导涨停价、最低价不低于推导跌停价；
- `NOT_APPLICABLE`：当日停牌，不生成可成交限价；
- `UNSUPPORTED`：资产、日期、板块、新股规则、字段或观察价格检查不能证明安全。

任何`SUPPORTED`行必须有完整上下限且没有原因。其余行必须有结构化原因。交叉检查只能证明
推导区间没有与日线事实冲突，不能把推导值宣称为供应商提供的显式交易所限价。

## 时间语义

限价覆盖表在执行日行情与状态到达后生成，供历史Broker判定实际结果。它不能回流到T日因子、
目标组合或订单计划，也不能在每日模拟中提前读取尚未发生的T+1结果。

## 不可变产物

```text
execution_price_limits/{price_limit_id}/
  price_limits.parquet
  manifest.json
```

Manifest保存规则版本、父样本身份、行数、适用范围、板块计数、停牌/不支持计数、观察区间
冲突数和文件哈希。
