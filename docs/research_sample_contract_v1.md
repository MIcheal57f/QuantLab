# 研究开发样本契约 V1

## 1. 目的

研究开发样本不是正式策略股票池，而是一批规模可控、来源真实、能够重复构建的数据，
用于开发因子、标签、组合和回测模块。

它必须同时回答：

```text
从哪个历史股票池版本选？
在哪一天选？
用什么规则选？
选中了哪些上市实体？
行情来自哪个版本？
代码来自哪个提交？
数据是否足够计算目标因子和标签？
```

## 2. 当前真实样本

```text
sample_id: csi300-dev-20240520-m1j
universe: CSI300
selection_date: 2024-05-20
warmup_start: 2024-03-01
analysis_end: 2024-06-21
sample_size: 20
selection_seed: m1j-csi300-development-v1
selection_method: sha256_seeded_rank_v1
```

该样本有75个共同交易日，其中选样日及以前52日、选样日以后23日，
满足20日动量和未来5日收益标签的开发需要。

## 3. 选样规则

先使用`UniverseRepository.members`取得选样日当时有效的全部CSI300成员，
再为每个稳定`listing_id`计算：

```text
SHA256(
  selection_method
  + seed
  + universe_id
  + selection_date
  + listing_id
)
```

按哈希值和`listing_id`排序，选择前N只。

这样做的原因：

- 不手工挑选表现好、数据漂亮或自己熟悉的股票。
- 输入行顺序改变时，样本不会改变。
- 相同股票池版本、日期和种子必然得到相同名单。
- 改变种子可以明确创建另一批样本，而不是静默替换。

## 4. 产物

目录：

```text
research_samples/<sample_id>/
├── selected_instruments.parquet
├── validation_report.json
└── manifest.json
```

### `selected_instruments.parquet`

| 字段 | 含义 |
|---|---|
| `selection_rank` | 确定性哈希排名，从1开始 |
| `selection_hash` | 该上市实体的SHA-256选样身份 |
| `universe_id` | 历史股票池，如`CSI300` |
| `selection_date` | 从哪一天的历史成员中选择 |
| `universe_data_version` | Universe父版本 |
| `listing_id` | 稳定上市实体ID |
| `symbol` | 统一显示代码 |
| `source_symbol` | BaoStock查询代码 |
| `exchange` | 上交所或深交所 |
| `list_date` | 上市日期 |
| `delist_date` | 退市日期，可为空 |

### `validation_report.json`

记录验证状态、两个父版本身份和以下覆盖指标：

- 样本证券数量；
- 行情证券数量；
- 共同交易日数量；
- 选样日前交易日数量；
- 选样日后交易日数量；
- 单只证券最少历史行情条数；
- 单只证券最少未来行情条数；
- 完整状态记录数量。

### `manifest.json`

最终提交标记，包含：

- 完整选样请求及请求哈希；
- Universe Manifest文件哈希与内容哈希；
- 行情Manifest文件哈希与内容哈希；
- 两个父版本的来源、源请求哈希和代码提交；
- 选中证券文件的哈希；
- 验证报告文件的哈希；
- 已通过的覆盖指标。

## 5. 发布门禁

以下任一情况都会拒绝创建样本：

- 父Manifest不存在或未通过发布校验；
- 父Manifest中的任何Parquet或原始证据文件被修改；
- Universe或行情父版本表集合不正确；
- 选样数量超过历史成员数量；
- 行情证券与选中证券不完全一致；
- `listing_id`和供应商代码映射不一致；
- 共同交易日少于要求；
- 选样日不是共同交易日；
- 每日状态记录不完整；
- 任一股票历史行情或未来行情不足；
- 同一个`sample_id`已经绑定了其他请求或父版本。

## 6. 使用限制

这20只股票用于开发和回归验证，不代表完整CSI300横截面，也不能用于宣称因子有效。

选样日后如果股票被调出指数，行情仍会保留，但因子研究必须继续使用
`universe_memberships`按每个历史日期过滤。`selected_instruments.parquet`
只表示“我们采集了哪些开发数据”，不表示“每天允许交易哪些股票”。

## 7. 运行命令

```powershell
.\.venv\Scripts\python.exe scripts\build_research_sample.py `
  --sample-id csi300-dev-20240520-m1j `
  --universe CSI300 `
  --universe-data-version v20240621-csi300-m1i-final `
  --market-data-version v20240621-csi300-dev20-m1j `
  --market-run-id m1j-csi300-dev20-20240301-20240621 `
  --selection-date 2024-05-20 `
  --warmup-start 2024-03-01 `
  --analysis-end 2024-06-21 `
  --sample-size 20 `
  --universe-data-root runtime\m1i-final `
  --market-data-root runtime\m1j-final
```

相同命令再次执行时必须同时返回：

```text
market_ingestion_reuse=true
idempotent_reuse=true
```
