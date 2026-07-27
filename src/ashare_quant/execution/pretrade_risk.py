"""Deterministic pre-trade risk approval for A-share daily order plans."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.execution.order_plan import (
    BoundOrderPlan,
    OrderIntentStatus,
    OrderSide,
    load_bound_order_plan,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_DECISION_COLUMNS = (
    "pretrade_risk_id",
    "order_plan_id",
    "execution_date",
    "sequence",
    "listing_id",
    "symbol",
    "side",
    "current_quantity",
    "target_quantity",
    "requested_quantity",
    "approved_quantity",
    "reference_close",
    "estimated_approved_notional_fen",
    "estimated_fees_fen",
    "projected_cash_after_fen",
    "projected_position_count",
    "action",
    "reason",
)
_BROKER_ORDER_COLUMNS = (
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


class PreTradeRiskError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class RiskAction(StrEnum):
    PASS = "PASS"
    SCALE = "SCALE"
    REJECT = "REJECT"


class PreTradeRiskPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    maximum_single_order_notional_fen: PositiveInt = 25_000_000
    minimum_projected_cash_weight: float = Field(default=0.02, ge=0, le=1)
    maximum_single_position_weight: float = Field(default=0.25, gt=0, le=1)
    maximum_position_count: PositiveInt = 10
    allow_scaling: bool = True
    slippage_bps: NonNegativeInt = Field(default=5, le=10_000)
    commission_bps: NonNegativeInt = Field(default=3, le=10_000)
    minimum_commission_fen: NonNegativeInt = 500
    sell_stamp_tax_bps: NonNegativeInt = Field(default=5, le=10_000)


class PreTradeRiskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    pretrade_risk_id: str = Field(pattern=_SAFE_ID)
    parent_order_plan_id: str = Field(pattern=_SAFE_ID)
    policy: PreTradeRiskPolicy = PreTradeRiskPolicy()
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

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


class PreTradeRiskMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    execution_date: date
    input_orders: PositiveInt
    passed_orders: NonNegativeInt
    scaled_orders: NonNegativeInt
    rejected_orders: NonNegativeInt
    requested_quantity: PositiveInt
    approved_quantity: NonNegativeInt
    requested_notional_fen: PositiveInt
    approved_notional_fen: NonNegativeInt
    opening_cash_fen: NonNegativeInt
    minimum_cash_fen: NonNegativeInt
    projected_cash_fen: NonNegativeInt
    projected_position_count: NonNegativeInt


class PreTradeRiskManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    pretrade_risk_schema_version: str = "1"
    created_at: datetime
    request: PreTradeRiskRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_order_plan: ParentOrderPlanReference
    sizing_method: str = "SELLS_FIRST_CONSERVATIVE_COST_FLOOR_TO_LOT"
    enforcement_method: str = "BROKER_CONSUMES_APPROVED_ORDER_BATCH"
    risk_decisions_file: FileManifest
    broker_orders_file: FileManifest
    metrics: PreTradeRiskMetrics

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_utc(self.created_at)
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
        if self.parent_order_plan.order_plan_id != self.request.parent_order_plan_id:
            raise ValueError("parent_order_plan does not match the request.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class PreTradeRiskResult:
    manifest: PreTradeRiskManifest
    manifest_path: Path
    risk_decisions_path: Path
    broker_orders_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundPreTradeRisk:
    manifest: PreTradeRiskManifest
    manifest_path: Path
    risk_decisions: pd.DataFrame
    broker_orders: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _ComputedPreTradeRisk:
    risk_decisions: pd.DataFrame
    broker_orders: pd.DataFrame
    metrics: PreTradeRiskMetrics


class PreTradeRiskBuilder:
    def __init__(
        self,
        *,
        order_root: Path,
        output_root: Path,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.order_root = order_root.resolve()
        self.output_root = output_root.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def build(self, request: PreTradeRiskRequest) -> PreTradeRiskResult:
        order_plan = load_bound_order_plan(
            order_root=self.order_root,
            order_plan_id=request.parent_order_plan_id,
        )
        parent = _order_reference(order_plan)
        artifact_dir = self.output_root / "pretrade_risk" / request.pretrade_risk_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(manifest_path=manifest_path, request=request, parent=parent)
        if artifact_dir.exists():
            raise PreTradeRiskError(
                "PARTIAL_PRETRADE_RISK_EXISTS",
                f"Risk directory exists without a manifest: {artifact_dir}",
            )
        computed = _evaluate_pretrade_risk(request=request, order_plan=order_plan)
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="pretrade-risk-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.pretrade_risk_id
            staged.mkdir()
            paths = _artifact_paths(staged)
            computed.risk_decisions.to_parquet(paths["decisions"], engine="pyarrow", index=False)
            computed.broker_orders.to_parquet(paths["orders"], engine="pyarrow", index=False)
            _verify_round_trip(paths=paths, computed=computed)
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)
        paths = _artifact_paths(artifact_dir)
        manifest = PreTradeRiskManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_order_plan=parent,
            risk_decisions_file=_file_manifest(
                root=self.output_root,
                path=paths["decisions"],
                rows=len(computed.risk_decisions),
                execution_date=computed.metrics.execution_date,
            ),
            broker_orders_file=_file_manifest(
                root=self.output_root,
                path=paths["orders"],
                rows=len(computed.broker_orders),
                execution_date=computed.metrics.execution_date,
            ),
            metrics=computed.metrics,
        )
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return _result(manifest, manifest_path, self.output_root, False)

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: PreTradeRiskRequest,
        parent: ParentOrderPlanReference,
    ) -> PreTradeRiskResult:
        bound = load_bound_pretrade_risk(
            risk_root=self.output_root,
            pretrade_risk_id=request.pretrade_risk_id,
        )
        if bound.manifest.request != request or bound.manifest.parent_order_plan != parent:
            raise PreTradeRiskError(
                "PRETRADE_RISK_ID_CONFLICT", "pretrade_risk_id belongs to other inputs."
            )
        return _result(bound.manifest, manifest_path, self.output_root, True)


def read_pretrade_risk_manifest(source: Path) -> PreTradeRiskManifest:
    return PreTradeRiskManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_pretrade_risk(*, risk_root: Path, pretrade_risk_id: str) -> BoundPreTradeRisk:
    root = risk_root.resolve()
    manifest_path = root / "pretrade_risk" / pretrade_risk_id / "manifest.json"
    if not manifest_path.is_file():
        raise PreTradeRiskError(
            "PRETRADE_RISK_MANIFEST_NOT_FOUND", f"Risk manifest does not exist: {manifest_path}"
        )
    manifest = read_pretrade_risk_manifest(manifest_path)
    if manifest.request.pretrade_risk_id != pretrade_risk_id:
        raise PreTradeRiskError("PRETRADE_RISK_ID_MISMATCH", "Risk manifest contains another ID.")
    _verify_file(root, manifest.risk_decisions_file)
    _verify_file(root, manifest.broker_orders_file)
    paths = _manifest_paths(root, manifest)
    bound = BoundPreTradeRisk(
        manifest=manifest,
        manifest_path=manifest_path,
        risk_decisions=pd.read_parquet(paths["decisions"], engine="pyarrow"),
        broker_orders=pd.read_parquet(paths["orders"], engine="pyarrow"),
    )
    _validate_computed(
        _ComputedPreTradeRisk(
            risk_decisions=bound.risk_decisions,
            broker_orders=bound.broker_orders,
            metrics=manifest.metrics,
        )
    )
    return bound


def _evaluate_pretrade_risk(
    *, request: PreTradeRiskRequest, order_plan: BoundOrderPlan
) -> _ComputedPreTradeRisk:
    policy = request.policy
    orders = order_plan.order_intents.sort_values("sequence", kind="stable").reset_index(drop=True)
    if orders.empty:
        raise PreTradeRiskError("NO_PRETRADE_ORDERS", "Order plan has no intents.")
    lot_size = order_plan.manifest.request.lot_size
    equity = order_plan.manifest.metrics.total_equity_fen
    minimum_cash = int(
        (Decimal(equity) * Decimal(str(policy.minimum_projected_cash_weight))).to_integral_value(
            rounding=ROUND_CEILING
        )
    )
    working_cash = order_plan.manifest.request.account.cash_fen
    positions = {
        position.listing_id: position.quantity
        for position in order_plan.manifest.request.account.positions
    }
    decisions: list[dict[str, object]] = []
    broker_rows: list[dict[str, object]] = []
    for order in orders.itertuples(index=False):
        requested = int(order.order_quantity)
        approved = requested
        reason = "WITHIN_LIMITS"
        reference_price_fen = _price_fen(Decimal(str(order.reference_close)))
        risk_price_fen = _risk_price_fen(
            reference_price_fen=reference_price_fen,
            side=OrderSide(order.side),
            slippage_bps=policy.slippage_bps,
        )
        if order.status != OrderIntentStatus.PLANNED:
            approved = 0
            reason = f"UPSTREAM_{order.reason}"
        else:
            constraints: list[tuple[int, str]] = []
            constraints.append(
                (
                    _quantity_for_notional(
                        policy.maximum_single_order_notional_fen,
                        risk_price_fen,
                        lot_size,
                    ),
                    "MAXIMUM_SINGLE_ORDER_NOTIONAL",
                )
            )
            current = int(positions.get(order.listing_id, 0))
            if order.side == OrderSide.SELL:
                constraints.append((int(order.sellable_quantity), "T1_SELLABLE_QUANTITY"))
            else:
                maximum_position_value = int(
                    (
                        Decimal(equity) * Decimal(str(policy.maximum_single_position_weight))
                    ).to_integral_value(rounding=ROUND_FLOOR)
                )
                maximum_target = _quantity_for_notional(
                    maximum_position_value,
                    reference_price_fen,
                    lot_size,
                )
                constraints.append(
                    (max(maximum_target - current, 0), "MAXIMUM_SINGLE_POSITION_WEIGHT")
                )
                if current == 0 and len([qty for qty in positions.values() if qty > 0]) >= (
                    policy.maximum_position_count
                ):
                    constraints.append((0, "MAXIMUM_POSITION_COUNT"))
                affordable = _affordable_buy_quantity(
                    maximum_quantity=requested,
                    lot_size=lot_size,
                    price_fen=risk_price_fen,
                    working_cash_fen=working_cash,
                    minimum_cash_fen=minimum_cash,
                    policy=policy,
                )
                constraints.append((affordable, "MINIMUM_PROJECTED_CASH"))
            approved, reason = _binding_quantity(
                requested=requested,
                constraints=constraints,
                allow_scaling=policy.allow_scaling,
                lot_size=lot_size,
            )
        notional = risk_price_fen * approved
        fees = _estimated_fees(notional_fen=notional, side=OrderSide(order.side), policy=policy)
        if approved:
            if order.side == OrderSide.SELL:
                working_cash += notional - fees
                positions[order.listing_id] = max(
                    int(positions.get(order.listing_id, 0)) - approved, 0
                )
            else:
                working_cash -= notional + fees
                positions[order.listing_id] = int(positions.get(order.listing_id, 0)) + approved
        action = (
            RiskAction.PASS
            if approved == requested
            else RiskAction.SCALE
            if approved > 0
            else RiskAction.REJECT
        )
        decisions.append(
            {
                "pretrade_risk_id": request.pretrade_risk_id,
                "order_plan_id": order.order_plan_id,
                "execution_date": order.execution_date,
                "sequence": int(order.sequence),
                "listing_id": order.listing_id,
                "symbol": order.symbol,
                "side": order.side,
                "current_quantity": int(order.current_quantity),
                "target_quantity": int(order.target_quantity),
                "requested_quantity": requested,
                "approved_quantity": approved,
                "reference_close": float(order.reference_close),
                "estimated_approved_notional_fen": notional,
                "estimated_fees_fen": fees,
                "projected_cash_after_fen": working_cash,
                "projected_position_count": len(
                    [quantity for quantity in positions.values() if quantity > 0]
                ),
                "action": action.value,
                "reason": reason,
            }
        )
        broker_row = order._asdict()
        broker_row["order_quantity"] = approved if approved > 0 else requested
        broker_row["estimated_notional_fen"] = reference_price_fen * approved
        broker_row["status"] = (
            OrderIntentStatus.PLANNED if approved > 0 else OrderIntentStatus.REJECTED
        )
        broker_row["reason"] = None if approved > 0 else f"PRETRADE_{reason}"
        broker_rows.append(broker_row)
    risk_decisions = pd.DataFrame(decisions, columns=_DECISION_COLUMNS)
    broker_orders = pd.DataFrame(broker_rows, columns=_BROKER_ORDER_COLUMNS)
    actions = risk_decisions["action"]
    metrics = PreTradeRiskMetrics(
        execution_date=order_plan.manifest.metrics.execution_date,
        input_orders=len(risk_decisions),
        passed_orders=int(actions.eq(RiskAction.PASS).sum()),
        scaled_orders=int(actions.eq(RiskAction.SCALE).sum()),
        rejected_orders=int(actions.eq(RiskAction.REJECT).sum()),
        requested_quantity=int(risk_decisions["requested_quantity"].sum()),
        approved_quantity=int(risk_decisions["approved_quantity"].sum()),
        requested_notional_fen=int(orders["estimated_notional_fen"].sum()),
        approved_notional_fen=int(risk_decisions["estimated_approved_notional_fen"].sum()),
        opening_cash_fen=order_plan.manifest.request.account.cash_fen,
        minimum_cash_fen=minimum_cash,
        projected_cash_fen=working_cash,
        projected_position_count=len([quantity for quantity in positions.values() if quantity > 0]),
    )
    computed = _ComputedPreTradeRisk(
        risk_decisions=risk_decisions,
        broker_orders=broker_orders,
        metrics=metrics,
    )
    _validate_computed(computed)
    return computed


def _binding_quantity(
    *,
    requested: int,
    constraints: list[tuple[int, str]],
    allow_scaling: bool,
    lot_size: int,
) -> tuple[int, str]:
    approved = requested
    reason = "WITHIN_LIMITS"
    for limit, candidate_reason in constraints:
        lot_limit = (max(limit, 0) // lot_size) * lot_size
        if lot_limit < approved:
            approved = lot_limit
            reason = candidate_reason
    if approved < requested and not allow_scaling:
        return 0, reason
    return approved, reason


def _affordable_buy_quantity(
    *,
    maximum_quantity: int,
    lot_size: int,
    price_fen: int,
    working_cash_fen: int,
    minimum_cash_fen: int,
    policy: PreTradeRiskPolicy,
) -> int:
    quantity = (maximum_quantity // lot_size) * lot_size
    while quantity > 0:
        notional = price_fen * quantity
        fees = _estimated_fees(notional_fen=notional, side=OrderSide.BUY, policy=policy)
        if working_cash_fen - notional - fees >= minimum_cash_fen:
            return quantity
        quantity -= lot_size
    return 0


def _estimated_fees(*, notional_fen: int, side: OrderSide, policy: PreTradeRiskPolicy) -> int:
    if notional_fen <= 0:
        return 0
    commission = max(
        _rate_fen(notional_fen, policy.commission_bps),
        policy.minimum_commission_fen,
    )
    stamp_tax = _rate_fen(notional_fen, policy.sell_stamp_tax_bps) if side is OrderSide.SELL else 0
    return commission + stamp_tax


def _risk_price_fen(*, reference_price_fen: int, side: OrderSide, slippage_bps: int) -> int:
    multiplier = (
        Decimal(1) + Decimal(slippage_bps) / Decimal(10_000)
        if side is OrderSide.BUY
        else Decimal(1) - Decimal(slippage_bps) / Decimal(10_000)
    )
    rounding = ROUND_CEILING if side is OrderSide.BUY else ROUND_FLOOR
    return int((Decimal(reference_price_fen) * multiplier).to_integral_value(rounding=rounding))


def _quantity_for_notional(notional_fen: int, price_fen: int, lot_size: int) -> int:
    return (notional_fen // (price_fen * lot_size)) * lot_size


def _price_fen(price: Decimal) -> int:
    value = int((price * Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP))
    if value <= 0:
        raise PreTradeRiskError("NON_POSITIVE_RISK_PRICE", "Risk prices must be positive.")
    return value


def _rate_fen(notional_fen: int, rate_bps: int) -> int:
    return int(
        (Decimal(notional_fen) * Decimal(rate_bps) / Decimal(10_000)).to_integral_value(
            rounding=ROUND_HALF_UP
        )
    )


def _validate_computed(computed: _ComputedPreTradeRisk) -> None:
    decisions = computed.risk_decisions
    orders = computed.broker_orders
    if tuple(decisions.columns) != _DECISION_COLUMNS:
        raise PreTradeRiskError("PRETRADE_DECISION_SCHEMA_MISMATCH", "Invalid decisions.")
    if tuple(orders.columns) != _BROKER_ORDER_COLUMNS:
        raise PreTradeRiskError("PRETRADE_ORDER_SCHEMA_MISMATCH", "Invalid Broker orders.")
    if decisions.empty or len(decisions) != len(orders):
        raise PreTradeRiskError("PRETRADE_ROW_COUNT_MISMATCH", "Risk row counts differ.")
    if decisions.duplicated(["pretrade_risk_id", "sequence"]).any():
        raise PreTradeRiskError("DUPLICATE_PRETRADE_DECISION", "Decision keys must be unique.")
    if orders.duplicated(["order_plan_id", "sequence"]).any():
        raise PreTradeRiskError("DUPLICATE_PRETRADE_ORDER", "Broker order keys must be unique.")
    if (decisions["approved_quantity"] > decisions["requested_quantity"]).any():
        raise PreTradeRiskError("PRETRADE_QUANTITY_INCREASED", "Risk cannot increase quantity.")
    rejected = decisions["action"] == RiskAction.REJECT
    if not decisions.loc[rejected, "approved_quantity"].eq(0).all():
        raise PreTradeRiskError("REJECTED_QUANTITY_NONZERO", "Rejected quantity must be zero.")
    planned = orders["status"] == OrderIntentStatus.PLANNED
    if not orders.loc[planned, "reason"].isna().all():
        raise PreTradeRiskError("APPROVED_ORDER_HAS_REASON", "Approved orders cannot have reasons.")
    if not orders.loc[~planned, "reason"].notna().all():
        raise PreTradeRiskError("REJECTED_ORDER_MISSING_REASON", "Rejected orders need reasons.")
    if computed.metrics.approved_quantity != int(decisions["approved_quantity"].sum()):
        raise PreTradeRiskError("PRETRADE_METRIC_MISMATCH", "Approved quantity does not balance.")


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


def _artifact_paths(root: Path) -> dict[str, Path]:
    return {
        "decisions": root / "risk_decisions.parquet",
        "orders": root / "broker_orders.parquet",
    }


def _manifest_paths(root: Path, manifest: PreTradeRiskManifest) -> dict[str, Path]:
    return {
        "decisions": root / manifest.risk_decisions_file.relative_path,
        "orders": root / manifest.broker_orders_file.relative_path,
    }


def _file_manifest(*, root: Path, path: Path, rows: int, execution_date: date) -> FileManifest:
    return build_file_manifest(
        root=root,
        file_path=path,
        row_count=rows,
        schema_version="1",
        min_date=execution_date,
        max_date=execution_date,
    )


def _verify_round_trip(*, paths: dict[str, Path], computed: _ComputedPreTradeRisk) -> None:
    for name, expected in (
        ("decisions", computed.risk_decisions),
        ("orders", computed.broker_orders),
    ):
        observed = pd.read_parquet(paths[name], engine="pyarrow")
        try:
            pd.testing.assert_frame_equal(observed, expected, check_dtype=False)
        except AssertionError as exc:
            raise PreTradeRiskError(
                "PRETRADE_ROUND_TRIP_FAILED", f"{name} changed during round trip."
            ) from exc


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
        raise PreTradeRiskError(
            "PRETRADE_FILE_MISSING", f"Cannot verify {entry.relative_path}."
        ) from exc
    if actual != entry:
        raise PreTradeRiskError(
            "PRETRADE_FILE_CHANGED", f"Risk file changed: {entry.relative_path}"
        )


def _result(
    manifest: PreTradeRiskManifest, manifest_path: Path, root: Path, reused: bool
) -> PreTradeRiskResult:
    paths = _manifest_paths(root, manifest)
    return PreTradeRiskResult(
        manifest=manifest,
        manifest_path=manifest_path,
        risk_decisions_path=paths["decisions"],
        broker_orders_path=paths["orders"],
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
