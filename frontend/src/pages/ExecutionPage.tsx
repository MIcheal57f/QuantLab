import { executionCompareOption } from "../charts";
import { Chart } from "../components/Chart";
import { DataTable, type TableColumn } from "../components/DataTable";
import { ExecutionTape, Metric, SectionHeading, StatusBadge } from "../components/Ui";
import { useDashboard } from "../dashboard-context";
import { formatMoney, formatNumber, formatPercent } from "../format";
import type { ExecutionOutcome, RiskDecision } from "../types";

export function ExecutionPage() {
  const { snapshot, track } = useDashboard();
  const active = snapshot.tracks[track];
  const approvalRate = active.summary.requestedQuantity
    ? active.summary.approvedQuantity / active.summary.requestedQuantity
    : 0;
  const decisionColumns: TableColumn<RiskDecision>[] = [
    { key: "sequence", label: "序号", align: "center", render: (row) => row.sequence },
    { key: "symbol", label: "证券", render: (row) => <strong className="mono">{row.symbol}</strong> },
    { key: "side", label: "方向", render: (row) => <StatusBadge value={row.side} /> },
    { key: "requested", label: "请求", align: "right", render: (row) => formatNumber(row.requested_quantity) },
    { key: "approved", label: "批准", align: "right", render: (row) => formatNumber(row.approved_quantity) },
    { key: "notional", label: "批准名义金额", align: "right", render: (row) => formatMoney(row.estimated_approved_notional_fen) },
    { key: "action", label: "动作", render: (row) => <StatusBadge value={row.action} /> },
    { key: "reason", label: "原因", render: (row) => <span className="mono small-mono">{row.reason ?? "POLICY_PASS"}</span> },
  ];
  const executionColumns: TableColumn<ExecutionOutcome>[] = [
    { key: "sequence", label: "序号", align: "center", render: (row) => row.sequence },
    { key: "symbol", label: "证券", render: (row) => <strong className="mono">{row.symbol}</strong> },
    { key: "qty", label: "订单数量", align: "right", render: (row) => formatNumber(row.order_quantity) },
    { key: "open", label: "开盘价", align: "right", render: (row) => row.market_open.toFixed(2) },
    { key: "fill", label: "成交价", align: "right", render: (row) => row.fill_price?.toFixed(2) ?? "-" },
    { key: "notional", label: "成交金额", align: "right", render: (row) => formatMoney(row.gross_notional_fen) },
    { key: "fees", label: "费用", align: "right", render: (row) => formatMoney(row.total_fees_fen) },
    { key: "status", label: "结果", render: (row) => <StatusBadge value={row.status} /> },
  ];

  return (
    <div className="page-stack page-enter">
      <section className="surface tape-surface">
        <SectionHeading
          eyebrow={`ORDER LIFECYCLE / ${track.toUpperCase()}`}
          title="请求、批准与成交"
          detail="Broker只消费盘前风险批准批次，原订单意图保持不变。"
        />
        <ExecutionTape summary={active.summary} />
      </section>

      <section className="metric-strip metric-strip-four">
        <Metric label="批准率" value={formatPercent(approvalRate)} tone={approvalRate < 1 ? "warning" : "positive"} />
        <Metric label="实际成交" value={formatNumber(active.summary.filledQuantity)} detail={`${active.executions.length}笔结果`} />
        <Metric label="缩量订单" value={active.summary.scaledOrders} tone={active.summary.scaledOrders ? "warning" : "positive"} />
        <Metric label="执行费用" value={formatMoney(active.summary.totalFeesFen)} />
      </section>

      <div className="content-grid equal-columns">
        <section className="surface">
          <SectionHeading
            eyebrow="ENFORCEMENT DELTA"
            title="正常链与严格链"
            detail="严格阈值只改变批准数量，不重写目标。"
          />
          <Chart
            option={executionCompareOption(snapshot.tracks.normal.summary, snapshot.tracks.strict.summary)}
            height={300}
            ariaLabel="正常链与严格链订单数量对比"
          />
        </section>
        <section className="surface execution-proof">
          <SectionHeading
            eyebrow="CONTROL EVIDENCE"
            title="约束证明"
            detail="当前所选链路的执行结果。"
          />
          <div className="proof-sequence">
            <div><span>01</span><strong>订单意图</strong><small>{formatNumber(active.summary.requestedQuantity)}股</small></div>
            <div><span>02</span><strong>风险批次</strong><small>{formatNumber(active.summary.approvedQuantity)}股</small></div>
            <div><span>03</span><strong>Broker结果</strong><small>{formatNumber(active.summary.filledQuantity)}股</small></div>
            <div><span>04</span><strong>目标偏差</strong><small>{active.summary.targetDeviations}条</small></div>
          </div>
        </section>
      </div>

      <section className="surface">
        <SectionHeading
          eyebrow="PRE-TRADE RISK"
          title="盘前风险决策"
          detail="每笔订单保留请求数量、批准数量、动作和结构化原因。"
        />
        <DataTable rows={active.riskDecisions} columns={decisionColumns} rowKey={(row) => `${row.sequence}-${row.symbol}`} />
      </section>

      <section className="surface">
        <SectionHeading
          eyebrow="BROKER OUTCOMES"
          title="模拟成交结果"
          detail="T+1开盘价、5bp不利滑点、佣金与印花税。"
        />
        <DataTable rows={active.executions} columns={executionColumns} rowKey={(row) => `${row.sequence}-${row.symbol}`} />
      </section>
    </div>
  );
}
