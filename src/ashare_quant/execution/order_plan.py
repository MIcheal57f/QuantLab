"""Plan T+1 order intents from one verified target portfolio and account snapshot."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.data.research_sample import BoundResearchSample, load_bound_research_sample
from ashare_quant.portfolio.target_portfolio import (
    BoundTargetPortfolio,
    load_bound_target_portfolio,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_ORDER_COLUMNS = (
    "order_plan_id",
    "signal_date",
    "execution_date",
    "sequence",
    "listing_id",
    "symbol",
    "side",
    "current_quantity",
    "target_quantity",
    "order_quantity",
    "sellable_quantity",
    "reference_close",
    "estimated_notional_fen",
    "status",
    "reason",
)


class OrderPlanError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class OrderSide(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderIntentStatus(StrEnum):
    PLANNED = "PLANNED"
    REJECTED = "REJECTED"


class PositionSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    listing_id: str = Field(min_length=3, max_length=128)
    quantity: NonNegativeInt
    sellable_quantity: NonNegativeInt

    @model_validator(mode="after")
    def validate_quantities(self) -> Self:
        if self.sellable_quantity > self.quantity:
            raise ValueError("sellable_quantity cannot exceed quantity.")
        return self


class AccountSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account_id: str = Field(pattern=_SAFE_ID)
    as_of_date: date
    cash_fen: NonNegativeInt
    positions: tuple[PositionSnapshot, ...] = ()

    @model_validator(mode="after")
    def validate_positions(self) -> Self:
        identifiers = [position.listing_id for position in self.positions]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("positions must use unique listing_id values.")
        return self


class OrderPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    order_plan_id: str = Field(pattern=_SAFE_ID)
    parent_target_portfolio_id: str = Field(pattern=_SAFE_ID)
    rebalance_date: date
    account: AccountSnapshot
    lot_size: PositiveInt = 100
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.account.as_of_date > self.rebalance_date:
            raise ValueError("account snapshot cannot be later than rebalance_date.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class ParentTargetPortfolioReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_portfolio_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    target_positions_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ParentMarketSampleReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sample_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    market_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class OrderPlanMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_positions: PositiveInt
    current_positions: NonNegativeInt
    planned_orders: NonNegativeInt
    rejected_orders: NonNegativeInt
    buy_orders: NonNegativeInt
    sell_orders: NonNegativeInt
    account_cash_fen: NonNegativeInt
    holdings_market_value_fen: NonNegativeInt
    total_equity_fen: PositiveInt
    estimated_buy_notional_fen: NonNegativeInt
    estimated_sell_notional_fen: NonNegativeInt
    projected_cash_before_costs_fen: NonNegativeInt
    signal_date: date
    execution_date: date


class OrderPlanManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    order_plan_schema_version: str = "1"
    created_at: datetime
    request: OrderPlanRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_target_portfolio: ParentTargetPortfolioReference
    parent_market_sample: ParentMarketSampleReference
    sizing_method: str = "SIGNAL_CLOSE_FLOOR_TO_LOT"
    execution_timing: str = "NEXT_COMMON_TRADING_SESSION"
    order_intents_file: FileManifest
    metrics: OrderPlanMetrics

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_utc(self.created_at)
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class OrderPlanResult:
    manifest: OrderPlanManifest
    manifest_path: Path
    order_intents_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundOrderPlan:
    manifest: OrderPlanManifest
    manifest_path: Path
    order_intents: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _ComputedOrderPlan:
    orders: pd.DataFrame
    metrics: OrderPlanMetrics


class OrderPlanBuilder:
    def __init__(
        self,
        *,
        target_root: Path,
        sample_root: Path,
        universe_data_root: Path,
        market_data_root: Path,
        output_root: Path,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.target_root = target_root.resolve()
        self.sample_root = sample_root.resolve()
        self.universe_data_root = universe_data_root.resolve()
        self.market_data_root = market_data_root.resolve()
        self.output_root = output_root.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def build(self, request: OrderPlanRequest) -> OrderPlanResult:
        target = load_bound_target_portfolio(
            target_root=self.target_root,
            target_portfolio_id=request.parent_target_portfolio_id,
        )
        target_rows = target.target_positions.loc[
            target.target_positions["rebalance_date"] == request.rebalance_date
        ].copy()
        if target_rows.empty:
            raise OrderPlanError(
                "TARGET_REBALANCE_DATE_NOT_FOUND",
                f"No target positions exist for {request.rebalance_date}.",
            )
        score_rows = target.composite_scores.loc[
            target.composite_scores["factor_date"] == request.rebalance_date
        ]
        sample_ids = tuple(sorted(score_rows["sample_id"].unique()))
        if len(sample_ids) != 1:
            raise OrderPlanError(
                "TARGET_SAMPLE_ID_MISMATCH", f"Expected one sample_id, observed {sample_ids}."
            )
        sample = load_bound_research_sample(
            sample_root=self.sample_root,
            sample_id=sample_ids[0],
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
        )
        prices = _signal_prices(sample=sample, signal_date=request.rebalance_date)
        execution_date = _next_common_session(sample=sample, signal_date=request.rebalance_date)
        computed = _compute_order_plan(
            request=request,
            target_positions=target_rows,
            prices=prices,
            execution_date=execution_date,
        )
        target_parent = _target_reference(target)
        sample_parent = _sample_reference(sample)
        artifact_dir = self.output_root / "order_plans" / request.order_plan_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                manifest_path=manifest_path,
                request=request,
                target_parent=target_parent,
                sample_parent=sample_parent,
            )
        if artifact_dir.exists():
            raise OrderPlanError(
                "PARTIAL_ORDER_PLAN_EXISTS",
                f"Order plan directory exists without manifest: {artifact_dir}",
            )
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="order-plan-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.order_plan_id
            staged.mkdir()
            orders_path = staged / "order_intents.parquet"
            computed.orders.to_parquet(orders_path, engine="pyarrow", index=False)
            observed = pd.read_parquet(orders_path, engine="pyarrow")
            _validate_orders(
                observed, expected_rows=len(computed.orders), lot_size=request.lot_size
            )
            if not observed.equals(computed.orders):
                raise OrderPlanError(
                    "ORDER_PLAN_ROUND_TRIP_FAILED", "Orders changed during round trip."
                )
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)
        orders_path = artifact_dir / "order_intents.parquet"
        manifest = OrderPlanManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_target_portfolio=target_parent,
            parent_market_sample=sample_parent,
            order_intents_file=build_file_manifest(
                root=self.output_root,
                file_path=orders_path,
                row_count=len(computed.orders),
                schema_version="1",
                min_date=request.rebalance_date,
                max_date=execution_date,
            ),
            metrics=computed.metrics,
        )
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return OrderPlanResult(manifest, manifest_path, orders_path, False)

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: OrderPlanRequest,
        target_parent: ParentTargetPortfolioReference,
        sample_parent: ParentMarketSampleReference,
    ) -> OrderPlanResult:
        manifest = read_order_plan_manifest(manifest_path)
        if (
            manifest.request != request
            or manifest.parent_target_portfolio != target_parent
            or manifest.parent_market_sample != sample_parent
        ):
            raise OrderPlanError(
                "ORDER_PLAN_ID_CONFLICT", "order_plan_id already belongs to different inputs."
            )
        _verify_file(self.output_root, manifest.order_intents_file)
        orders_path = self.output_root / manifest.order_intents_file.relative_path
        _validate_orders(
            pd.read_parquet(orders_path, engine="pyarrow"),
            expected_rows=manifest.order_intents_file.row_count,
            lot_size=request.lot_size,
        )
        return OrderPlanResult(manifest, manifest_path, orders_path, True)


def read_order_plan_manifest(source: Path) -> OrderPlanManifest:
    return OrderPlanManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_order_plan(*, order_root: Path, order_plan_id: str) -> BoundOrderPlan:
    root = order_root.resolve()
    manifest_path = root / "order_plans" / order_plan_id / "manifest.json"
    if not manifest_path.is_file():
        raise OrderPlanError(
            "ORDER_PLAN_MANIFEST_NOT_FOUND", f"Order plan manifest does not exist: {manifest_path}"
        )
    manifest = read_order_plan_manifest(manifest_path)
    if manifest.request.order_plan_id != order_plan_id:
        raise OrderPlanError(
            "ORDER_PLAN_ID_MISMATCH",
            f"Manifest contains {manifest.request.order_plan_id}, expected {order_plan_id}.",
        )
    _verify_file(root, manifest.order_intents_file)
    path = root / manifest.order_intents_file.relative_path
    orders = pd.read_parquet(path, engine="pyarrow")
    _validate_orders(
        orders,
        expected_rows=manifest.order_intents_file.row_count,
        lot_size=manifest.request.lot_size,
    )
    return BoundOrderPlan(manifest=manifest, manifest_path=manifest_path, order_intents=orders)


def _compute_order_plan(
    *,
    request: OrderPlanRequest,
    target_positions: pd.DataFrame,
    prices: pd.DataFrame,
    execution_date: date,
) -> _ComputedOrderPlan:
    price_map = prices.set_index("listing_id")
    targets = target_positions.set_index("listing_id")
    current = {position.listing_id: position for position in request.account.positions}
    all_ids = sorted(set(targets.index).union(current))
    missing = [listing_id for listing_id in all_ids if listing_id not in price_map.index]
    if missing:
        raise OrderPlanError("MISSING_SIGNAL_PRICE", f"Missing signal-date close for {missing}.")
    holdings_value = sum(
        _price_fen(price_map.loc[listing_id, "close"]) * position.quantity
        for listing_id, position in current.items()
    )
    equity = request.account.cash_fen + holdings_value
    if equity <= 0:
        raise OrderPlanError("NON_POSITIVE_ACCOUNT_EQUITY", "Account equity must be positive.")
    rows: list[dict[str, object]] = []
    for listing_id in all_ids:
        price = float(price_map.loc[listing_id, "close"])
        price_fen = _price_fen(price)
        position = current.get(
            listing_id,
            PositionSnapshot(listing_id=listing_id, quantity=0, sellable_quantity=0),
        )
        if listing_id in targets.index:
            weight = Decimal(str(float(targets.loc[listing_id, "target_weight"])))
            target_value = int((Decimal(equity) * weight).to_integral_value(rounding=ROUND_FLOOR))
            lot_notional = price_fen * request.lot_size
            target_quantity = (target_value // lot_notional) * request.lot_size
            symbol = str(targets.loc[listing_id, "symbol"])
            rank = int(targets.loc[listing_id, "score_rank"])
        else:
            target_quantity = 0
            symbol = str(price_map.loc[listing_id, "symbol"])
            rank = 0
        delta = target_quantity - position.quantity
        if delta == 0:
            continue
        side = OrderSide.BUY if delta > 0 else OrderSide.SELL
        quantity = abs(delta)
        status = OrderIntentStatus.PLANNED
        reason: str | None = None
        if side == OrderSide.SELL and quantity > position.sellable_quantity:
            status = OrderIntentStatus.REJECTED
            reason = "INSUFFICIENT_SELLABLE_QUANTITY"
        rows.append(
            {
                "order_plan_id": request.order_plan_id,
                "signal_date": request.rebalance_date,
                "execution_date": execution_date,
                "_side_order": 0 if side == OrderSide.SELL else 1,
                "_rank": rank,
                "listing_id": listing_id,
                "symbol": symbol,
                "side": side,
                "current_quantity": position.quantity,
                "target_quantity": target_quantity,
                "order_quantity": quantity,
                "sellable_quantity": position.sellable_quantity,
                "reference_close": price,
                "estimated_notional_fen": price_fen * quantity,
                "status": status,
                "reason": reason,
            }
        )
    if not rows:
        raise OrderPlanError("NO_ORDER_INTENTS", "Current holdings already match the target.")
    orders = (
        pd.DataFrame(rows)
        .sort_values(["_side_order", "_rank", "listing_id"], kind="stable")
        .reset_index(drop=True)
    )
    orders["sequence"] = np.arange(1, len(orders) + 1, dtype=np.int64)
    orders = orders.loc[:, _ORDER_COLUMNS]
    _validate_orders(orders, expected_rows=len(orders), lot_size=request.lot_size)
    planned = orders["status"] == OrderIntentStatus.PLANNED
    buys = planned & (orders["side"] == OrderSide.BUY)
    sells = planned & (orders["side"] == OrderSide.SELL)
    buy_notional = int(orders.loc[buys, "estimated_notional_fen"].sum())
    sell_notional = int(orders.loc[sells, "estimated_notional_fen"].sum())
    projected_cash = request.account.cash_fen + sell_notional - buy_notional
    if projected_cash < 0:
        raise OrderPlanError(
            "ESTIMATED_CASH_DEFICIT", "Planned buys exceed cash plus planned sell proceeds."
        )
    metrics = OrderPlanMetrics(
        target_positions=len(target_positions),
        current_positions=len(request.account.positions),
        planned_orders=int(planned.sum()),
        rejected_orders=int((~planned).sum()),
        buy_orders=int(buys.sum()),
        sell_orders=int(sells.sum()),
        account_cash_fen=request.account.cash_fen,
        holdings_market_value_fen=holdings_value,
        total_equity_fen=equity,
        estimated_buy_notional_fen=buy_notional,
        estimated_sell_notional_fen=sell_notional,
        projected_cash_before_costs_fen=projected_cash,
        signal_date=request.rebalance_date,
        execution_date=execution_date,
    )
    return _ComputedOrderPlan(orders=orders, metrics=metrics)


def _signal_prices(*, sample: BoundResearchSample, signal_date: date) -> pd.DataFrame:
    bars = sample.market_version.frames["bars_daily"]
    instruments = sample.selected_instruments.loc[:, ["listing_id", "symbol"]]
    prices = bars.loc[bars["trading_date"] == signal_date, ["listing_id", "close"]].merge(
        instruments, how="inner", on="listing_id", validate="one_to_one"
    )
    if prices.empty or prices["close"].isna().any():
        raise OrderPlanError("MISSING_SIGNAL_PRICE", "Signal-date closes are incomplete.")
    return prices


def _next_common_session(*, sample: BoundResearchSample, signal_date: date) -> date:
    exchanges = tuple(sorted(set(sample.selected_instruments["exchange"])))
    calendar = sample.market_version.frames["trading_calendar"]
    pivot = calendar.loc[calendar["exchange"].isin(exchanges)].pivot(
        index="calendar_date", columns="exchange", values="is_open"
    )
    candidates = [
        trading_date
        for trading_date, row in pivot.sort_index().iterrows()
        if trading_date > signal_date and row.notna().all() and bool(row.all())
    ]
    if not candidates:
        raise OrderPlanError(
            "NEXT_EXECUTION_SESSION_NOT_FOUND", "No common trading session follows signal_date."
        )
    return candidates[0]


def _target_reference(target: BoundTargetPortfolio) -> ParentTargetPortfolioReference:
    manifest = target.manifest
    return ParentTargetPortfolioReference(
        target_portfolio_id=manifest.request.target_portfolio_id,
        manifest_sha256=_sha256_file(target.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        target_positions_sha256=manifest.target_positions_file.sha256,
    )


def _sample_reference(sample: BoundResearchSample) -> ParentMarketSampleReference:
    manifest = sample.manifest
    return ParentMarketSampleReference(
        sample_id=manifest.request.sample_id,
        manifest_sha256=_sha256_file(sample.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        market_manifest_content_hash=manifest.market_version.manifest_content_hash,
    )


def _validate_orders(frame: pd.DataFrame, *, expected_rows: int, lot_size: int) -> None:
    if tuple(frame.columns) != _ORDER_COLUMNS or len(frame) != expected_rows or frame.empty:
        raise OrderPlanError("INVALID_ORDER_PLAN_OUTPUT", "Order intent rows are invalid.")
    if frame.duplicated(["order_plan_id", "listing_id"]).any():
        raise OrderPlanError(
            "DUPLICATE_ORDER_INTENT", "One plan can contain one intent per listing."
        )
    if not (frame["order_quantity"] > 0).all():
        raise OrderPlanError("NON_POSITIVE_ORDER_QUANTITY", "Order quantities must be positive.")
    if not frame["order_quantity"].mod(lot_size).eq(0).all():
        raise OrderPlanError("ORDER_NOT_ROUND_LOT", "Order quantities must be whole lots.")
    rejected = frame["status"] == OrderIntentStatus.REJECTED
    if frame.loc[rejected, "reason"].isna().any() or frame.loc[~rejected, "reason"].notna().any():
        raise OrderPlanError("INVALID_ORDER_REASON", "Rejected orders require one reason only.")


def _price_fen(price: object) -> int:
    value = Decimal(str(price)) * Decimal(100)
    result = int(value.to_integral_value(rounding=ROUND_HALF_UP))
    if result <= 0:
        raise OrderPlanError("NON_POSITIVE_SIGNAL_PRICE", "Reference prices must be positive.")
    return result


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
        raise OrderPlanError(
            "ORDER_PLAN_FILE_MISSING", f"Cannot verify {entry.relative_path}."
        ) from exc
    if actual != entry:
        raise OrderPlanError(
            "ORDER_PLAN_FILE_CHANGED", f"Order plan file changed: {entry.relative_path}"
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
