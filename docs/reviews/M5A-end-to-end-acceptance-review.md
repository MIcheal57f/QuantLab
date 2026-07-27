# M5A：一键端到端作品集验收审核

## 一句话结果

项目现在可以用一条命令，从真实BaoStock研究样本开始，在空输出目录重新生成三个因子、目标组合、执行限价、
正常与严格模拟交易链以及运营复盘包。正式运行16项检查全部通过，第二次运行所有子产物和Demo均幂等复用。

## 正式身份

```text
实现提交: 6528a205d70eaa4d84f6deb35435d3600c85f5b0
配置: configs/m5a_demo.json
正式根目录: runtime/m5a-final
Demo ID: ashare-e2e-m5a
输入样本: csi300-dev-20240520-m1j
```

正式命令：

```powershell
.\.venv\Scripts\python.exe scripts/run_end_to_end_demo.py `
  --config configs/m5a_demo.json `
  --output-root runtime/m5a-final `
  --code-commit 6528a205d70eaa4d84f6deb35435d3600c85f5b0
```

首次运行前`runtime/m5a-final`不存在。命令从空目录完成全部下游构建，没有复制M2-M4目标、订单、成交或账户文件。

## 数据与研究

```text
Universe source: baostock
Market source: baostock
固定样本: 20只
父样本内容哈希: e0b0de4b4361dffc28a8b42c039def80a1b45af54532cf6368b9bebb11510e1e
```

三个重建因子：

| 数据集 | 因子 | 方向 | 因子行数 |
|---|---|---|---:|
| m5a-momentum20 | momentum_20 | 高值优先 | 480 |
| m5a-reversal5 | reversal_5 | 高值优先 | 480 |
| m5a-volatility20 | volatility_20 | 低值优先 | 480 |

三者都绑定同一个真实样本内容哈希。目标组合重新生成475行综合评分、5个调仓日和25行Top 5目标持仓。
这证明已有研究接口可重建，不增加第四个因子，也不宣称策略有效。

## 执行与账户

重新生成的执行限价共1,500行，零不支持、零观察价格越界。

正常链：

```text
请求数量: 62,600
批准数量: 62,600
成交数量: 62,600
目标偏差: 0
账户错账: 0
5月22日可卖/锁定: 62,600 / 0
5月23日最终权益: 1,002,084.96元
运营WARNING: 0
```

严格链：

```text
请求数量: 62,600
批准数量: 32,800
缩量订单: 5
成交数量: 32,800
目标偏差: 5
信号日WARNING: 5
执行日WARNING: 5
CRITICAL: 0
```

严格链说明风险审批改变了Broker实际消费数量，同时账户仍与Broker一致，未达到的原目标继续出现在持仓偏差与告警中。

## 16项验收

```text
真实BaoStock父版本                  PASS
固定20只样本                         PASS
三个因子绑定同一样本                 PASS
只使用三个固定因子                   PASS
三个因子各480行                      PASS
目标持仓25行                         PASS
限价1,500行且零不支持                PASS
正常请求/批准/成交62,600股           PASS
正常持仓与账户对账                   PASS
正常运营零WARNING                    PASS
最终权益1,002,084.96元               PASS
T+1全部解锁                          PASS
严格批准并成交32,800股               PASS
严格5条目标偏差                      PASS
严格两日各5条WARNING                 PASS
全链零CRITICAL                       PASS
```

最终状态：`PASS`，`passed_checks=16`，`failed_checks=0`。

## 不可变身份

```text
Demo Manifest content hash:
a889d663ac99806fe7b6a29c208df71e2995a74bd7e4d4b61adf18dafe8c1421

Manifest file SHA-256:
6f80ac590abfe62614362f1c92b52a13419c62b5915a73d4e7c457905ae1ab7f

Summary SHA-256:
fef9073c9e2540c8f46dff81b8d71de03cc846afd97c27d1baef5356548fceea

Acceptance checks SHA-256:
6a80dada546279f53833a4486ddc0813af18cf05baa1cf9150423c93083cf3e5
```

## 幂等与失败行为

第二次执行同一正式命令：

```text
child_artifacts_reused: true
idempotent_reuse: true
status: PASS
```

测试另行证明检查表篡改会导致加载失败；配置中的重复因子、无序日期或不严格的“严格阈值”会在构建前失败；
基线观察值不符时会发布`FAIL`摘要，CLI返回非零状态。

## 验证

```text
Ruff: passed
Formatting: passed
All tests: 231 passed
Total coverage: 90%
end_to_end.py coverage: 92%
M5A focused tests: 5 passed
Fresh-output real demo: 16/16 checks passed
Second identical real demo: all children and demo reused
```

## 当前边界

- 从已验证研究样本开始，不在演示中重新联网；
- 真实短样本和固定指标只用于工程验收；
- 没有Web界面、调度、通知或真实券商连接；
- 没有把24日完整回放重复塞进演示，完整绩效证据仍由M3E负责。

## 下一步

进入M5B作品集表达层：补一张准确的架构与数据血缘图、关键产物导航和面试讲解稿。M5B只组织现有事实，
不新增因子、交易规则或运行框架。

详细契约见[端到端作品集验收演示契约V1](../end_to_end_demo_contract_v1.md)，决策见
[ADR-025](../adr/ADR-025-rebuild-demo-from-verified-sample.md)。
