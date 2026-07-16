# 采集与发布工作流V1

## 目录结构

一次运行在数据根目录产生：

```text
raw/baostock/<run_id>/attempt=0001/
├── requests.jsonl
└── manifest.json

ingestion_runs/<run_id>/
├── request.json
├── state.json
├── history.jsonl
└── attempt=0001/checkpoint/
    ├── instruments.parquet
    ├── trading_calendar.parquet
    ├── bars_daily.parquet
    ├── daily_status.parquet
    ├── adjustment_factors.parquet
    └── manifest.json

normalized/<table>/version=<data_version>/...
reports/<data_version>.json
manifests/<data_version>.json
```

所有这些真实数据目录都在Git忽略列表中。

## 文件职责

### `request.json`

固定`run_id`的股票代码、日期范围、数据版本和代码提交。第二次使用同一`run_id`但参数不同会失败。

### `state.json`

只保存当前状态，使用临时文件替换，避免写到一半留下截断JSON。

### `history.jsonl`

追加保存每次状态变化。当前状态可以更新，但历史不覆盖。

### 原始`requests.jsonl`

每一行是一轮供应商接口调用。保留原始字符串的目的，是让字段转换和数据质量问题能够回到源头核查。

### 原始证据`manifest.json`

保存请求文件SHA-256、请求数、供应商行数、接口计数和attempt结果。

### 检查点`manifest.json`

保存五张检查点Parquet的SHA-256和原始证据Manifest身份。没有该文件的检查点不能恢复。

### 最终数据Manifest

它是唯一正式发布标记。除了五张规范表文件，还引用原始证据Manifest。没有最终Manifest的目录不能用于研究。

## 状态说明

| 状态 | 含义 | 失败后怎么办 |
|---|---|---|
| `CREATED` | 固定请求身份 | 可以开始attempt |
| `FETCHING` | 正在联网并持续写原始证据 | 新attempt重新获取 |
| `FETCHED` | 已有完整检查点 | 从检查点继续 |
| `VALIDATED` | 五表和跨表校验通过 | 从检查点继续 |
| `PUBLISHING` | 正在移动正式文件 | 用所有权日志恢复 |
| `PUBLISHED` | 最终Manifest存在 | 幂等返回，不联网 |
| `FAILED` | 当前尝试失败 | 根据检查点是否存在决定续跑方式 |

## 真实命令

```powershell
$env:PYTHONPATH='src'
.\.venv\Scripts\python.exe scripts\ingest_baostock.py `
  --run-id m1h-real-20260714 `
  --data-version v20260714-baostock-m1h `
  --start 2026-07-14 `
  --end 2026-07-14 `
  --code sh.600000 `
  --code sz.000001 `
  --data-root runtime\m1h-data
```

相同命令再次运行应返回`idempotent_reuse=true`，且不会重新登录BaoStock。

## 当前限制

- 没有并发锁，同一run不能由两个进程同时执行。
- 检查点按完整股票切片保存，供应商失败后不会复用部分股票响应。
- 原始证据可能很大，尚未压缩和设置保留策略。
- 暂无自动重试和退避；用户或后续调度器负责再次启动同一run。
