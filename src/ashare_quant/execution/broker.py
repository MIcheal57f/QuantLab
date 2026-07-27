"""Simulate immutable T+1 A-share order outcomes without mutating an account."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.data.research_sample import load_bound_research_sample
from ashare_quant.execution.order_plan import (
    BoundOrderPlan,
    OrderIntentStatus,
    OrderSide,
    load_bound_order_plan,
)
from ashare_quant.execution.pretrade_risk import (
    BoundPreTradeRisk,
    load_bound_pretrade_risk,
)
from ashare_quant.execution.price_limits import BoundPriceLimits, load_bound_price_limits

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_OUTCOME_COLUMNS = (
    "broker_run_id",
    "order_plan_id",
    "execution_date",
    "sequence",
    "listing_id",
    "symbol",
    "side",
    "order_quantity",
    "status",
    "reason",
    "market_open",
    "observed_high",
    "observed_low",
    "limit_up",
    "limit_down",
    "slippage_bps",
    "fill_price",
    "gross_notional_fen",
    "commission_fen",
    "stamp_tax_fen",
    "total_fees_fen",
    "cash_delta_fen",
)


class BrokerSimulationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class ExecutionStatus(StrEnum):
    FILLED = "FILLED"
    REJECTED = "REJECTED"
    SKIPPED = "SKIPPED"


class BrokerSimulationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    broker_run_id: str = Field(pattern=_SAFE_ID)
    parent_order_plan_id: str = Field(pattern=_SAFE_ID)
    parent_pretrade_risk_id: str | None = Field(default=None, pattern=_SAFE_ID)
    parent_price_limit_id: str = Field(pattern=_SAFE_ID)
    slippage_bps: NonNegativeInt = Field(default=5, le=10_000)
    commission_bps: NonNegativeInt = Field(default=3, le=10_000)
    minimum_commission_fen: NonNegativeInt = 500
    sell_stamp_tax_bps: NonNegativeInt = Field(default=5, le=10_000)
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        if self.parent_pretrade_risk_id is None:
            payload.pop("parent_pretrade_risk_id")
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class ParentOrderPlanReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    order_plan_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    order_intents_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sample_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ParentPriceLimitReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    price_limit_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    price_limits_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sample_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ParentPreTradeRiskReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    pretrade_risk_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    broker_orders_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    order_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class BrokerSimulationMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    input_orders: PositiveInt
    filled_orders: NonNegativeInt
    rejected_orders: NonNegativeInt
    skipped_orders: NonNegativeInt
    filled_buy_orders: NonNegativeInt
    filled_sell_orders: NonNegativeInt
    filled_quantity: NonNegativeInt
    gross_buy_notional_fen: NonNegativeInt
    gross_sell_notional_fen: NonNegativeInt
    commission_fen: NonNegativeInt
    stamp_tax_fen: NonNegativeInt
    total_fees_fen: NonNegativeInt
    initial_cash_fen: NonNegativeInt
    provisional_cash_after_fills_fen: NonNegativeInt
    execution_date: date


class BrokerSimulationManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    broker_simulation_schema_version: str = "1"
    created_at: datetime
    request: BrokerSimulationRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_order_plan: ParentOrderPlanReference
    parent_pretrade_risk: ParentPreTradeRiskReference | None = None
    parent_price_limits: ParentPriceLimitReference
    order_input_method: str = "DIRECT_ORDER_PLAN"
    execution_model: str = "T1_OPEN_ADVERSE_SLIPPAGE_FULL_FILL_OR_REJECT"
    account_mutation: bool = False
    execution_outcomes_file: FileManifest
    metrics: BrokerSimulationMetrics

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_utc(self.created_at)
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
        if (
            self.parent_order_plan.sample_manifest_content_hash
            != self.parent_price_limits.sample_manifest_content_hash
        ):
            raise ValueError("Broker parents must bind the same research sample.")
        if (self.parent_pretrade_risk is None) != (self.request.parent_pretrade_risk_id is None):
            raise ValueError("Pre-trade risk reference must match the request.")
        if (
            self.parent_pretrade_risk is not None
            and self.parent_pretrade_risk.pretrade_risk_id != self.request.parent_pretrade_risk_id
        ):
            raise ValueError("Pre-trade risk reference does not match the requested ID.")
        expected_input_method = (
            "PRETRADE_RISK_APPROVED_BATCH"
            if self.parent_pretrade_risk is not None
            else "DIRECT_ORDER_PLAN"
        )
        if self.order_input_method != expected_input_method:
            raise ValueError("Broker order input method does not match its risk parent.")
        return self

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        if self.parent_pretrade_risk is None:
            payload["request"].pop("parent_pretrade_risk_id")
            payload.pop("parent_pretrade_risk")
            payload.pop("order_input_method")
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class BrokerSimulationResult:
    manifest: BrokerSimulationManifest
    manifest_path: Path
    execution_outcomes_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundBrokerSimulation:
    manifest: BrokerSimulationManifest
    manifest_path: Path
    execution_outcomes: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _ComputedBrokerSimulation:
    outcomes: pd.DataFrame
    metrics: BrokerSimulationMetrics


class BrokerSimulator:
    def __init__(
        self,
        *,
        order_root: Path,
        price_limit_root: Path,
        sample_root: Path,
        universe_data_root: Path,
        market_data_root: Path,
        output_root: Path,
        risk_root: Path | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.order_root = order_root.resolve()
        self.price_limit_root = price_limit_root.resolve()
        self.sample_root = sample_root.resolve()
        self.universe_data_root = universe_data_root.resolve()
        self.market_data_root = market_data_root.resolve()
        self.output_root = output_root.resolve()
        self.risk_root = (risk_root or order_root).resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def simulate(self, request: BrokerSimulationRequest) -> BrokerSimulationResult:
        order_plan = load_bound_order_plan(
            order_root=self.order_root, order_plan_id=request.parent_order_plan_id
        )
        price_limits = load_bound_price_limits(
            price_limit_root=self.price_limit_root,
            price_limit_id=request.parent_price_limit_id,
        )
        order_parent = _order_reference(order_plan)
        pretrade_risk = self._load_pretrade_risk(request=request, order_parent=order_parent)
        risk_parent = _pretrade_risk_reference(pretrade_risk) if pretrade_risk is not None else None
        limit_parent = _price_limit_reference(price_limits)
        if order_parent.sample_manifest_content_hash != limit_parent.sample_manifest_content_hash:
            raise BrokerSimulationError(
                "BROKER_PARENT_SAMPLE_MISMATCH",
                "Order plan and price limits must bind the same research sample.",
            )
        sample = load_bound_research_sample(
            sample_root=self.sample_root,
            sample_id=order_plan.manifest.parent_market_sample.sample_id,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
        )
        if sample.manifest.content_hash() != order_parent.sample_manifest_content_hash:
            raise BrokerSimulationError(
                "BROKER_SAMPLE_CHANGED", "Loaded research sample differs from the order parent."
            )
        execution_date = order_plan.manifest.metrics.execution_date
        frames = sample.market_version.frames
        computed = _simulate_orders(
            request=request,
            order_plan=order_plan,
            orders=(
                pretrade_risk.broker_orders
                if pretrade_risk is not None
                else order_plan.order_intents
            ),
            price_limits=price_limits,
            bars=frames["bars_daily"],
            daily_status=frames["daily_status"],
            execution_date=execution_date,
        )
        artifact_dir = self.output_root / "broker_simulations" / request.broker_run_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                manifest_path=manifest_path,
                request=request,
                order_parent=order_parent,
                risk_parent=risk_parent,
                limit_parent=limit_parent,
            )
        if artifact_dir.exists():
            raise BrokerSimulationError(
                "PARTIAL_BROKER_SIMULATION_EXISTS",
                f"Broker directory exists without a manifest: {artifact_dir}",
            )
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="broker-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.broker_run_id
            staged.mkdir()
            outcomes_path = staged / "execution_outcomes.parquet"
            computed.outcomes.to_parquet(outcomes_path, engine="pyarrow", index=False)
            observed = pd.read_parquet(outcomes_path, engine="pyarrow")
            _validate_outcomes(observed, expected_rows=len(computed.outcomes))
            if not observed.equals(computed.outcomes):
                raise BrokerSimulationError(
                    "BROKER_ROUND_TRIP_FAILED", "Execution outcomes changed during round trip."
                )
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)
        outcomes_path = artifact_dir / "execution_outcomes.parquet"
        manifest = BrokerSimulationManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_order_plan=order_parent,
            parent_pretrade_risk=risk_parent,
            parent_price_limits=limit_parent,
            order_input_method=(
                "PRETRADE_RISK_APPROVED_BATCH" if risk_parent is not None else "DIRECT_ORDER_PLAN"
            ),
            execution_outcomes_file=build_file_manifest(
                root=self.output_root,
                file_path=outcomes_path,
                row_count=len(computed.outcomes),
                schema_version="1",
                min_date=execution_date,
                max_date=execution_date,
            ),
            metrics=computed.metrics,
        )
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return BrokerSimulationResult(manifest, manifest_path, outcomes_path, False)

    def _load_pretrade_risk(
        self,
        *,
        request: BrokerSimulationRequest,
        order_parent: ParentOrderPlanReference,
    ) -> BoundPreTradeRisk | None:
        if request.parent_pretrade_risk_id is None:
            return None
        risk = load_bound_pretrade_risk(
            risk_root=self.risk_root,
            pretrade_risk_id=request.parent_pretrade_risk_id,
        )
        if risk.manifest.parent_order_plan.manifest_content_hash != (
            order_parent.manifest_content_hash
        ):
            raise BrokerSimulationError(
                "BROKER_RISK_ORDER_MISMATCH",
                "Pre-trade risk and Broker must bind the same order plan.",
            )
        policy = risk.manifest.request.policy
        assumptions = (
            (request.slippage_bps, policy.slippage_bps),
            (request.commission_bps, policy.commission_bps),
            (request.minimum_commission_fen, policy.minimum_commission_fen),
            (request.sell_stamp_tax_bps, policy.sell_stamp_tax_bps),
        )
        if any(actual != approved for actual, approved in assumptions):
            raise BrokerSimulationError(
                "BROKER_RISK_COST_ASSUMPTION_MISMATCH",
                "Broker costs must match the pre-trade risk assumptions.",
            )
        return risk

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: BrokerSimulationRequest,
        order_parent: ParentOrderPlanReference,
        risk_parent: ParentPreTradeRiskReference | None,
        limit_parent: ParentPriceLimitReference,
    ) -> BrokerSimulationResult:
        manifest = read_broker_simulation_manifest(manifest_path)
        if (
            manifest.request != request
            or manifest.parent_order_plan != order_parent
            or manifest.parent_pretrade_risk != risk_parent
            or manifest.parent_price_limits != limit_parent
        ):
            raise BrokerSimulationError(
                "BROKER_RUN_ID_CONFLICT", "broker_run_id already belongs to different inputs."
            )
        path = self.output_root / manifest.execution_outcomes_file.relative_path
        _verify_file(self.output_root, manifest.execution_outcomes_file)
        _validate_outcomes(
            pd.read_parquet(path, engine="pyarrow"),
            expected_rows=manifest.execution_outcomes_file.row_count,
        )
        return BrokerSimulationResult(manifest, manifest_path, path, True)


def read_broker_simulation_manifest(source: Path) -> BrokerSimulationManifest:
    return BrokerSimulationManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_broker_simulation(*, broker_root: Path, broker_run_id: str) -> BoundBrokerSimulation:
    root = broker_root.resolve()
    manifest_path = root / "broker_simulations" / broker_run_id / "manifest.json"
    if not manifest_path.is_file():
        raise BrokerSimulationError(
            "BROKER_MANIFEST_NOT_FOUND", f"Broker manifest does not exist: {manifest_path}"
        )
    manifest = read_broker_simulation_manifest(manifest_path)
    if manifest.request.broker_run_id != broker_run_id:
        raise BrokerSimulationError(
            "BROKER_RUN_ID_MISMATCH",
            f"Manifest contains {manifest.request.broker_run_id}, expected {broker_run_id}.",
        )
    _verify_file(root, manifest.execution_outcomes_file)
    path = root / manifest.execution_outcomes_file.relative_path
    frame = pd.read_parquet(path, engine="pyarrow")
    _validate_outcomes(frame, expected_rows=manifest.execution_outcomes_file.row_count)
    return BoundBrokerSimulation(manifest, manifest_path, frame)


def _simulate_orders(
    *,
    request: BrokerSimulationRequest,
    order_plan: BoundOrderPlan,
    orders: pd.DataFrame | None = None,
    price_limits: BoundPriceLimits,
    bars: pd.DataFrame,
    daily_status: pd.DataFrame,
    execution_date: date,
) -> _ComputedBrokerSimulation:
    orders = (orders if orders is not None else order_plan.order_intents).sort_values(
        "sequence", kind="stable"
    )
    status_rows = daily_status.loc[daily_status["trading_date"] == execution_date].copy()
    bar_rows = bars.loc[bars["trading_date"] == execution_date].copy()
    limit_rows = price_limits.price_limits.loc[
        price_limits.price_limits["trading_date"] == execution_date
    ].copy()
    _require_unique(status_rows, "daily_status")
    _require_unique(bar_rows, "bars_daily")
    _require_unique(limit_rows, "price_limits")
    status_map = status_rows.set_index("listing_id")
    bar_map = bar_rows.set_index("listing_id")
    limit_map = limit_rows.set_index("listing_id")
    working_cash = order_plan.manifest.request.account.cash_fen
    rows: list[dict[str, object]] = []
    for order in orders.itertuples(index=False):
        outcome = _base_outcome(request=request, order=order)
        if order.status != OrderIntentStatus.PLANNED:
            rows.append(_not_filled(outcome, ExecutionStatus.SKIPPED, f"UPSTREAM_{order.reason}"))
            continue
        listing_id = order.listing_id
        if listing_id not in status_map.index:
            rows.append(_not_filled(outcome, ExecutionStatus.REJECTED, "MISSING_DAILY_STATUS"))
            continue
        if bool(status_map.loc[listing_id, "is_suspended"]):
            rows.append(_not_filled(outcome, ExecutionStatus.REJECTED, "SUSPENDED"))
            continue
        if listing_id not in bar_map.index:
            rows.append(_not_filled(outcome, ExecutionStatus.REJECTED, "MISSING_EXECUTION_BAR"))
            continue
        bar = bar_map.loc[listing_id]
        outcome.update(
            {
                "market_open": float(bar["open"]),
                "observed_high": float(bar["high"]),
                "observed_low": float(bar["low"]),
            }
        )
        if listing_id not in limit_map.index:
            rows.append(_not_filled(outcome, ExecutionStatus.REJECTED, "PRICE_LIMIT_UNAVAILABLE"))
            continue
        limit = limit_map.loc[listing_id]
        if limit["status"] != "SUPPORTED":
            rows.append(_not_filled(outcome, ExecutionStatus.REJECTED, "PRICE_LIMIT_UNAVAILABLE"))
            continue
        outcome.update(
            {"limit_up": float(limit["limit_up"]), "limit_down": float(limit["limit_down"])}
        )
        market_open = Decimal(str(bar["open"]))
        limit_up = Decimal(str(limit["limit_up"]))
        limit_down = Decimal(str(limit["limit_down"]))
        if order.side == OrderSide.BUY and market_open >= limit_up:
            rows.append(_not_filled(outcome, ExecutionStatus.REJECTED, "LIMIT_UP_BUY_BLOCKED"))
            continue
        if order.side == OrderSide.SELL and market_open <= limit_down:
            rows.append(_not_filled(outcome, ExecutionStatus.REJECTED, "LIMIT_DOWN_SELL_BLOCKED"))
            continue
        fill_price = _fill_price(
            side=OrderSide(order.side),
            market_open=market_open,
            high=Decimal(str(bar["high"])),
            low=Decimal(str(bar["low"])),
            limit_up=limit_up,
            limit_down=limit_down,
            price_tick=Decimal(str(limit["price_tick"])),
            slippage_bps=request.slippage_bps,
        )
        fill_price_fen = _price_fen(fill_price)
        gross = fill_price_fen * int(order.order_quantity)
        commission = max(_rate_fen(gross, request.commission_bps), request.minimum_commission_fen)
        stamp_tax = (
            _rate_fen(gross, request.sell_stamp_tax_bps) if order.side == OrderSide.SELL else 0
        )
        total_fees = commission + stamp_tax
        cash_delta = gross - total_fees if order.side == OrderSide.SELL else -(gross + total_fees)
        if order.side == OrderSide.BUY and working_cash + cash_delta < 0:
            rows.append(
                _not_filled(outcome, ExecutionStatus.REJECTED, "INSUFFICIENT_CASH_AFTER_COSTS")
            )
            continue
        working_cash += cash_delta
        outcome.update(
            {
                "status": ExecutionStatus.FILLED,
                "reason": None,
                "fill_price": float(fill_price),
                "gross_notional_fen": gross,
                "commission_fen": commission,
                "stamp_tax_fen": stamp_tax,
                "total_fees_fen": total_fees,
                "cash_delta_fen": cash_delta,
            }
        )
        rows.append(outcome)
    outcomes = pd.DataFrame(rows, columns=_OUTCOME_COLUMNS)
    _validate_outcomes(outcomes, expected_rows=len(orders))
    filled = outcomes["status"] == ExecutionStatus.FILLED
    buys = filled & outcomes["side"].eq(OrderSide.BUY)
    sells = filled & outcomes["side"].eq(OrderSide.SELL)
    metrics = BrokerSimulationMetrics(
        input_orders=len(outcomes),
        filled_orders=int(filled.sum()),
        rejected_orders=int(outcomes["status"].eq(ExecutionStatus.REJECTED).sum()),
        skipped_orders=int(outcomes["status"].eq(ExecutionStatus.SKIPPED).sum()),
        filled_buy_orders=int(buys.sum()),
        filled_sell_orders=int(sells.sum()),
        filled_quantity=int(outcomes.loc[filled, "order_quantity"].sum()),
        gross_buy_notional_fen=int(outcomes.loc[buys, "gross_notional_fen"].sum()),
        gross_sell_notional_fen=int(outcomes.loc[sells, "gross_notional_fen"].sum()),
        commission_fen=int(outcomes.loc[filled, "commission_fen"].sum()),
        stamp_tax_fen=int(outcomes.loc[filled, "stamp_tax_fen"].sum()),
        total_fees_fen=int(outcomes.loc[filled, "total_fees_fen"].sum()),
        initial_cash_fen=order_plan.manifest.request.account.cash_fen,
        provisional_cash_after_fills_fen=working_cash,
        execution_date=execution_date,
    )
    return _ComputedBrokerSimulation(outcomes=outcomes, metrics=metrics)


def _base_outcome(*, request: BrokerSimulationRequest, order: object) -> dict[str, object]:
    return {
        "broker_run_id": request.broker_run_id,
        "order_plan_id": order.order_plan_id,
        "execution_date": order.execution_date,
        "sequence": int(order.sequence),
        "listing_id": order.listing_id,
        "symbol": order.symbol,
        "side": order.side,
        "order_quantity": int(order.order_quantity),
        "status": None,
        "reason": None,
        "market_open": None,
        "observed_high": None,
        "observed_low": None,
        "limit_up": None,
        "limit_down": None,
        "slippage_bps": request.slippage_bps,
        "fill_price": None,
        "gross_notional_fen": 0,
        "commission_fen": 0,
        "stamp_tax_fen": 0,
        "total_fees_fen": 0,
        "cash_delta_fen": 0,
    }


def _not_filled(
    outcome: dict[str, object], status: ExecutionStatus, reason: str
) -> dict[str, object]:
    outcome["status"] = status
    outcome["reason"] = reason
    return outcome


def _fill_price(
    *,
    side: OrderSide,
    market_open: Decimal,
    high: Decimal,
    low: Decimal,
    limit_up: Decimal,
    limit_down: Decimal,
    price_tick: Decimal,
    slippage_bps: int,
) -> Decimal:
    slip = Decimal(slippage_bps) / Decimal(10_000)
    if side == OrderSide.BUY:
        candidate = _round_to_tick(market_open * (Decimal(1) + slip), price_tick)
        return min(candidate, high, limit_up)
    candidate = _round_to_tick(market_open * (Decimal(1) - slip), price_tick)
    return max(candidate, low, limit_down)


def _round_to_tick(value: Decimal, tick: Decimal) -> Decimal:
    return (value / tick).quantize(Decimal(1), rounding=ROUND_HALF_UP) * tick


def _price_fen(price: Decimal) -> int:
    value = int((price * Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP))
    if value <= 0:
        raise BrokerSimulationError("NON_POSITIVE_FILL_PRICE", "Fill prices must be positive.")
    return value


def _rate_fen(notional_fen: int, rate_bps: int) -> int:
    return int(
        (Decimal(notional_fen) * Decimal(rate_bps) / Decimal(10_000)).to_integral_value(
            rounding=ROUND_HALF_UP
        )
    )


def _require_unique(frame: pd.DataFrame, name: str) -> None:
    if frame.duplicated("listing_id").any():
        raise BrokerSimulationError(
            "DUPLICATE_EXECUTION_MARKET_ROW", f"{name} has duplicate execution-day rows."
        )


def _validate_outcomes(frame: pd.DataFrame, *, expected_rows: int) -> None:
    if tuple(frame.columns) != _OUTCOME_COLUMNS:
        raise BrokerSimulationError("BROKER_SCHEMA_MISMATCH", "Outcome columns are invalid.")
    if len(frame) != expected_rows or frame.empty:
        raise BrokerSimulationError("BROKER_ROW_COUNT_MISMATCH", "Outcome row count is invalid.")
    if frame.duplicated(["broker_run_id", "sequence"]).any():
        raise BrokerSimulationError("DUPLICATE_BROKER_OUTCOME", "Outcome keys must be unique.")
    filled = frame["status"] == ExecutionStatus.FILLED
    financial = ["fill_price", "gross_notional_fen", "commission_fen", "total_fees_fen"]
    if frame.loc[filled, financial].isna().any().any():
        raise BrokerSimulationError("INCOMPLETE_FILL", "Filled outcomes require financial fields.")
    if frame.loc[filled, "reason"].notna().any():
        raise BrokerSimulationError("INVALID_FILL_REASON", "Filled outcomes cannot have reasons.")
    if frame.loc[~filled, "reason"].isna().any():
        raise BrokerSimulationError("MISSING_REJECTION_REASON", "Non-fills require reasons.")
    if frame.loc[~filled, "fill_price"].notna().any():
        raise BrokerSimulationError("NON_FILL_HAS_PRICE", "Non-fills cannot have fill prices.")
    if (frame.loc[filled, "gross_notional_fen"] <= 0).any():
        raise BrokerSimulationError(
            "NON_POSITIVE_FILL_NOTIONAL", "Fill notionals must be positive."
        )
    if not frame.loc[~filled, "cash_delta_fen"].eq(0).all():
        raise BrokerSimulationError(
            "NON_FILL_CASH_DELTA", "Non-fills cannot change provisional cash."
        )


def _order_reference(order_plan: BoundOrderPlan) -> ParentOrderPlanReference:
    manifest = order_plan.manifest
    return ParentOrderPlanReference(
        order_plan_id=manifest.request.order_plan_id,
        manifest_sha256=_sha256_file(order_plan.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        order_intents_sha256=manifest.order_intents_file.sha256,
        sample_manifest_content_hash=manifest.parent_market_sample.manifest_content_hash,
    )


def _price_limit_reference(price_limits: BoundPriceLimits) -> ParentPriceLimitReference:
    manifest = price_limits.manifest
    return ParentPriceLimitReference(
        price_limit_id=manifest.request.price_limit_id,
        manifest_sha256=_sha256_file(price_limits.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        price_limits_sha256=manifest.price_limits_file.sha256,
        sample_manifest_content_hash=manifest.parent_sample.manifest_content_hash,
    )


def _pretrade_risk_reference(risk: BoundPreTradeRisk) -> ParentPreTradeRiskReference:
    manifest = risk.manifest
    return ParentPreTradeRiskReference(
        pretrade_risk_id=manifest.request.pretrade_risk_id,
        manifest_sha256=_sha256_file(risk.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        broker_orders_sha256=manifest.broker_orders_file.sha256,
        order_manifest_content_hash=manifest.parent_order_plan.manifest_content_hash,
    )


def _verify_file(root: Path, entry: FileManifest) -> None:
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
        raise BrokerSimulationError(
            "BROKER_FILE_MISSING", f"Cannot verify {entry.relative_path}."
        ) from exc
    if actual != entry:
        raise BrokerSimulationError(
            "BROKER_FILE_CHANGED", f"Broker file changed: {entry.relative_path}"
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
