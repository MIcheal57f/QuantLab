# 可移交演示输入包契约 V1

## 目的

M5C把M5A依赖的真实BaoStock研究样本及其两个父数据版本导出为一个确定性ZIP，使另一台机器不需要原开发机的
`runtime/m1i-final`和`runtime/m1j-final`，也不需要在演示前重新联网采集。

该ZIP是数据交付物，不进入公开Git仓库。BaoStock客户端许可证不自动授予行情数据公开再分发权；项目作者只能在确认使用场景后
单独提供固定包。仓库保存打包、安装、验证和运行代码，以及正式包的公开哈希。

## 导出命令

导出端必须已经持有M1I Universe和M1J研究样本：

```powershell
.\.venv\Scripts\python.exe scripts/export_demo_input_bundle.py `
  --config configs/m5a_demo.json `
  --output runtime/m5c-final/ashare-e2e-m5a-input-v1.zip
```

导出器先调用正式`load_bound_research_sample`，验证研究样本、Universe版本、行情版本和全部规范Parquet。
随后额外验证并纳入两个数据版本的验证报告、原始请求证据Manifest及其`requests.jsonl`。

只导出Manifest可达的文件。源目录中的checkpoint、运行日志、临时文件和其他未引用文件不会进入包。

## 目标机一条命令

拿到ZIP后，目标机运行：

```powershell
.\.venv\Scripts\python.exe scripts/run_end_to_end_demo.py `
  --config configs/m5a_demo.json `
  --input-bundle ashare-e2e-m5a-input-v1.zip `
  --input-root runtime/portable-input `
  --output-root runtime/portable-output
```

`--input-bundle`与`--input-root`必须同时出现。使用包模式时，配置中的本机`sample_root`、`market_data_root`和
`universe_data_root`不会参与构建。没有`.git`目录的源码归档还需要显式传入`--code-commit`。

## 包结构

```text
bundle_manifest.json
sample/
  research_samples/{sample_id}/manifest.json
  research_samples/{sample_id}/selected_instruments.parquet
  research_samples/{sample_id}/validation_report.json
market/
  manifests/{market_data_version}.json
  normalized/...
  raw/.../manifest.json
  raw/.../requests.jsonl
  reports/...
universe/
  manifests/{universe_data_version}.json
  normalized/...
  raw/.../manifest.json
  raw/.../requests.jsonl
  reports/...
```

正式包包含19个payload文件。`bundle_manifest.json`记录：

- bundle ID、Schema版本和数据来源；
- sample ID与样本Manifest SHA-256；
- Market、Universe版本与各自Manifest SHA-256；
- 每个payload文件的相对路径、字节数和SHA-256。

## 确定性

- 文件集合来自已验证Manifest引用，不扫描整个源目录；
- 文件按POSIX相对路径排序；
- Manifest使用canonical JSON；
- ZIP成员时间固定为1980-01-01，权限固定为普通文件`0644`；
- ZIP使用`STORED`，避免压缩库版本改变交付字节；
- 相同输入、bundle ID和格式实现会生成完全相同的ZIP SHA-256；
- 同一路径已有相同ZIP时幂等复用，不同字节或身份时报冲突。

## 安装安全与失败规则

安装器在写入目标目录前验证：

- ZIP可读、Manifest是严格UTF-8 JSON且没有未知字段；
- 没有重复成员、额外成员、缺失成员、绝对路径、反斜杠或`..`；
- 没有目录成员、符号链接或加密成员；
- 最多256个payload文件，Manifest不超过1 MiB，总payload不超过64 MiB；
- 每个成员字节数和SHA-256与Manifest一致。

文件先写入同级`.staging`临时目录，全部文件和正式研究样本父链再次通过加载器验证后，才原子移动为`input_root`。
已有完整安装必须逐文件重新验证并幂等复用；已有残缺、额外或被篡改文件时拒绝覆盖。

## 正式包身份

```text
bundle_id: ashare-e2e-m5a-input-v1
source: baostock
sample_id: csi300-dev-20240520-m1j
payload files: 19
payload bytes: 1,128,799
ZIP bytes: 1,137,372

Bundle manifest content hash:
31a6858fd3a1ad83dec1f01d6a49549483f5b54b04cb8fbf755b55a6b8ec01e0

Bundle SHA-256:
f515472ceeea1e40e12295f3a227fe6d127649dfc94ec2fb3bbe522fcf355bec
```

## 当前边界

- 包含固定短样本，不是全市场数据分发；
- 包只用于可复现工程演示，不授予数据再分发权；
- 公开仓库不托管ZIP，也不伪造一个不存在的公开下载地址；
- 没有改变M5A的因子、组合、风控、成交或账户逻辑；
- 若无法获得私下提供的固定包，可按[采集工作流](ingestion_workflow_v1.md)重新构建自己的数据版本，但这不是同一份冻结输入。
