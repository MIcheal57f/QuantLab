import { useMemo, useState } from "react";
import { equityOption, turnoverOption } from "../charts";
import { Chart } from "../components/Chart";
import { DataTable, type TableColumn } from "../components/DataTable";
import { Metric, SectionHeading, StatusBadge } from "../components/Ui";
import { useDashboard } from "../dashboard-context";
import { formatDate, formatMoney, formatNumber, formatPercent, signedClass } from "../format";
import type { BacktestPosition, RebalanceEvent } from "../types";

export function BacktestPage() {
  const { snapshot } = useDashboard();
  const { metrics, dailyValues, dailyPositions, rebalanceEvents } = snapshot.backtest;
  const positionDates = useMemo(
    () => Array.from(new Set(dailyPositions.map((row) => formatDate(row.trading_date)))),
    [dailyPositions],
  );
  const [positionDate, setPositionDate] = useState(positionDates.at(-1) ?? "");
  const positions = dailyPositions.filter((row) => formatDate(row.trading_date) === positionDate);
  const eventColumns: TableColumn<RebalanceEvent>[] = [
    { key: "signal", label: "信号日", render: (row) => formatDate(row.signal_date) },
    { key: "execution", label: "执行日", render: (row) => formatDate(row.execution_date) },
    { key: "orders", label: "订单", align: "right", render: (row) => row.order_count },
    { key: "filled", label: "成交", align: "right", render: (row) => row.filled_orders },
    { key: "turnover", label: "换手", align: "right", render: (row) => formatPercent(row.turnover) },
    { key: "cost", label: "费用", align: "right", render: (row) => formatMoney(row.trading_cost_fen) },
    { key: "status", label: "状态", render: () => <StatusBadge value="FILLED" /> },
  ];
  const positionColumns: TableColumn<BacktestPosition>[] = [
    { key: "symbol", label: "证券", render: (row) => <strong className="mono">{row.symbol}</strong> },
    { key: "qty", label: "持仓", align: "right", render: (row) => formatNumber(row.quantity) },
    { key: "sellable", label: "可卖", align: "right", render: (row) => formatNumber(row.sellable_quantity) },
    { key: "mark", label: "收盘价", align: "right", render: (row) => row.mark_price.toFixed(2) },
    { key: "value", label: "市值", align: "right", render: (row) => formatMoney(row.market_value_fen) },
    {
      key: "pnl",
      label: "未实现盈亏",
      align: "right",
      render: (row) => <span className={signedClass(row.unrealized_pnl_fen)}>{formatMoney(row.unrealized_pnl_fen)}</span>,
    },
  ];

  return (
    <div className="page-stack page-enter">
      <section className="metric-strip metric-strip-five">
        <Metric label="区间收益" value={formatPercent(metrics.total_return)} tone="negative" />
        <Metric label="最大回撤" value={formatPercent(metrics.max_drawdown)} tone="negative" />
        <Metric label="Sharpe" value={metrics.sharpe_ratio?.toFixed(3) ?? "N/A"} tone="negative" />
        <Metric label="累计换手" value={formatPercent(metrics.total_turnover)} detail={`${metrics.rebalance_cycles}次调仓`} />
        <Metric label="交易成本" value={formatMoney(metrics.total_trading_cost_fen)} detail={`${metrics.filled_orders}笔成交`} />
      </section>

      <section className="surface">
        <SectionHeading
          eyebrow="EQUITY LEDGER"
          title="每日权益与回撤"
          detail={`${metrics.analysis_start}至${metrics.analysis_end}，现金加收盘持仓市值。`}
        />
        <Chart option={equityOption(dailyValues)} height={430} ariaLabel="每日权益、现金和回撤图" />
      </section>

      <div className="content-grid equal-columns">
        <section className="surface">
          <SectionHeading
            eyebrow="REBALANCE COST"
            title="调仓换手与费用"
            detail="换手分母使用调仓前收盘权益。"
          />
          <Chart option={turnoverOption(rebalanceEvents)} height={300} ariaLabel="调仓换手率和交易成本图" />
        </section>
        <section className="surface audit-note">
          <SectionHeading
            eyebrow="RESULT DISCIPLINE"
            title="保留负结果"
            detail="这段短样本验证回放与归因，不证明策略有效。"
          />
          <div className="loss-ledger">
            <div><span>期初权益</span><strong>{formatMoney(metrics.initial_cash_fen)}</strong></div>
            <div><span>期末权益</span><strong>{formatMoney(metrics.final_equity_fen)}</strong></div>
            <div className="loss-line"><span>区间损益</span><strong>{formatMoney(metrics.final_equity_fen - metrics.initial_cash_fen)}</strong></div>
          </div>
          <p>收益、回撤、费用和持仓都来自同一账户父链，没有用成本基础冒充净值。</p>
        </section>
      </div>

      <section className="surface">
        <SectionHeading eyebrow="REBALANCE EVENTS" title="调仓事件" detail="订单、Broker和账户三段父链。" />
        <DataTable rows={rebalanceEvents} columns={eventColumns} rowKey={(row) => row.signal_date} />
      </section>

      <section className="surface">
        <SectionHeading
          eyebrow="POSITION SNAPSHOT"
          title="历史持仓"
          detail="选择任一交易日查看收盘估值。"
          action={
            <label className="select-control">
              <span>交易日</span>
              <select value={positionDate} onChange={(event) => setPositionDate(event.target.value)}>
                {positionDates.map((value) => <option key={value}>{value}</option>)}
              </select>
            </label>
          }
        />
        <DataTable rows={positions} columns={positionColumns} rowKey={(row) => row.symbol} />
      </section>
    </div>
  );
}
