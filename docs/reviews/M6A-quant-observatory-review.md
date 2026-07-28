# M6A：专业只读量化观察台审核

## 一句话结果

项目现在提供一个 React + TypeScript + ECharts 的专业量化观察台，由 FastAPI 从已验证的 M5C Demo 与 M3E 回测产物构建只读快照。界面不是新的金融计算层：它不增加因子、不重算回测、不生成订单，也不修改账户或风险状态。

## 运行入口

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,dashboard]"
npm --prefix frontend install
npm --prefix frontend run build
.\.venv\Scripts\python.exe scripts/run_dashboard.py --config configs/m6_dashboard.json
```

浏览器入口：`http://127.0.0.1:8765`

默认正式输入：

```text
M5C Demo root: runtime/m5c-final/demo-output
Demo ID: ashare-e2e-m5a
M3E backtest root: runtime/m3e-final
Backtest ID: three-factor-top5-replay-m3e
```

## 只读边界

- 服务只暴露 `GET /api/v1/health` 与 `GET /api/v1/snapshot`，没有写接口；FastAPI 文档端点关闭。
- 启动时复用正式绑定加载器检查 Manifest、文件 Hash 与父产物引用，失败时不提供半可信页面。
- 前端只做展示格式化、筛选、导航与正常链/严格链切换；金额、收益、回撤、成交和账户数字均来自快照。
- `runtime/`、真实 ZIP、`frontend/node_modules/` 与 `frontend/dist/` 均不进入 Git。

## 页面覆盖

| 页面 | 主要证据 |
|---|---|
| 系统总览 | 16 项验收、M3E 期末权益、回撤、严格链执行磁带、活动告警 |
| 回测表现 | 24 个交易日权益/回撤、换手、交易成本、调仓事件、期末持仓 |
| 目标组合 | 三因子综合评分、Top 5、目标权重、因子贡献、组合规则 |
| 订单与执行 | 请求/批准/成交、盘前风险决策、Broker 成交、费用与结构化原因 |
| 账户账本 | 现金与市值、持仓、现金流水、持仓流水、成本基础、T+1 待结算 |
| 运营与告警 | 每日状态、下一动作、告警、目标/预期/实际持仓对账 |
| 数据血缘 | PIT 样本到三因子、组合、规则、双执行链与端到端验收 |

## 正式快照身份

```text
Demo Manifest content hash:
01c2ebb889376175207fd3fd2b7f931fcf9dff270aa2295c90fa8547201e1bdd

Backtest Manifest content hash:
cc50986802e593a5953361b8ca7e09ef554afc869077531ea569bfcd9decde6f

Dashboard snapshot hash:
79bcc94b733818d1b62851f2310b355f77ce94b256a1c05cabd2bce2e4fe7333
```

快照内容哈希排除传输字段 `snapshotHash` 自身；相同正式产物会生成相同哈希。

## 业务基线

```text
acceptance: 16 / 16 PASS
backtest daily values: 24
target positions: 25

normal requested / approved / filled: 62,600 / 62,600 / 62,600
strict requested / approved / filled: 62,600 / 32,800 / 32,800
strict scaled orders: 5
strict target deviations: 5

M3E final equity: 960,837.46 元
M3E total return: -3.916254%
M3E max drawdown: 5.215145%
M3E Sharpe: -3.588091
```

负回测结果原样展示，不包装成策略有效性结论。正常链与严格链切换会同时改变执行、账户、运营和告警视图，而不改变原始订单请求。

## 浏览器验收

桌面视口 `1440 x 900`：

- 固定左侧导航与工作区边界对齐，无覆盖和横向溢出。
- 七个页面均可访问，所有 ECharts 画布非空且与宿主尺寸一致。
- 血缘图九个节点完整显示，首尾节点不被裁剪。
- 正常链显示 `62,600 / 62,600 / 62,600`；严格链显示 `62,600 / 32,800 / 32,800`。

移动视口 `390 x 844`：

- 左侧导航变为可打开、可关闭的抽屉。
- 顶部栏与执行链切换不重叠，页面无整体横向溢出。
- 普通图表通过 `ResizeObserver` 与约 322px 宿主宽度同步。
- 720px 宽执行表格与 900px 宽血缘图只在各自容器内横向滚动。
- 浏览器控制台没有 error 或 warning。

## 构建与性能

ECharts 使用 Core API，仅注册折线、柱、饼、关系图、坐标、图例、提示框和 Canvas 渲染器；七个业务页面按路由加载。

```text
initial JavaScript: 248.43 kB raw / 79.60 kB gzip
chart engine async chunk: 636.79 kB raw / 218.65 kB gzip
individual page chunks: 1.41-2.47 kB gzip
production build: passed without warnings
```

## 自动化验证

```text
Python full suite: 240 passed
Dashboard focused tests: 5 passed
Frontend Vitest: 5 passed
Frontend TypeScript: passed
Frontend production build: passed
Ruff: passed
Ruff format: 121 files passed
Local Markdown links: 113 files passed
```

## 审核入口

- 总架构、数据血缘与关键产物：[作品集导览](../portfolio_guide.md)
- 可移交真实输入：[M5C 审核](M5C-portable-delivery-review.md)
- 端到端结构化验收：[M5A 审核](M5A-end-to-end-acceptance-review.md)
- 回测指标与归因：[M3E 审核](M3E-daily-replay-review.md)
- 每日模拟与运营控制：[M4A 审核](M4A-daily-paper-run-review.md) / [M4C 审核](M4C-paper-operations-review.md)

## 当前边界

- 观察台服务的是作品集审阅与本地研究复盘，不是公网多用户交易系统。
- 当前没有认证、实时行情、在线参数编辑、真实下单或数据库写入。
- M2 因子阶段已经结束；观察台不会成为继续堆叠技术指标的入口。
