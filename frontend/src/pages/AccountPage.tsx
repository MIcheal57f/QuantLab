import { Clock3, LockKeyhole, WalletCards } from "lucide-react";
import { useState } from "react";
import { capitalOption } from "../charts";
import { Chart } from "../components/Chart";
import { DataTable, type TableColumn } from "../components/DataTable";
import { Metric, SectionHeading, StatusBadge } from "../components/Ui";
import { useDashboard } from "../dashboard-context";
import { formatDate, formatMoney, formatNumber, signedClass } from "../format";
import type { AccountPosition, CashLedgerRow, PositionLedgerRow, SettlementRow } from "../types";

type LedgerTab = "cash" | "position" | "settlement";

export function AccountPage() {
  const { snapshot, track } = useDashboard();
  const active = snapshot.tracks[track];
  const account = active.account;
  const [tab, setTab] = useState<LedgerTab>("cash");
  const latest = active.operations.at(-1)?.daily_report;

  if (!account || !latest) {
    return <div className="empty-state page-enter">当前链路没有已发布账户账本。</div>;
  }

  const positionColumns: TableColumn<AccountPosition>[] = [
    { key: "symbol", label: "证券", render: (row) => <strong className="mono">{row.symbol}</strong> },
    { key: "quantity", label: "总持仓", align: "right", render: (row) => formatNumber(row.quantity) },
    { key: "sellable", label: "可卖", align: "right", render: (row) => formatNumber(row.sellable_quantity) },
    { key: "locked", label: "锁定", align: "right", render: (row) => <span className={row.locked_quantity ? "is-warning" : ""}>{formatNumber(row.locked_quantity)}</span> },
    { key: "avg", label: "平均成本", align: "right", render: (row) => formatMoney(row.average_cost_fen) },
    { key: "basis", label: "成本基础", align: "right", render: (row) => formatMoney(row.cost_basis_fen) },
  ];
  const cashColumns: TableColumn<CashLedgerRow>[] = [
    { key: "seq", label: "序号", align: "center", render: (row) => row.entry_sequence },
    { key: "date", label: "执行日", render: (row) => formatDate(row.execution_date) },
    { key: "symbol", label: "证券", render: (row) => <span className="mono">{row.symbol}</span> },
    { key: "side", label: "方向", render: (row) => <StatusBadge value={row.side} /> },
    { key: "gross", label: "成交金额", align: "right", render: (row) => formatMoney(row.gross_notional_fen) },
    { key: "fees", label: "费用", align: "right", render: (row) => formatMoney(row.total_fees_fen) },
    { key: "delta", label: "现金变化", align: "right", render: (row) => <span className={signedClass(row.cash_delta_fen)}>{formatMoney(row.cash_delta_fen)}</span> },
    { key: "after", label: "余额", align: "right", render: (row) => formatMoney(row.cash_after_fen) },
  ];
  const positionLedgerColumns: TableColumn<PositionLedgerRow>[] = [
    { key: "seq", label: "序号", align: "center", render: (row) => row.entry_sequence },
    { key: "type", label: "类型", render: (row) => <StatusBadge value={row.entry_type} /> },
    { key: "symbol", label: "证券", render: (row) => <span className="mono">{row.symbol}</span> },
    { key: "delta", label: "数量变化", align: "right", render: (row) => formatNumber(row.quantity_delta) },
    { key: "after", label: "持仓后", align: "right", render: (row) => formatNumber(row.quantity_after) },
    { key: "locked", label: "锁定后", align: "right", render: (row) => formatNumber(row.locked_after) },
    { key: "basis", label: "成本变化", align: "right", render: (row) => formatMoney(row.cost_basis_delta_fen) },
    { key: "available", label: "可用日", render: (row) => row.available_on_date ? formatDate(row.available_on_date) : "-" },
  ];
  const settlementColumns: TableColumn<SettlementRow>[] = [
    { key: "symbol", label: "证券", render: (row) => <strong className="mono">{row.symbol}</strong> },
    { key: "quantity", label: "待解锁数量", align: "right", render: (row) => formatNumber(row.quantity) },
    { key: "date", label: "可用日期", render: (row) => formatDate(row.available_on_date) },
    { key: "source", label: "来源Broker", render: (row) => <span className="mono small-mono">{row.source_broker_run_id}</span> },
    { key: "status", label: "状态", render: () => <StatusBadge value="T+1 LOCKED" /> },
  ];

  return (
    <div className="page-stack page-enter">
      <section className="metric-strip metric-strip-four">
        <Metric label="总权益" value={formatMoney(latest.total_equity_fen)} tone="positive" />
        <Metric label="现金" value={formatMoney(latest.cash_fen)} detail={`${((latest.cash_fen / latest.total_equity_fen) * 100).toFixed(1)}%`} />
        <Metric label="持仓市值" value={formatMoney(latest.market_value_fen)} detail={`${account.positions.length}只证券`} />
        <Metric label="累计已实现盈亏" value={formatMoney(account.snapshot.cumulative_realized_pnl_fen)} tone={account.snapshot.cumulative_realized_pnl_fen >= 0 ? "positive" : "negative"} />
      </section>

      <div className="content-grid account-primary">
        <section className="surface">
          <SectionHeading eyebrow="CAPITAL STATE" title="资金结构" detail={`${formatDate(account.snapshot.as_of_date)}日终账本。`} />
          <Chart option={capitalOption(latest.cash_fen, latest.market_value_fen)} height={290} ariaLabel="现金与持仓市值结构图" />
        </section>
        <section className="surface settlement-panel">
          <SectionHeading eyebrow="A-SHARE SETTLEMENT" title="T+1状态" detail="买入当日锁定，下一共同交易日释放。" />
          <div className="settlement-hero">
            <LockKeyhole size={24} />
            <div><strong>{formatNumber(latest.locked_quantity)}</strong><span>当前锁定股数</span></div>
          </div>
          <div className="settlement-facts">
            <div><Clock3 size={16} /><span>待结算记录</span><strong>{account.pendingSettlements.length}</strong></div>
            <div><WalletCards size={16} /><span>可卖数量</span><strong>{formatNumber(latest.sellable_quantity)}</strong></div>
          </div>
          <p>锁定数量与`pending_settlements`逐证券对应，不从余额反推。</p>
        </section>
      </div>

      <section className="surface">
        <SectionHeading eyebrow="POSITIONS" title="当前持仓" detail="数量、可卖、锁定与移动平均总成本同时保存。" />
        <DataTable rows={account.positions} columns={positionColumns} rowKey={(row) => row.symbol} />
      </section>

      <section className="surface">
        <SectionHeading
          eyebrow="ACCOUNT LEDGER"
          title="账户流水"
          detail="余额、持仓和待结算是三个独立但守恒的账本视角。"
          action={
            <div className="tab-control" role="tablist" aria-label="账本类型">
              <button className={tab === "cash" ? "is-active" : ""} onClick={() => setTab("cash")} type="button">现金</button>
              <button className={tab === "position" ? "is-active" : ""} onClick={() => setTab("position")} type="button">持仓</button>
              <button className={tab === "settlement" ? "is-active" : ""} onClick={() => setTab("settlement")} type="button">待结算</button>
            </div>
          }
        />
        {tab === "cash" ? <DataTable rows={account.cashLedger} columns={cashColumns} rowKey={(row) => String(row.entry_sequence)} dense /> : null}
        {tab === "position" ? <DataTable rows={account.positionLedger} columns={positionLedgerColumns} rowKey={(row) => String(row.entry_sequence)} dense /> : null}
        {tab === "settlement" ? <DataTable rows={account.pendingSettlements} columns={settlementColumns} rowKey={(row) => row.symbol} dense /> : null}
      </section>
    </div>
  );
}
