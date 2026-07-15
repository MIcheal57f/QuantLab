# 真实 A 股数据源官方证据

## 调研边界

- 调研日期：2026-07-15。
- 目标：为 V1 的沪深 A 股日频研究和每日模拟交易选择首个数据源。
- 只采用供应商官方文档、官方项目主页或官方发布页作为主要证据。
- 代码许可证与数据使用权是两件事，不能因为客户端代码开源就假定数据可以公开再分发。

## Tushare Pro

### 已确认能力

| V1数据 | 官方接口 | 已确认语义 |
|---|---|---|
| 证券主数据 | `stock_basic` | 股票代码、交易所、上市状态、上市日期和退市日期；全市场一次最多6000行 |
| 交易日历 | `trade_cal` | 日历日期、是否开市和上一交易日 |
| 未复权日线 | `daily` | OHLC、除权昨收、成交量和成交额；停牌期间不返回日线 |
| 复权因子 | `adj_factor` | 单股历史或单日全市场复权因子 |
| 涨跌停价格 | `stk_limit` | 单日全市场涨停价、跌停价和昨收价 |
| 停复牌 | `suspend_d` | 按日期返回停牌、复牌和日内停牌时段 |
| 历史名称/ST线索 | `namechange` | 名称有效起止日期、公告日期和变更原因 |
| 历史ST列表 | `stock_st` | 2016年以来按日ST列表，但要求更高积分 |

官方文档还给出了发布时间：日线通常在交易日15点到16点之间入库，复权因子在盘前9点15到20分完成，涨跌停价格约8点40更新，历史ST列表约9点20更新。`suspend_d`只标注“不定期”，因此不能为它虚构精确发布时间。

### 权限与使用限制

- `stock_basic`、`trade_cal`、`adj_factor`和`stk_limit`等核心接口目前通常要求2000积分。
- `stock_st`目前要求3000积分，且数据从2016年开始。
- Tushare官方数据服务协议说明服务需要账号和相应权限，也明确不保证数据始终完整、准确或不中断。
- 官方协议称高校师生可按流程获得免费积分，但具体资格和流程可能变化，运行前仍需以账号实际权限为准。

### 对本项目的意义

Tushare把未复权行情、复权因子、市场状态和涨跌停价格分开提供，能够直接映射到本项目的规范表。供应商原始字段不会直接进入研究和账户模块，而是先经过适配、Schema校验和不可变发布。

### 未解决问题

- `trade_cal`文档没有明确列出北交所，因此V1不能把上交所日历无证据地复制成北交所日历。
- `stock_st`权限高于多数基础接口。V1需要优先使用`namechange`构造历史名称区间，并把ST识别规则记录为派生逻辑。
- `suspend_d`发布时间不固定。无法证明市场发布时间时，`market_available_at`必须保守地使用本系统实际获取时间。
- 公开Git仓库不能提交Token、全量原始数据或供应商许可范围不明确的数据快照。

### 官方来源

- [股票列表](https://tushare.pro/document/2?doc_id=25)
- [交易日历](https://tushare.pro/document/2?doc_id=26)
- [A股日线行情](https://tushare.pro/document/2?doc_id=27)
- [复权因子](https://tushare.pro/document/2?doc_id=28)
- [每日涨跌停价格](https://tushare.pro/document/2?doc_id=183)
- [每日停复牌信息](https://tushare.pro/document/2?doc_id=214)
- [ST股票列表](https://tushare.pro/document/2?doc_id=397)
- [股票曾用名](https://tushare.pro/document/2?doc_id=100)
- [Tushare数据服务协议](https://tushare.pro/document/1?doc_id=405)

## BaoStock

### 已确认能力

BaoStock官方PyPI页面说明它使用自有数据服务器、无需付费账号，并返回适合Pandas处理的数据。`query_history_k_data_plus`可一次请求日线OHLC、昨收、成交量、成交额、复权标志、换手率、交易状态、估值和`isST`等字段。

本机在2026-07-15从PyPI安装并联网验证了`0.9.3`。BaoStock也公开了复权因子的算法说明，明确其采用涨跌幅复权法。

### 优点

- 无Token和积分门槛，适合开发者快速获得真实A股样本。
- 日线查询同时给出`tradestatus`和`isST`，历史状态使用简单。
- 自有数据服务器比直接抓取多个网页更集中。

### 局限

- 官方快速文档没有显示独立的每日涨跌停价格接口，无法完整满足模拟执行所需的显式限价字段。
- 返回值主要是字符串游标，需要适配器负责类型转换和错误码处理。
- 常见用法按证券代码查询历史区间，全市场回填的请求规划和速度需要实测。
- 客户端BSD许可证不等于可以在公开仓库再分发全量数据；网站免责声明也要求用户自行验证重要信息。

### 官方来源

- [BaoStock官方PyPI发布页](https://pypi.org/project/baostock/)
- [BaoStock官网](https://www.baostock.com/)
- [BaoStock复权因子简介](https://www.baostock.com/helpdocs/pdf/BaoStock%E5%A4%8D%E6%9D%83%E5%9B%A0%E5%AD%90%E7%AE%80%E4%BB%8B.pdf)
- [BaoStock免责声明](https://baostock.com/disclaimer)

## AKShare

### 已确认能力

AKShare是开源的Python财经数据接口集合。`stock_zh_a_hist`从东方财富获取指定A股和时间范围的日频数据，支持不复权、前复权和后复权；`tool_trade_date_hist_sina`从新浪财经获取交易日历。

### 优点

- 无统一Token门槛，接口覆盖面广，上手速度快。
- 项目文档和代码公开，便于检查字段映射和做小规模交叉核对。
- 对多个公开网站提供统一Python入口。

### 局限

- 官方说明明确指出接口依赖公开网站，目标网站变化会导致接口需要更新，部分接口可能被移除。
- 不同接口来自不同上游，代码、日期、单位和可用时间不天然一致。
- `stock_zh_a_hist`按单股查询，交易日历又来自另一上游；若直接拼成一个发布批次，必须额外证明一致性。
- 官方说明数据主要用于学术研究，并提示商业使用风险。

### 官方来源

- [AKShare项目概览](https://akshare.akfamily.xyz/introduction.html)
- [AKShare股票数据](https://akshare.akfamily.xyz/data/stock/stock.html)
- [AKShare交易日历工具](https://akshare.akfamily.xyz/data/tool/tool.html)
- [AKShare官方GitHub仓库](https://github.com/akfamily/akshare)

## Qlib与RQAlpha的角色

Qlib和RQAlpha继续作为架构参考，而不是本轮的原始数据供应商：

- Qlib值得借鉴研究查询、日历、股票池和特征存储的组织方式。
- RQAlpha值得借鉴A股数据关系、停牌/ST语义和回测所需的数据接口。
- 本项目需要自己保存来源、获取时间、内容哈希和发布Manifest，这部分不能由“用了Qlib或RQAlpha”代替。

## 证据结论

Tushare Pro的字段覆盖最完整，但账号、Token和积分不符合当前开发条件。V1可运行主路径改为BaoStock；它已经通过无账号真实联网验证，AKShare继续只做抽样交叉核对。BaoStock没有已验证的显式历史涨跌停价，因此后续执行模块必须先补市场规则模型，不能把缺失限价解释成“没有涨跌停”。任何来源都不能绕过本项目的规范化、跨表校验和不可变发布流程。
