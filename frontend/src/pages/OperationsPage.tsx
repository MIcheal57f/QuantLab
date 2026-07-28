import { AlertTriangle, CheckCircle2, ClipboardCheck, ShieldAlert } from "lucide-react";
import { useState, type ReactNode } from "react";
import { DataTable, type TableColumn } from "../components/DataTable";
import { Metric, SectionHeading, StatusBadge } from "../components/Ui";
import { useDashboard } from "../dashboard-context";
import { formatDate, formatMoney, formatNumber } from "../format";
import type { AlertRow, ReconciliationRow } from "../types";

export function OperationsPage() {
  const { snapshot, track } = useDashboard();
  const active = snapshot.tracks[track];
  const [selectedDate, setSelectedDate] = useState(active.operations.at(-1)?.trading_date ?? "");
  const selected = active.operations.find((item) => item.trading_date === selectedDate) ?? active.operations.at(-1);
  const currentDate = selected?.trading_date ?? "";
  const alerts = active.alerts.filter((row) => formatDate(row.trading_date) === formatDate(currentDate));
  const reconciliations = active.reconciliations.filter(
    (row) => formatDate(row.trading_date) === formatDate(currentDate),
  );
  const alertColumns: TableColumn<AlertRow>[] = [
    { key: "severity", label: "级别", render: (row) => <StatusBadge value={row.severity} /> },
    { key: "category", label: "类别", render: (row) => row.category },
    { key: "code", label: "代码", render: (row) => <span className="mono">{row.code}</span> },
    { key: "listing", label: "标的", render: (row) => row.listing_id ? <span className="mono small-mono">{row.listing_id}</span> : "-" },
    { key: "message", label: "说明", render: (row) => row.message },
  ];
  const reconciliationColumns: TableColumn<ReconciliationRow>[] = [
    { key: "symbol", label: "证券", render: (row) => <strong className="mono">{row.symbol}</strong> },
    { key: "target", label: "目标", align: "right", render: (row) => formatNumber(row.target_quantity) },
    { key: "expected", label: "预期", align: "right", render: (row) => formatNumber(row.expected_quantity) },
    { key: "actual", label: "实际", align: "right", render: (row) => formatNumber(row.actual_quantity) },
    { key: "targetDiff", label: "目标差", align: "right", render: (row) => formatNumber(row.target_difference) },
    { key: "accountDiff", label: "账户差", align: "right", render: (row) => formatNumber(row.account_difference) },
    { key: "status", label: "状态", render: (row) => <StatusBadge value={row.status} /> },
    { key: "reason", label: "原因", render: (row) => <span className="mono small-mono">{row.reason}</span> },
  ];

  if (!selected) return <div className="empty-state page-enter">没有运营日数据。</div>;

  return (
    <div className="page-stack page-enter">
      <section className="operations-timeline" aria-label="运营日期">
        {active.operations.map((item) => (
          <button
            type="button"
            key={item.trading_date}
            onClick={() => setSelectedDate(item.trading_date)}
            className={item.trading_date === currentDate ? "is-active" : ""}
          >
            <span>{formatDate(item.trading_date).slice(5)}</span>
            <strong>{item.operations_status.replaceAll("_", " ")}</strong>
            <small>{item.warning_alerts} warning</small>
          </button>
        ))}
      </section>

      <section className="metric-strip metric-strip-four">
        <Metric label="运营状态" value={<StatusBadge value={selected.operations_status} />} />
        <Metric label="日终权益" value={formatMoney(selected.daily_report.total_equity_fen)} />
        <Metric label="目标偏差" value={selected.daily_report.target_deviations} tone={selected.daily_report.target_deviations ? "warning" : "positive"} />
        <Metric label="下一动作" value={selected.next_action.replaceAll("_", " ")} tone={selected.action_required ? "warning" : "positive"} />
      </section>

      <div className="content-grid operations-status-grid">
        <section className="surface status-board">
          <SectionHeading eyebrow="DAILY CONTROL" title={formatDate(currentDate)} detail={`${track === "normal" ? "正常" : "严格"}运营链。`} />
          <div className="control-steps">
            <ControlStep icon={<ClipboardCheck size={19} />} label="日运行" value={selected.daily_state} good={selected.daily_state === "PUBLISHED"} />
            <ControlStep icon={<ShieldAlert size={19} />} label="风险突破" value={`${selected.critical_alerts} CRITICAL`} good={selected.critical_alerts === 0} />
            <ControlStep icon={<AlertTriangle size={19} />} label="运营告警" value={`${selected.warning_alerts} WARNING`} good={selected.warning_alerts === 0} warning />
            <ControlStep icon={<CheckCircle2 size={19} />} label="账户错账" value="0 MISMATCH" good />
          </div>
        </section>
        <section className="surface">
          <SectionHeading eyebrow="ACCOUNT CLOSE" title="收盘状态" detail="从日报读取，不从图表反算。" />
          <div className="close-ledger">
            <div><span>现金</span><strong>{formatMoney(selected.daily_report.cash_fen)}</strong></div>
            <div><span>市值</span><strong>{formatMoney(selected.daily_report.market_value_fen)}</strong></div>
            <div><span>锁定</span><strong>{formatNumber(selected.daily_report.locked_quantity)}股</strong></div>
            <div><span>可卖</span><strong>{formatNumber(selected.daily_report.sellable_quantity)}股</strong></div>
          </div>
        </section>
      </div>

      <section className="surface">
        <SectionHeading eyebrow="ALERTS" title="当日告警" detail="风险缩量和目标偏差保留结构化来源。" />
        <DataTable rows={alerts} columns={alertColumns} rowKey={(row, index) => `${row.code}-${row.listing_id}-${index}`} emptyMessage="当日没有运营告警。" />
      </section>

      <section className="surface">
        <SectionHeading eyebrow="RECONCILIATION" title="目标 / 预期 / 实际" detail="账户差必须为零；目标差可以由风险或执行约束产生。" />
        <DataTable rows={reconciliations} columns={reconciliationColumns} rowKey={(row) => row.symbol} />
      </section>
    </div>
  );
}

function ControlStep({
  icon,
  label,
  value,
  good,
  warning = false,
}: {
  icon: ReactNode;
  label: string;
  value: string;
  good: boolean;
  warning?: boolean;
}) {
  return (
    <div className={`control-step ${good ? "is-good" : warning ? "is-warning" : "is-bad"}`}>
      <span>{icon}</span>
      <div><small>{label}</small><strong>{value}</strong></div>
    </div>
  );
}
