"""Replay target portfolios through orders, Broker, account, and daily valuation."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.data.research_sample import BoundResearchSample, load_bound_research_sample
from ashare_quant.execution.account_ledger import (
    AccountLedgerBuilder,
    AccountLedgerRequest,
    AccountStateSnapshot,
    BoundAccountLedger,
    account_snapshot_for_date,
    load_bound_account_ledger,
)
from ashare_quant.execution.broker import (
    BoundBrokerSimulation,
    BrokerSimulationRequest,
    BrokerSimulator,
    load_bound_broker_simulation,
)
from ashare_quant.execution.order_plan import (
    AccountSnapshot,
    BoundOrderPlan,
    OrderPlanBuilder,
    OrderPlanRequest,
    load_bound_order_plan,
)
from ashare_quant.execution.price_limits import BoundPriceLimits, load_bound_price_limits
from ashare_quant.portfolio.target_portfolio import (
    BoundTargetPortfolio,
    load_bound_target_portfolio,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_DAILY_VALUE_COLUMNS = (
    "backtest_id",
    "trading_date",
    "cash_fen",
    "market_value_fen",
    "total_equity_fen",
    "position_count",
    "total_quantity",
    "sellable_quantity",
    "locked_quantity",
    "cost_basis_fen",
    "realized_pnl_fen",
    "unrealized_pnl_fen",
    "total_pnl_fen",
    "daily_return",
    "cumulative_return",
    "drawdown",
    "gross_buy_notional_fen",
    "gross_sell_notional_fen",
    "trading_cost_fen",
    "turnover",
)
_DAILY_POSITION_COLUMNS = (
    "backtest_id",
    "trading_date",
    "listing_id",
    "symbol",
    "quantity",
    "sellable_quantity",
    "locked_quantity",
    "cost_basis_fen",
    "mark_price",
    "mark_price_source",
    "market_value_fen",
    "unrealized_pnl_fen",
)
_REBALANCE_COLUMNS = (
    "backtest_id",
    "signal_date",
    "execution_date",
    "order_plan_id",
    "broker_run_id",
    "account_ledger_id",
    "order_count",
    "filled_orders",
    "rejected_orders",
    "skipped_orders",
    "gross_buy_notional_fen",
    "gross_sell_notional_fen",
    "trading_cost_fen",
    "turnover_denominator_fen",
    "turnover",
    "ending_cash_fen",
    "ending_position_count",
)


class BacktestError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class BacktestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    backtest_id: str = Field(pattern=_SAFE_ID)
    parent_target_portfolio_id: str = Field(pattern=_SAFE_ID)
    parent_price_limit_id: str = Field(pattern=_SAFE_ID)
    account_id: str = Field(pattern=_SAFE_ID)
    initial_cash_fen: PositiveInt
    analysis_start: date
    analysis_end: date
    annualization_sessions: PositiveInt = 252
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.analysis_end <= self.analysis_start:
            raise ValueError("analysis_end must follow analysis_start.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class ParentTargetReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_portfolio_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    target_positions_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ParentLimitReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    price_limit_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    price_limits_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sample_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ReplayCycleReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    signal_date: date
    execution_date: date
    order_plan_id: str = Field(pattern=_SAFE_ID)
    order_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    order_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    broker_run_id: str = Field(pattern=_SAFE_ID)
    broker_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    broker_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    account_ledger_id: str = Field(pattern=_SAFE_ID)
    account_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    account_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class BacktestMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    analysis_start: date
    analysis_end: date
    trading_days: PositiveInt
    rebalance_cycles: PositiveInt
    initial_cash_fen: PositiveInt
    final_cash_fen: NonNegativeInt
    final_market_value_fen: NonNegativeInt
    final_equity_fen: PositiveInt
    total_return: float
    annualized_return: float
    annualized_volatility: float = Field(ge=0)
    sharpe_ratio: float | None
    max_drawdown: float = Field(ge=0, le=1)
    total_turnover: float = Field(ge=0)
    average_rebalance_turnover: float = Field(ge=0)
    total_trading_cost_fen: NonNegativeInt
    total_commission_fen: NonNegativeInt
    total_stamp_tax_fen: NonNegativeInt
    filled_orders: NonNegativeInt
    rejected_orders: NonNegativeInt
    skipped_orders: NonNegativeInt
    final_position_count: NonNegativeInt


class BacktestManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    backtest_schema_version: str = "1"
    created_at: datetime
    request: BacktestRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_target_portfolio: ParentTargetReference
    parent_price_limits: ParentLimitReference
    replay_cycles: tuple[ReplayCycleReference, ...] = Field(min_length=1)
    valuation_method: str = "DAILY_CLOSE_LAST_CLOSE_FOR_SUSPENSION"
    return_method: str = "DAILY_EQUITY_TIME_WEIGHTED_NO_EXTERNAL_FLOWS"
    turnover_method: str = "GROSS_TRADED_NOTIONAL_OVER_PRIOR_CLOSE_EQUITY"
    daily_values_file: FileManifest
    daily_positions_file: FileManifest
    rebalance_events_file: FileManifest
    performance_summary_file: FileManifest
    metrics: BacktestMetrics

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_utc(self.created_at)
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
        if self.parent_target_portfolio.target_portfolio_id != (
            self.request.parent_target_portfolio_id
        ):
            raise ValueError("Target portfolio parent does not match the request.")
        if self.parent_price_limits.price_limit_id != self.request.parent_price_limit_id:
            raise ValueError("Price-limit parent does not match the request.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class BacktestResult:
    manifest: BacktestManifest
    manifest_path: Path
    daily_values_path: Path
    daily_positions_path: Path
    rebalance_events_path: Path
    performance_summary_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundBacktest:
    manifest: BacktestManifest
    manifest_path: Path
    daily_values: pd.DataFrame
    daily_positions: pd.DataFrame
    rebalance_events: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _ReplayCycle:
    signal_date: date
    order_plan: BoundOrderPlan
    broker: BoundBrokerSimulation
    account: BoundAccountLedger


@dataclass(frozen=True, slots=True)
class _ComputedBacktest:
    daily_values: pd.DataFrame
    daily_positions: pd.DataFrame
    rebalance_events: pd.DataFrame
    metrics: BacktestMetrics


class BacktestBuilder:
    def __init__(
        self,
        *,
        target_root: Path,
        price_limit_root: Path,
        sample_root: Path,
        universe_data_root: Path,
        market_data_root: Path,
        output_root: Path,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.target_root = target_root.resolve()
        self.price_limit_root = price_limit_root.resolve()
        self.sample_root = sample_root.resolve()
        self.universe_data_root = universe_data_root.resolve()
        self.market_data_root = market_data_root.resolve()
        self.output_root = output_root.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def build(self, request: BacktestRequest) -> BacktestResult:
        target = load_bound_target_portfolio(
            target_root=self.target_root,
            target_portfolio_id=request.parent_target_portfolio_id,
        )
        limits = load_bound_price_limits(
            price_limit_root=self.price_limit_root,
            price_limit_id=request.parent_price_limit_id,
        )
        sample = self._load_sample(target=target, limits=limits, request=request)
        target_parent = _target_reference(target)
        limit_parent = _limit_reference(limits)
        artifact_dir = self.output_root / "backtests" / request.backtest_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                manifest_path=manifest_path,
                request=request,
                target_parent=target_parent,
                limit_parent=limit_parent,
            )
        if artifact_dir.exists():
            raise BacktestError(
                "PARTIAL_BACKTEST_EXISTS",
                f"Backtest directory exists without a manifest: {artifact_dir}",
            )
        cycles = self._run_cycles(request=request, target=target)
        computed = _compute_backtest(
            request=request,
            sample=sample,
            cycles=cycles,
        )
        cycle_references = tuple(_cycle_reference(cycle) for cycle in cycles)
        return self._publish(
            request=request,
            target_parent=target_parent,
            limit_parent=limit_parent,
            cycle_references=cycle_references,
            computed=computed,
        )

    def _load_sample(
        self,
        *,
        target: BoundTargetPortfolio,
        limits: BoundPriceLimits,
        request: BacktestRequest,
    ) -> BoundResearchSample:
        scores = target.composite_scores.loc[
            target.composite_scores["factor_date"].between(
                request.analysis_start, request.analysis_end
            )
        ]
        sample_ids = tuple(sorted(scores["sample_id"].unique()))
        if len(sample_ids) != 1:
            raise BacktestError(
                "BACKTEST_SAMPLE_ID_MISMATCH", f"Expected one sample, observed {sample_ids}."
            )
        sample = load_bound_research_sample(
            sample_root=self.sample_root,
            sample_id=sample_ids[0],
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
        )
        if sample.manifest.content_hash() != limits.manifest.parent_sample.manifest_content_hash:
            raise BacktestError(
                "BACKTEST_PARENT_SAMPLE_MISMATCH",
                "Target portfolio and price limits must bind the same sample.",
            )
        if not (
            limits.manifest.request.start_date <= request.analysis_start
            and limits.manifest.request.end_date >= request.analysis_end
        ):
            raise BacktestError(
                "PRICE_LIMIT_RANGE_INCOMPLETE", "Price limits do not cover the backtest range."
            )
        return sample

    def _run_cycles(
        self, *, request: BacktestRequest, target: BoundTargetPortfolio
    ) -> tuple[_ReplayCycle, ...]:
        target_rows = target.target_positions.loc[
            target.target_positions["rebalance_date"].between(
                request.analysis_start, request.analysis_end
            )
        ]
        rebalance_dates = tuple(sorted(target_rows["rebalance_date"].unique()))
        if not rebalance_dates:
            raise BacktestError("NO_REBALANCE_DATES", "No target rebalances exist in the range.")
        order_builder = OrderPlanBuilder(
            target_root=self.target_root,
            sample_root=self.sample_root,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
            output_root=self.output_root,
        )
        broker = BrokerSimulator(
            order_root=self.output_root,
            price_limit_root=self.price_limit_root,
            sample_root=self.sample_root,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
            output_root=self.output_root,
        )
        ledger = AccountLedgerBuilder(
            broker_root=self.output_root,
            order_root=self.output_root,
            sample_root=self.sample_root,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
            account_root=self.output_root,
            output_root=self.output_root,
        )
        parent_account: BoundAccountLedger | None = None
        cycles: list[_ReplayCycle] = []
        for signal_date in rebalance_dates:
            account = (
                AccountSnapshot(
                    account_id=request.account_id,
                    as_of_date=signal_date,
                    cash_fen=request.initial_cash_fen,
                )
                if parent_account is None
                else account_snapshot_for_date(parent_account.snapshot, as_of_date=signal_date)
            )
            date_key = signal_date.strftime("%Y%m%d")
            order_id = f"{request.backtest_id}-{date_key}-orders"
            order_result = order_builder.build(
                OrderPlanRequest(
                    order_plan_id=order_id,
                    parent_target_portfolio_id=request.parent_target_portfolio_id,
                    rebalance_date=signal_date,
                    account=account,
                    code_commit=request.code_commit,
                )
            )
            order_plan = load_bound_order_plan(order_root=self.output_root, order_plan_id=order_id)
            if order_plan.manifest.metrics.execution_date > request.analysis_end:
                raise BacktestError(
                    "EXECUTION_AFTER_BACKTEST_END",
                    f"Execution for {signal_date} exceeds analysis_end.",
                )
            broker_id = f"{request.backtest_id}-{date_key}-broker"
            broker.simulate(
                BrokerSimulationRequest(
                    broker_run_id=broker_id,
                    parent_order_plan_id=order_result.manifest.request.order_plan_id,
                    parent_price_limit_id=request.parent_price_limit_id,
                    code_commit=request.code_commit,
                )
            )
            broker_result = load_bound_broker_simulation(
                broker_root=self.output_root, broker_run_id=broker_id
            )
            ledger_id = f"{request.backtest_id}-{date_key}-account"
            ledger.build(
                AccountLedgerRequest(
                    account_ledger_id=ledger_id,
                    parent_broker_run_id=broker_id,
                    parent_account_ledger_id=(
                        parent_account.manifest.request.account_ledger_id
                        if parent_account is not None
                        else None
                    ),
                    code_commit=request.code_commit,
                )
            )
            parent_account = load_bound_account_ledger(
                account_root=self.output_root, account_ledger_id=ledger_id
            )
            cycles.append(
                _ReplayCycle(
                    signal_date=signal_date,
                    order_plan=order_plan,
                    broker=broker_result,
                    account=parent_account,
                )
            )
        return tuple(cycles)

    def _publish(
        self,
        *,
        request: BacktestRequest,
        target_parent: ParentTargetReference,
        limit_parent: ParentLimitReference,
        cycle_references: tuple[ReplayCycleReference, ...],
        computed: _ComputedBacktest,
    ) -> BacktestResult:
        artifact_dir = self.output_root / "backtests" / request.backtest_id
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="backtest-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.backtest_id
            staged.mkdir()
            paths = _artifact_paths(staged)
            computed.daily_values.to_parquet(paths["values"], engine="pyarrow", index=False)
            computed.daily_positions.to_parquet(paths["positions"], engine="pyarrow", index=False)
            computed.rebalance_events.to_parquet(paths["events"], engine="pyarrow", index=False)
            paths["summary"].write_text(
                _metrics_json(computed.metrics), encoding="utf-8", newline="\n"
            )
            _verify_round_trip(paths=paths, expected=computed)
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)
        paths = _artifact_paths(artifact_dir)
        manifest = BacktestManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_target_portfolio=target_parent,
            parent_price_limits=limit_parent,
            replay_cycles=cycle_references,
            daily_values_file=_file_manifest(
                root=self.output_root,
                path=paths["values"],
                rows=len(computed.daily_values),
                minimum=request.analysis_start,
                maximum=request.analysis_end,
            ),
            daily_positions_file=_file_manifest(
                root=self.output_root,
                path=paths["positions"],
                rows=len(computed.daily_positions),
                minimum=(
                    computed.daily_positions["trading_date"].min()
                    if not computed.daily_positions.empty
                    else None
                ),
                maximum=(
                    computed.daily_positions["trading_date"].max()
                    if not computed.daily_positions.empty
                    else None
                ),
            ),
            rebalance_events_file=_file_manifest(
                root=self.output_root,
                path=paths["events"],
                rows=len(computed.rebalance_events),
                minimum=min(cycle.execution_date for cycle in cycle_references),
                maximum=max(cycle.execution_date for cycle in cycle_references),
            ),
            performance_summary_file=_file_manifest(
                root=self.output_root,
                path=paths["summary"],
                rows=1,
                minimum=request.analysis_start,
                maximum=request.analysis_end,
            ),
            metrics=computed.metrics,
        )
        manifest_path = artifact_dir / "manifest.json"
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return _result(manifest, manifest_path, self.output_root, False)

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: BacktestRequest,
        target_parent: ParentTargetReference,
        limit_parent: ParentLimitReference,
    ) -> BacktestResult:
        bound = load_bound_backtest(
            backtest_root=self.output_root,
            backtest_id=request.backtest_id,
        )
        manifest = bound.manifest
        if (
            manifest.request != request
            or manifest.parent_target_portfolio != target_parent
            or manifest.parent_price_limits != limit_parent
        ):
            raise BacktestError(
                "BACKTEST_ID_CONFLICT", "backtest_id already belongs to different inputs."
            )
        _verify_manifest_files(self.output_root, manifest)
        _verify_cycle_references(self.output_root, manifest.replay_cycles)
        return _result(manifest, manifest_path, self.output_root, True)


def read_backtest_manifest(source: Path) -> BacktestManifest:
    return BacktestManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_backtest(*, backtest_root: Path, backtest_id: str) -> BoundBacktest:
    root = backtest_root.resolve()
    manifest_path = root / "backtests" / backtest_id / "manifest.json"
    if not manifest_path.is_file():
        raise BacktestError(
            "BACKTEST_MANIFEST_NOT_FOUND", f"Backtest manifest does not exist: {manifest_path}"
        )
    manifest = read_backtest_manifest(manifest_path)
    if manifest.request.backtest_id != backtest_id:
        raise BacktestError(
            "BACKTEST_ID_MISMATCH",
            f"Manifest contains {manifest.request.backtest_id}, expected {backtest_id}.",
        )
    _verify_manifest_files(root, manifest)
    _verify_cycle_references(root, manifest.replay_cycles)
    paths = _manifest_paths(root, manifest)
    bound = BoundBacktest(
        manifest=manifest,
        manifest_path=manifest_path,
        daily_values=pd.read_parquet(paths["values"], engine="pyarrow"),
        daily_positions=pd.read_parquet(paths["positions"], engine="pyarrow"),
        rebalance_events=pd.read_parquet(paths["events"], engine="pyarrow"),
    )
    _validate_backtest_tables(bound)
    return bound


def _compute_backtest(
    *, request: BacktestRequest, sample: BoundResearchSample, cycles: tuple[_ReplayCycle, ...]
) -> _ComputedBacktest:
    sessions = _common_sessions(
        sample=sample, start=request.analysis_start, end=request.analysis_end
    )
    execution_dates = tuple(cycle.broker.manifest.metrics.execution_date for cycle in cycles)
    account_dates = tuple(cycle.account.snapshot.as_of_date for cycle in cycles)
    if execution_dates != account_dates:
        raise BacktestError(
            "REPLAY_CYCLE_DATE_MISMATCH",
            "Broker execution dates must match account snapshot dates.",
        )
    if tuple(sorted(execution_dates)) != execution_dates:
        raise BacktestError(
            "UNSORTED_REPLAY_CYCLES", "Replay cycles must use ascending execution dates."
        )
    cycle_map = dict(zip(execution_dates, cycles, strict=True))
    if len(cycle_map) != len(cycles):
        raise BacktestError("DUPLICATE_EXECUTION_DATE", "Replay cycles share an execution date.")
    events = _base_rebalance_events(request=request, cycles=cycles)
    if events.duplicated("execution_date").any():
        raise BacktestError("DUPLICATE_EXECUTION_DATE", "Replay cycles share an execution date.")
    event_map = events.set_index("execution_date")
    bars = sample.market_version.frames["bars_daily"].sort_values(
        ["trading_date", "listing_id"], kind="stable"
    )
    symbol_map = sample.selected_instruments.set_index("listing_id")["symbol"].to_dict()
    last_close: dict[str, Decimal] = {}
    for row in bars.loc[bars["trading_date"] < request.analysis_start].itertuples(index=False):
        last_close[str(row.listing_id)] = Decimal(str(row.close))
    initial = AccountStateSnapshot(
        account_ledger_id=f"bootstrap-{request.account_id}",
        account_id=request.account_id,
        as_of_date=request.analysis_start,
        cash_fen=request.initial_cash_fen,
    )
    latest = initial
    value_rows: list[dict[str, object]] = []
    position_rows: list[dict[str, object]] = []
    previous_equity: int | None = None
    running_peak = request.initial_cash_fen
    event_denominators: dict[date, int] = {}
    bars_by_date = {key: value for key, value in bars.groupby("trading_date", sort=False)}
    for trading_date in sessions:
        if trading_date in cycle_map:
            latest = cycle_map[trading_date].account.snapshot
        day_bars = bars_by_date.get(trading_date, pd.DataFrame())
        current_close: dict[str, Decimal] = {}
        if not day_bars.empty:
            for row in day_bars.itertuples(index=False):
                value = Decimal(str(row.close))
                last_close[str(row.listing_id)] = value
                current_close[str(row.listing_id)] = value
        account_view = account_snapshot_for_date(latest, as_of_date=trading_date)
        full_map = {position.listing_id: position for position in latest.positions}
        market_value = 0
        unrealized = 0
        for position in account_view.positions:
            listing_id = position.listing_id
            if listing_id not in last_close:
                raise BacktestError(
                    "MISSING_VALUATION_PRICE",
                    f"No close is available to value {listing_id} on {trading_date}.",
                )
            price = last_close[listing_id]
            value_fen = _price_fen(price) * position.quantity
            cost_basis = full_map[listing_id].cost_basis_fen
            market_value += value_fen
            unrealized += value_fen - cost_basis
            position_rows.append(
                {
                    "backtest_id": request.backtest_id,
                    "trading_date": trading_date,
                    "listing_id": listing_id,
                    "symbol": symbol_map[listing_id],
                    "quantity": position.quantity,
                    "sellable_quantity": position.sellable_quantity,
                    "locked_quantity": position.quantity - position.sellable_quantity,
                    "cost_basis_fen": cost_basis,
                    "mark_price": float(price),
                    "mark_price_source": (
                        "CLOSE" if listing_id in current_close else "LAST_CLOSE_CARRY_FORWARD"
                    ),
                    "market_value_fen": value_fen,
                    "unrealized_pnl_fen": value_fen - cost_basis,
                }
            )
        equity = account_view.cash_fen + market_value
        if equity <= 0:
            raise BacktestError("NON_POSITIVE_BACKTEST_EQUITY", "Daily equity must be positive.")
        daily_return = 0.0 if previous_equity is None else equity / previous_equity - 1.0
        cumulative_return = equity / request.initial_cash_fen - 1.0
        running_peak = max(running_peak, equity)
        drawdown = equity / running_peak - 1.0
        if trading_date in event_map.index:
            event = event_map.loc[trading_date]
            denominator = previous_equity or request.initial_cash_fen
            gross_buy = int(event["gross_buy_notional_fen"])
            gross_sell = int(event["gross_sell_notional_fen"])
            trading_cost = int(event["trading_cost_fen"])
            turnover = (gross_buy + gross_sell) / denominator
            event_denominators[trading_date] = denominator
        else:
            gross_buy = 0
            gross_sell = 0
            trading_cost = 0
            turnover = 0.0
        total_pnl = equity - request.initial_cash_fen
        if total_pnl != latest.cumulative_realized_pnl_fen + unrealized:
            raise BacktestError(
                "BACKTEST_PNL_NOT_CONSERVED",
                f"Realized and unrealized PnL do not reconcile on {trading_date}.",
            )
        value_rows.append(
            {
                "backtest_id": request.backtest_id,
                "trading_date": trading_date,
                "cash_fen": account_view.cash_fen,
                "market_value_fen": market_value,
                "total_equity_fen": equity,
                "position_count": len(account_view.positions),
                "total_quantity": sum(p.quantity for p in account_view.positions),
                "sellable_quantity": sum(p.sellable_quantity for p in account_view.positions),
                "locked_quantity": sum(
                    p.quantity - p.sellable_quantity for p in account_view.positions
                ),
                "cost_basis_fen": sum(p.cost_basis_fen for p in latest.positions),
                "realized_pnl_fen": latest.cumulative_realized_pnl_fen,
                "unrealized_pnl_fen": unrealized,
                "total_pnl_fen": total_pnl,
                "daily_return": daily_return,
                "cumulative_return": cumulative_return,
                "drawdown": drawdown,
                "gross_buy_notional_fen": gross_buy,
                "gross_sell_notional_fen": gross_sell,
                "trading_cost_fen": trading_cost,
                "turnover": turnover,
            }
        )
        previous_equity = equity
    daily_values = pd.DataFrame(value_rows, columns=_DAILY_VALUE_COLUMNS)
    daily_positions = pd.DataFrame(position_rows, columns=_DAILY_POSITION_COLUMNS)
    for execution_date, denominator in event_denominators.items():
        mask = events["execution_date"] == execution_date
        events.loc[mask, "turnover_denominator_fen"] = denominator
        events.loc[mask, "turnover"] = float(
            daily_values.loc[daily_values["trading_date"] == execution_date, "turnover"].iloc[0]
        )
    events["turnover_denominator_fen"] = events["turnover_denominator_fen"].astype("int64")
    metrics = _performance_metrics(
        request=request, daily_values=daily_values, events=events, cycles=cycles
    )
    computed = _ComputedBacktest(
        daily_values=daily_values,
        daily_positions=daily_positions,
        rebalance_events=events,
        metrics=metrics,
    )
    _validate_computed(computed, request=request)
    return computed


def _base_rebalance_events(
    *, request: BacktestRequest, cycles: tuple[_ReplayCycle, ...]
) -> pd.DataFrame:
    rows = []
    for cycle in cycles:
        broker_metrics = cycle.broker.manifest.metrics
        account_metrics = cycle.account.manifest.metrics
        rows.append(
            {
                "backtest_id": request.backtest_id,
                "signal_date": cycle.signal_date,
                "execution_date": broker_metrics.execution_date,
                "order_plan_id": cycle.order_plan.manifest.request.order_plan_id,
                "broker_run_id": cycle.broker.manifest.request.broker_run_id,
                "account_ledger_id": cycle.account.manifest.request.account_ledger_id,
                "order_count": broker_metrics.input_orders,
                "filled_orders": broker_metrics.filled_orders,
                "rejected_orders": broker_metrics.rejected_orders,
                "skipped_orders": broker_metrics.skipped_orders,
                "gross_buy_notional_fen": broker_metrics.gross_buy_notional_fen,
                "gross_sell_notional_fen": broker_metrics.gross_sell_notional_fen,
                "trading_cost_fen": broker_metrics.total_fees_fen,
                "turnover_denominator_fen": 0,
                "turnover": 0.0,
                "ending_cash_fen": account_metrics.ending_cash_fen,
                "ending_position_count": account_metrics.ending_position_count,
            }
        )
    return pd.DataFrame(rows, columns=_REBALANCE_COLUMNS)


def _performance_metrics(
    *,
    request: BacktestRequest,
    daily_values: pd.DataFrame,
    events: pd.DataFrame,
    cycles: tuple[_ReplayCycle, ...],
) -> BacktestMetrics:
    final = daily_values.iloc[-1]
    returns = daily_values["daily_return"].iloc[1:].astype(float)
    periods = len(returns)
    total_return = float(final["total_equity_fen"] / request.initial_cash_fen - 1.0)
    annualized_return = (
        float((1.0 + total_return) ** (request.annualization_sessions / periods) - 1.0)
        if periods > 0 and total_return > -1
        else 0.0
    )
    daily_std = float(returns.std(ddof=1)) if len(returns) >= 2 else 0.0
    annualized_volatility = daily_std * math.sqrt(request.annualization_sessions)
    sharpe = (
        float(returns.mean() / daily_std * math.sqrt(request.annualization_sessions))
        if daily_std > 0
        else None
    )
    return BacktestMetrics(
        analysis_start=request.analysis_start,
        analysis_end=request.analysis_end,
        trading_days=len(daily_values),
        rebalance_cycles=len(events),
        initial_cash_fen=request.initial_cash_fen,
        final_cash_fen=int(final["cash_fen"]),
        final_market_value_fen=int(final["market_value_fen"]),
        final_equity_fen=int(final["total_equity_fen"]),
        total_return=total_return,
        annualized_return=annualized_return,
        annualized_volatility=annualized_volatility,
        sharpe_ratio=sharpe,
        max_drawdown=float(-daily_values["drawdown"].min()),
        total_turnover=float(events["turnover"].sum()),
        average_rebalance_turnover=float(events["turnover"].mean()),
        total_trading_cost_fen=int(events["trading_cost_fen"].sum()),
        total_commission_fen=sum(cycle.broker.manifest.metrics.commission_fen for cycle in cycles),
        total_stamp_tax_fen=sum(cycle.broker.manifest.metrics.stamp_tax_fen for cycle in cycles),
        filled_orders=int(events["filled_orders"].sum()),
        rejected_orders=int(events["rejected_orders"].sum()),
        skipped_orders=int(events["skipped_orders"].sum()),
        final_position_count=int(final["position_count"]),
    )


def _common_sessions(*, sample: BoundResearchSample, start: date, end: date) -> tuple[date, ...]:
    exchanges = tuple(sorted(set(sample.selected_instruments["exchange"])))
    calendar = sample.market_version.frames["trading_calendar"]
    pivot = calendar.loc[calendar["exchange"].isin(exchanges)].pivot(
        index="calendar_date", columns="exchange", values="is_open"
    )
    sessions = tuple(
        session
        for session, row in pivot.sort_index().iterrows()
        if start <= session <= end and row.notna().all() and bool(row.all())
    )
    if not sessions or sessions[0] != start or sessions[-1] != end:
        raise BacktestError(
            "BACKTEST_SESSION_RANGE_INCOMPLETE",
            "analysis_start and analysis_end must be covered common sessions.",
        )
    return sessions


def _validate_computed(computed: _ComputedBacktest, *, request: BacktestRequest) -> None:
    values = computed.daily_values
    positions = computed.daily_positions
    events = computed.rebalance_events
    if tuple(values.columns) != _DAILY_VALUE_COLUMNS:
        raise BacktestError("DAILY_VALUE_SCHEMA_MISMATCH", "Daily value columns are invalid.")
    if tuple(positions.columns) != _DAILY_POSITION_COLUMNS:
        raise BacktestError("DAILY_POSITION_SCHEMA_MISMATCH", "Position columns are invalid.")
    if tuple(events.columns) != _REBALANCE_COLUMNS:
        raise BacktestError("REBALANCE_SCHEMA_MISMATCH", "Rebalance columns are invalid.")
    if values.empty or values.duplicated("trading_date").any():
        raise BacktestError("INVALID_DAILY_VALUES", "Daily value dates must be unique.")
    if positions.duplicated(["trading_date", "listing_id"]).any():
        raise BacktestError("DUPLICATE_DAILY_POSITION", "Daily position keys must be unique.")
    if events.empty or events.duplicated("execution_date").any():
        raise BacktestError("INVALID_REBALANCE_EVENTS", "Execution dates must be unique.")
    if not set(events["execution_date"]).issubset(set(values["trading_date"])):
        raise BacktestError(
            "REBALANCE_OUTSIDE_DAILY_VALUES", "Every execution date requires a daily value row."
        )
    if (events["turnover_denominator_fen"] <= 0).any():
        raise BacktestError(
            "INVALID_TURNOVER_DENOMINATOR", "Turnover denominators must be positive."
        )
    if values.iloc[0]["trading_date"] != request.analysis_start:
        raise BacktestError("BACKTEST_START_MISMATCH", "Daily values start on the wrong date.")
    if values.iloc[-1]["trading_date"] != request.analysis_end:
        raise BacktestError("BACKTEST_END_MISMATCH", "Daily values end on the wrong date.")
    if not np.isfinite(
        values[["daily_return", "cumulative_return", "drawdown", "turnover"]].to_numpy()
    ).all():
        raise BacktestError("NON_FINITE_BACKTEST_METRIC", "Daily metrics must be finite.")
    if (values["drawdown"] > 1e-12).any():
        raise BacktestError("POSITIVE_DRAWDOWN", "Drawdown cannot be positive.")
    if not (values["cash_fen"] + values["market_value_fen"]).eq(values["total_equity_fen"]).all():
        raise BacktestError("DAILY_EQUITY_NOT_CONSERVED", "Daily equity does not balance.")
    if (
        not (values["realized_pnl_fen"] + values["unrealized_pnl_fen"])
        .eq(values["total_pnl_fen"])
        .all()
    ):
        raise BacktestError("DAILY_PNL_NOT_CONSERVED", "Daily PnL does not balance.")
    if not values["total_pnl_fen"].eq(values["total_equity_fen"] - request.initial_cash_fen).all():
        raise BacktestError(
            "DAILY_PNL_EQUITY_MISMATCH", "Daily PnL must equal equity less initial cash."
        )
    if computed.metrics.total_trading_cost_fen != int(events["trading_cost_fen"].sum()):
        raise BacktestError("TRADING_COST_NOT_CONSERVED", "Trading costs do not balance.")


def _validate_backtest_tables(bound: BoundBacktest) -> None:
    computed = _ComputedBacktest(
        daily_values=bound.daily_values,
        daily_positions=bound.daily_positions,
        rebalance_events=bound.rebalance_events,
        metrics=bound.manifest.metrics,
    )
    _validate_computed(computed, request=bound.manifest.request)
    if (
        int(bound.daily_values.iloc[-1]["total_equity_fen"])
        != bound.manifest.metrics.final_equity_fen
    ):
        raise BacktestError(
            "FINAL_EQUITY_MISMATCH", "Daily values and manifest final equity differ."
        )


def _target_reference(target: BoundTargetPortfolio) -> ParentTargetReference:
    manifest = target.manifest
    return ParentTargetReference(
        target_portfolio_id=manifest.request.target_portfolio_id,
        manifest_sha256=_sha256_file(target.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        target_positions_sha256=manifest.target_positions_file.sha256,
    )


def _limit_reference(limits: BoundPriceLimits) -> ParentLimitReference:
    manifest = limits.manifest
    return ParentLimitReference(
        price_limit_id=manifest.request.price_limit_id,
        manifest_sha256=_sha256_file(limits.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        price_limits_sha256=manifest.price_limits_file.sha256,
        sample_manifest_content_hash=manifest.parent_sample.manifest_content_hash,
    )


def _cycle_reference(cycle: _ReplayCycle) -> ReplayCycleReference:
    return ReplayCycleReference(
        signal_date=cycle.signal_date,
        execution_date=cycle.broker.manifest.metrics.execution_date,
        order_plan_id=cycle.order_plan.manifest.request.order_plan_id,
        order_manifest_sha256=_sha256_file(cycle.order_plan.manifest_path),
        order_manifest_content_hash=cycle.order_plan.manifest.content_hash(),
        broker_run_id=cycle.broker.manifest.request.broker_run_id,
        broker_manifest_sha256=_sha256_file(cycle.broker.manifest_path),
        broker_manifest_content_hash=cycle.broker.manifest.content_hash(),
        account_ledger_id=cycle.account.manifest.request.account_ledger_id,
        account_manifest_sha256=_sha256_file(cycle.account.manifest_path),
        account_manifest_content_hash=cycle.account.manifest.content_hash(),
    )


def _verify_cycle_references(root: Path, cycles: tuple[ReplayCycleReference, ...]) -> None:
    for cycle in cycles:
        paths = (
            (
                root / "order_plans" / cycle.order_plan_id / "manifest.json",
                cycle.order_manifest_sha256,
            ),
            (
                root / "broker_simulations" / cycle.broker_run_id / "manifest.json",
                cycle.broker_manifest_sha256,
            ),
            (
                root / "account_ledgers" / cycle.account_ledger_id / "manifest.json",
                cycle.account_manifest_sha256,
            ),
        )
        for path, expected in paths:
            if not path.is_file() or _sha256_file(path) != expected:
                raise BacktestError(
                    "REPLAY_CYCLE_CHANGED", f"Replay cycle manifest changed: {path}"
                )


def _price_fen(price: Decimal) -> int:
    result = int((price * Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP))
    if result <= 0:
        raise BacktestError("NON_POSITIVE_MARK_PRICE", "Mark prices must be positive.")
    return result


def _metrics_json(metrics: BacktestMetrics) -> str:
    return (
        json.dumps(
            metrics.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n"
    )


def _artifact_paths(root: Path) -> dict[str, Path]:
    return {
        "values": root / "daily_values.parquet",
        "positions": root / "daily_positions.parquet",
        "events": root / "rebalance_events.parquet",
        "summary": root / "performance_summary.json",
    }


def _manifest_paths(root: Path, manifest: BacktestManifest) -> dict[str, Path]:
    return {
        "values": root / manifest.daily_values_file.relative_path,
        "positions": root / manifest.daily_positions_file.relative_path,
        "events": root / manifest.rebalance_events_file.relative_path,
        "summary": root / manifest.performance_summary_file.relative_path,
    }


def _manifest_files(manifest: BacktestManifest) -> tuple[FileManifest, ...]:
    return (
        manifest.daily_values_file,
        manifest.daily_positions_file,
        manifest.rebalance_events_file,
        manifest.performance_summary_file,
    )


def _file_manifest(
    *, root: Path, path: Path, rows: int, minimum: date | None, maximum: date | None
) -> FileManifest:
    return build_file_manifest(
        root=root,
        file_path=path,
        row_count=rows,
        schema_version="1",
        min_date=minimum,
        max_date=maximum,
    )


def _verify_round_trip(*, paths: dict[str, Path], expected: _ComputedBacktest) -> None:
    pairs = (
        ("values", expected.daily_values),
        ("positions", expected.daily_positions),
        ("events", expected.rebalance_events),
    )
    for name, expected_frame in pairs:
        observed = pd.read_parquet(paths[name], engine="pyarrow")
        try:
            pd.testing.assert_frame_equal(observed, expected_frame, check_dtype=False)
        except AssertionError as exc:
            raise BacktestError(
                "BACKTEST_ROUND_TRIP_FAILED", f"{name} changed during round trip."
            ) from exc
    observed_metrics = BacktestMetrics.model_validate_json(paths["summary"].read_text("utf-8"))
    if observed_metrics != expected.metrics:
        raise BacktestError("BACKTEST_SUMMARY_CHANGED", "Performance summary changed.")


def _verify_manifest_files(root: Path, manifest: BacktestManifest) -> None:
    for entry in _manifest_files(manifest):
        try:
            actual = build_file_manifest(
                root=root,
                file_path=root / entry.relative_path,
                row_count=entry.row_count,
                schema_version=entry.schema_version,
                min_date=entry.min_date,
                max_date=entry.max_date,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise BacktestError(
                "BACKTEST_FILE_MISSING", f"Cannot verify {entry.relative_path}."
            ) from exc
        if actual != entry:
            raise BacktestError(
                "BACKTEST_FILE_CHANGED", f"Backtest file changed: {entry.relative_path}"
            )


def _result(
    manifest: BacktestManifest, manifest_path: Path, root: Path, reused: bool
) -> BacktestResult:
    paths = _manifest_paths(root, manifest)
    return BacktestResult(
        manifest=manifest,
        manifest_path=manifest_path,
        daily_values_path=paths["values"],
        daily_positions_path=paths["positions"],
        rebalance_events_path=paths["events"],
        performance_summary_path=paths["summary"],
        idempotent_reuse=reused,
    )


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware UTC.")
    if value.utcoffset() != timedelta(0):
        raise ValueError("Timestamp must use UTC.")
