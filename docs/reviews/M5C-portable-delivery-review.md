# M5C：可移交输入包与干净环境交付审核

## 一句话结果

项目现在可以把真实BaoStock固定研究样本导出为确定性、逐文件验Hash的最小ZIP。该包在不包含Git历史和既有`runtime/`的
源码归档中，通过独立Python 3.11虚拟环境安装并重建出16/16 PASS；第二次同命令运行时输入安装、全部子产物和Demo均幂等复用。

## 正式身份

```text
实现提交: 575890ef4d208f6e09ebbeb29db14bdf83cfa9af
正式根目录: runtime/m5c-final
bundle_id: ashare-e2e-m5a-input-v1
sample_id: csi300-dev-20240520-m1j
source: baostock
```

正式包：

```text
payload files: 19
payload bytes: 1,128,799
ZIP bytes: 1,137,372

Bundle manifest content hash:
31a6858fd3a1ad83dec1f01d6a49549483f5b54b04cb8fbf755b55a6b8ec01e0

Bundle SHA-256:
f515472ceeea1e40e12295f3a227fe6d127649dfc94ec2fb3bbe522fcf355bec
```

## 正式命令

导出：

```powershell
.\.venv\Scripts\python.exe scripts/export_demo_input_bundle.py `
  --config configs/m5a_demo.json `
  --output runtime/m5c-final/ashare-e2e-m5a-input-v1.zip
```

从空输入和输出目录运行：

```powershell
.\.venv\Scripts\python.exe scripts/run_end_to_end_demo.py `
  --config configs/m5a_demo.json `
  --input-bundle runtime/m5c-final/ashare-e2e-m5a-input-v1.zip `
  --input-root runtime/m5c-final/installed-input `
  --output-root runtime/m5c-final/demo-output `
  --code-commit 575890ef4d208f6e09ebbeb29db14bdf83cfa9af
```

首次运行前`installed-input`和`demo-output`均不存在。包模式没有读取配置中原开发机的M1I/M1J路径。

## 干净环境验收

使用`git archive`从实现提交创建无`.git`源码目录；该目录开始时没有`.venv`和`runtime/`。随后：

```text
Python: 3.11.9
pandas: 3.0.5
pyarrow: 23.0.1
pydantic: 2.13.4
install: python -m pip install -e .
input: separately copied formal ZIP
```

这次安装没有复用主项目虚拟环境。当前依赖范围解析到Pandas 3.0.5，仍能完成全链，说明交付没有隐式依赖开发环境中的旧版Pandas。

干净环境首次运行：

```text
input bundle reused: false
child artifacts reused: false
demo reused: false
status: PASS
passed / failed: 16 / 0
```

同命令第二次运行：

```text
input bundle reused: true
child artifacts reused: true
demo reused: true
status: PASS
```

## 业务结果

可移交运行与M5A基线一致：

```text
factor rows: 480 / 480 / 480
target positions: 25
price limits: 1,500
normal requested / approved / filled: 62,600 / 62,600 / 62,600
normal final equity: 1,002,084.96元
strict requested / approved / filled: 62,600 / 32,800 / 32,800
strict target deviations: 5
passed / failed checks: 16 / 0
```

可移交Demo产物身份：

```text
Demo content hash:
01c2ebb889376175207fd3fd2b7f931fcf9dff270aa2295c90fa8547201e1bdd

Demo Manifest SHA-256:
1c24aac1d886576679ce659db7cc6e30c043e480efbb312aa9b209ab04e708a9

Summary SHA-256:
6984d90e0cf0f3c21e90a09d3869f6a4f7d0f8aede20ea420f3515abe486f173

Acceptance checks SHA-256:
6a80dada546279f53833a4486ddc0813af18cf05baa1cf9150423c93083cf3e5
```

## 自动化验证

```text
Focused bundle tests: 4 passed
Acceptance regression tests after resource limits: 9 passed
All tests: 235 passed
Total coverage: 90%
demo_input_bundle.py coverage: 83%
Ruff: passed
Formatting: passed
Local Markdown links: 112 files passed
Mermaid render after M5C refresh: 2/2 HTTP 200
Legacy local M5A mode: PASS and idempotently reused
```

测试覆盖确定性ZIP、19个最小文件、未引用文件排除、重复导出、重复安装、ZIP成员篡改、已安装文件篡改和原始请求证据篡改。

## 当前边界

- 真实ZIP不进入Git，也没有公共下载地址；审核者必须从项目作者处单独取得并先核对SHA-256；
- 干净环境验收使用Windows、Python 3.11和当前公开PyPI依赖，不等于跨操作系统认证；
- 包安装解决输入可移交性，不改变策略、回测、模拟交易或账户计算；
- 固定短样本只证明工程可复现，不证明策略有效。

详细规则见[可移交演示输入包契约V1](../demo_input_bundle_contract_v1.md)，决策见[ADR-026](../adr/ADR-026-private-hash-verified-demo-input-bundle.md)。
