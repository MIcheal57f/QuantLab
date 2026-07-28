import { AlertTriangle, ArrowUpRight, CircleDollarSign, ShieldCheck } from "lucide-react";
import { equityOption, executionCompareOption } from "../charts";
import { Chart } from "../components/Chart";
import { DataTable, type TableColumn } from "../components/DataTable";
import {
  EvidenceBand,
  ExecutionTape,
  Metric,
  SectionHeading,
  StatusBadge,
} from "../components/Ui";
import { useDashboard } from "../dashboard-context";
import { formatMoney, formatNumber, formatPercent, signedClass } from "../format";
import type { AcceptanceCheck, AlertRow } from "../types";

export function OverviewPage() {
  const { snapshot, track } = useDashboard();
  const summary = snapshot.acceptance.summary;
  const metrics = snapshot.backtest.metrics;
  const activeTrack = snapshot.tracks[track];
  const failedChecks = snapshot.acceptance.checks.filter((check) => check.status === "FAIL");
  const alertColumns: TableColumn<AlertRow>[] = [
    { key: "severity", label: "级别", render: (row) => <StatusBadge value={row.severity} /> },
    { key: "code", label: "代码", render: (row) => <span className="mono">{row.code}</span> },
    { key: "message", label: "说明", render: (row) => row.message },
  ];
  const checkColumns: TableColumn<AcceptanceCheck>[] = [
    { key: "status", label: "状态", render: (row) => <StatusBadge value={row.status} /> },
    { key: "category", label: "类别", render: (row) => <span className="mono">{row.category}</span> },
    { key: "name", label: "检查项", render: (row) => row.check_name },
    { key: "observed", label: "观察值", render: (row) => <span className="mono">{row.observed}</span> },
  ];

  return (
    <div className="page-stack page-enter">
      <EvidenceBand
        status={summary.status}
        passed={summary.passed_checks}
        failed={summary.failed_checks}
        sample={snapshot.meta.sampleId}
        snapshotHash={snapshot.meta.snapshotHash}
      />

      <section className="metric-strip metric-strip-four">
        <Metric
          label="历史回放期末权益"
          value={formatMoney(metrics.final_equity_fen)}
          detail={
            <span className={signedClass(metrics.total_return)}>
              {formatPercent(metrics.total_return)} 区间收益
            </span>
          }
          tone={metrics.total_return >= 0 ? "positive" : "negative"}
        />
        <Metric
          label="最大回撤"
          value={formatPercent(metrics.max_drawdown)}
          detail={`${metrics.trading_days}个交易日`}
          tone="negative"
        />
        <Metric
          label={`${track === "normal" ? "正常" : "严格"}链成交`}
          value={formatNumber(activeTrack.summary.filledQuantity)}
          detail={`${activeTrack.summary.scaledOrders}笔缩量`}
          tone={track === "strict" ? "warning" : "positive"}
        />
        <Metric
          label="运营告警"
          value={formatNumber(activeTrack.summary.warningAlerts)}
          detail={`${activeTrack.summary.criticalAlerts}条CRITICAL`}
          tone={activeTrack.summary.warningAlerts ? "warning" : "positive"}
        />
      </section>

      <div className="content-grid overview-primary">
        <section className="surface span-two">
          <SectionHeading
            eyebrow="BACKTEST / M3E"
            title="权益与回撤"
            detail="每日收盘权益，下面为同一高水位口径的回撤。"
          />
          <Chart
            option={equityOption(snapshot.backtest.dailyValues)}
            height={350}
            ariaLabel="历史回放权益和回撤图"
          />
        </section>

        <section className="surface execution-panel">
          <SectionHeading
            eyebrow={`EXECUTION / ${track.toUpperCase()}`}
            title="执行磁带"
            detail="订单意图经过盘前风险后才允许进入Broker。"
          />
          <ExecutionTape summary={activeTrack.summary} />
          <div className="execution-foot">
            <span><ShieldCheck size={15} /> 强制风险父链</span>
            <strong>{formatMoney(activeTrack.summary.totalFeesFen)}</strong>
            <small>本链交易费用</small>
          </div>
        </section>
      </div>

      <div className="content-grid overview-secondary">
        <section className="surface">
          <SectionHeading
            eyebrow="NORMAL VS STRICT"
            title="风险约束是否改变成交"
            detail="严格链保留原请求，只缩减Broker可消费的批准批次。"
          />
          <Chart
            option={executionCompareOption(snapshot.tracks.normal.summary, snapshot.tracks.strict.summary)}
            height={270}
            ariaLabel="正常链和严格链执行数量比较"
          />
        </section>

        <section className="surface">
          <SectionHeading
            eyebrow="ACCEPTANCE MATRIX"
            title="验收覆盖"
            detail="每一项都绑定具体证据产物，不依赖终端文本。"
          />
          <div className="category-list">
            {snapshot.acceptance.categories.map((category) => (
              <div className="category-row" key={category.category}>
                <span className="mono">{category.category}</span>
                <div className="category-track">
                  <span style={{ width: `${(category.passed / (category.passed + category.failed)) * 100}%` }} />
                </div>
                <strong>{category.passed}/{category.passed + category.failed}</strong>
              </div>
            ))}
          </div>
          <div className="plain-callout">
            <CircleDollarSign size={18} />
            <div>
              <strong>账户不是余额快照</strong>
              <span>现金流水、持仓流水、成本基础和T+1待结算均已入账。</span>
            </div>
            <ArrowUpRight size={17} />
          </div>
        </section>
      </div>

      <section className="surface">
        <SectionHeading
          eyebrow={activeTrack.alerts.length ? "ACTIVE EXCEPTIONS" : "ACCEPTANCE DETAIL"}
          title={activeTrack.alerts.length ? `${track === "strict" ? "严格链" : "正常链"}告警` : "验收检查"}
          detail={
            activeTrack.alerts.length
              ? "告警保留未达到的目标，不把风险缩量静默隐藏。"
              : "当前链路没有运营告警，展示验收矩阵。"
          }
          action={
            failedChecks.length ? (
              <span className="inline-risk"><AlertTriangle size={15} />{failedChecks.length} failed</span>
            ) : null
          }
        />
        {activeTrack.alerts.length ? (
          <DataTable
            rows={activeTrack.alerts.slice(0, 8)}
            columns={alertColumns}
            rowKey={(row, index) => `${row.code}-${row.listing_id}-${index}`}
            dense
          />
        ) : (
          <DataTable
            rows={snapshot.acceptance.checks}
            columns={checkColumns}
            rowKey={(row) => row.check_name}
            dense
          />
        )}
      </section>
    </div>
  );
}
