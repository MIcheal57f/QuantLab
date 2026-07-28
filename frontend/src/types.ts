export type TrackName = "normal" | "strict";

export interface DashboardSnapshot {
  snapshot_schema_version: "1";
  meta: {
    title: string;
    asOf: string;
    demoId: string;
    backtestId: string;
    codeCommit: string;
    sampleId: string;
    source: string;
    demoManifestHash: string;
    backtestManifestHash: string;
    snapshotHash: string;
  };
  acceptance: {
    summary: AcceptanceSummary;
    checks: AcceptanceCheck[];
    categories: AcceptanceCategory[];
  };
  backtest: {
    metrics: BacktestMetrics;
    dailyValues: DailyValue[];
    dailyPositions: BacktestPosition[];
    rebalanceEvents: RebalanceEvent[];
  };
  portfolio: {
    manifest: PortfolioManifest;
    targetPositions: TargetPosition[];
    compositeScores: CompositeScore[];
    factorComponents: FactorComponent[];
    rebalanceSummary: RebalanceSummary[];
  };
  tracks: Record<TrackName, TrackSnapshot>;
  lineage: {
    nodes: LineageNode[];
    edges: LineageEdge[];
  };
}

export interface AcceptanceSummary {
  status: "PASS" | "FAIL";
  passed_checks: number;
  failed_checks: number;
  selected_instruments: number;
  factor_rows: number[];
  target_position_rows: number;
  price_limit_rows: number;
  normal_requested_quantity: number;
  normal_approved_quantity: number;
  normal_filled_quantity: number;
  normal_final_equity_fen: number;
  strict_requested_quantity: number;
  strict_approved_quantity: number;
  strict_filled_quantity: number;
  strict_target_deviations: number;
  factor_names: string[];
}

export interface AcceptanceCheck {
  sequence: number;
  category: string;
  check_name: string;
  status: "PASS" | "FAIL";
  expected: string;
  observed: string;
  evidence_artifact_id: string;
  message: string;
}

export interface AcceptanceCategory {
  category: string;
  passed: number;
  failed: number;
}

export interface BacktestMetrics {
  analysis_start: string;
  analysis_end: string;
  trading_days: number;
  rebalance_cycles: number;
  initial_cash_fen: number;
  final_cash_fen: number;
  final_market_value_fen: number;
  final_equity_fen: number;
  total_return: number;
  annualized_return: number;
  annualized_volatility: number;
  sharpe_ratio: number | null;
  max_drawdown: number;
  total_turnover: number;
  average_rebalance_turnover: number;
  total_trading_cost_fen: number;
  total_commission_fen: number;
  total_stamp_tax_fen: number;
  filled_orders: number;
  rejected_orders: number;
  skipped_orders: number;
  final_position_count: number;
}

export interface DailyValue {
  trading_date: string;
  cash_fen: number;
  market_value_fen: number;
  total_equity_fen: number;
  position_count: number;
  total_quantity: number;
  sellable_quantity: number;
  locked_quantity: number;
  realized_pnl_fen: number;
  unrealized_pnl_fen: number;
  total_pnl_fen: number;
  daily_return: number;
  cumulative_return: number;
  drawdown: number;
  trading_cost_fen: number;
  turnover: number;
}

export interface BacktestPosition {
  trading_date: string;
  symbol: string;
  quantity: number;
  sellable_quantity: number;
  locked_quantity: number;
  cost_basis_fen: number;
  mark_price: number;
  market_value_fen: number;
  unrealized_pnl_fen: number;
}

export interface RebalanceEvent {
  signal_date: string;
  execution_date: string;
  order_count: number;
  filled_orders: number;
  rejected_orders: number;
  gross_buy_notional_fen: number;
  gross_sell_notional_fen: number;
  trading_cost_fen: number;
  turnover: number;
  ending_cash_fen: number;
}

export interface PortfolioManifest {
  targetPortfolioId: string;
  topN: number;
  cashReserveWeight: number;
  rebalanceIntervalSessions: number;
  preprocessingMethod: string;
  scoreMethod: string;
}

export interface TargetPosition {
  rebalance_date: string;
  listing_id: string;
  symbol: string;
  score_rank: number;
  composite_score: number;
  target_weight: number;
}

export interface CompositeScore {
  factor_date: string;
  listing_id: string;
  symbol: string;
  composite_score: number;
  score_rank: number;
  is_rebalance_date: boolean;
  selected: boolean;
}

export interface FactorComponent {
  factor_date: string;
  listing_id: string;
  symbol: string;
  factor_name: string;
  raw_factor_value: number;
  winsorized_factor_value: number;
  standardized_factor_value: number;
  higher_is_better: boolean;
  direction_multiplier: number;
  normalized_weight: number;
  directed_factor_value: number;
  weighted_score_component: number;
}

export interface RebalanceSummary {
  factor_date: string;
  common_instrument_count: number;
  is_rebalance_date: boolean;
  selected_count: number;
  invested_weight: number;
  cash_reserve_weight: number;
  status: string;
}

export interface TrackSummary {
  sessions: number;
  requestedQuantity: number;
  approvedQuantity: number;
  filledQuantity: number;
  scaledOrders: number;
  rejectedOrders: number;
  totalFeesFen: number;
  warningAlerts: number;
  criticalAlerts: number;
  targetDeviations: number;
}

export interface RiskDecision {
  sequence: number;
  symbol: string;
  side: string;
  current_quantity: number;
  target_quantity: number;
  requested_quantity: number;
  approved_quantity: number;
  reference_close: number;
  estimated_approved_notional_fen: number;
  projected_cash_after_fen: number;
  action: string;
  reason: string | null;
}

export interface ExecutionOutcome {
  sequence: number;
  symbol: string;
  side: string;
  order_quantity: number;
  status: string;
  reason: string | null;
  market_open: number;
  fill_price: number | null;
  gross_notional_fen: number;
  total_fees_fen: number;
  cash_delta_fen: number;
}

export interface AlertRow {
  trading_date: string;
  severity: string;
  category: string;
  code: string;
  listing_id: string | null;
  message: string;
  source_artifact_id: string;
}

export interface ReconciliationRow {
  trading_date: string;
  symbol: string;
  target_quantity: number;
  expected_quantity: number;
  actual_quantity: number;
  target_difference: number;
  account_difference: number;
  status: string;
  reason: string;
}

export interface AccountPosition {
  symbol: string;
  quantity: number;
  sellable_quantity: number;
  locked_quantity: number;
  cost_basis_fen: number;
  average_cost_fen: number;
}

export interface CashLedgerRow {
  entry_sequence: number;
  execution_date: string;
  symbol: string;
  side: string;
  gross_notional_fen: number;
  total_fees_fen: number;
  cash_delta_fen: number;
  cash_before_fen: number;
  cash_after_fen: number;
}

export interface PositionLedgerRow {
  entry_sequence: number;
  entry_type: string;
  execution_date: string;
  symbol: string;
  quantity_delta: number;
  quantity_before: number;
  quantity_after: number;
  sellable_before: number;
  sellable_after: number;
  locked_before: number;
  locked_after: number;
  cost_basis_delta_fen: number;
  realized_pnl_fen: number;
  available_on_date: string | null;
}

export interface SettlementRow {
  symbol: string;
  quantity: number;
  available_on_date: string;
  source_broker_run_id: string;
}

export interface AccountSnapshot {
  snapshot: {
    account_id: string;
    account_ledger_id: string;
    as_of_date: string;
    cash_fen: number;
    cumulative_realized_pnl_fen: number;
  };
  positions: AccountPosition[];
  cashLedger: CashLedgerRow[];
  positionLedger: PositionLedgerRow[];
  pendingSettlements: SettlementRow[];
}

export interface OperationsReport {
  trading_date: string;
  operations_status: string;
  next_action: string;
  warning_alerts: number;
  critical_alerts: number;
  alert_count: number;
  action_required: boolean;
  daily_state: string;
  daily_report: {
    total_equity_fen: number;
    cash_fen: number;
    market_value_fen: number;
    target_deviations: number;
    locked_quantity: number;
    sellable_quantity: number;
    overall_status: string;
  };
}

export interface TrackSnapshot {
  name: TrackName;
  summary: TrackSummary;
  operations: OperationsReport[];
  riskDecisions: RiskDecision[];
  brokerOrders: Record<string, unknown>[];
  executions: ExecutionOutcome[];
  alerts: AlertRow[];
  reconciliations: ReconciliationRow[];
  account: AccountSnapshot | null;
}

export interface LineageNode {
  id: string;
  label: string;
  detail: string;
  kind: "data" | "research" | "portfolio" | "rules" | "execution" | "risk" | "acceptance";
}

export interface LineageEdge {
  source: string;
  target: string;
  label: string;
}
