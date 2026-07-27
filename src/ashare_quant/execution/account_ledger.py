"""Apply immutable broker outcomes to a complete A-share account ledger."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, model_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.data.research_sample import load_bound_research_sample
from ashare_quant.execution.broker import BoundBrokerSimulation, load_bound_broker_simulation
from ashare_quant.execution.order_plan import (
    AccountSnapshot,
    BoundOrderPlan,
    OrderSide,
    PositionSnapshot,
    load_bound_order_plan,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_CASH_COLUMNS = (
    "account_ledger_id",
    "broker_run_id",
    "execution_date",
    "entry_sequence",
    "order_sequence",
    "listing_id",
    "symbol",
    "side",
    "gross_notional_fen",
    "commission_fen",
    "stamp_tax_fen",
    "total_fees_fen",
    "cash_delta_fen",
    "cash_before_fen",
    "cash_after_fen",
)
_POSITION_ENTRY_COLUMNS = (
    "account_ledger_id",
    "entry_sequence",
    "entry_type",
    "broker_run_id",
    "source_broker_run_id",
    "order_sequence",
    "execution_date",
    "listing_id",
    "symbol",
    "side",
    "quantity_delta",
    "quantity_before",
    "quantity_after",
    "sellable_delta",
    "sellable_before",
    "sellable_after",
    "locked_before",
    "locked_after",
    "cost_basis_delta_fen",
    "cost_basis_before_fen",
    "cost_basis_after_fen",
    "allocated_cost_basis_fen",
    "realized_pnl_fen",
    "available_on_date",
)
_POSITION_COLUMNS = (
    "account_ledger_id",
    "account_id",
    "as_of_date",
    "listing_id",
    "symbol",
    "quantity",
    "sellable_quantity",
    "locked_quantity",
    "cost_basis_fen",
    "average_cost_fen",
)
_SETTLEMENT_COLUMNS = (
    "account_ledger_id",
    "account_id",
    "listing_id",
    "symbol",
    "quantity",
    "available_on_date",
    "source_broker_run_id",
    "source_order_sequence",
)


class AccountLedgerError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class AccountLedgerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account_ledger_id: str = Field(pattern=_SAFE_ID)
    parent_broker_run_id: str = Field(pattern=_SAFE_ID)
    parent_account_ledger_id: str | None = Field(default=None, pattern=_SAFE_ID)
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class LedgerPosition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    listing_id: str = Field(min_length=3, max_length=128)
    symbol: str = Field(min_length=3, max_length=32)
    quantity: NonNegativeInt
    sellable_quantity: NonNegativeInt
    locked_quantity: NonNegativeInt
    cost_basis_fen: NonNegativeInt

    @model_validator(mode="after")
    def validate_position(self) -> Self:
        if self.sellable_quantity + self.locked_quantity != self.quantity:
            raise ValueError("sellable_quantity plus locked_quantity must equal quantity.")
        if (self.quantity == 0) != (self.cost_basis_fen == 0):
            raise ValueError("quantity and cost_basis_fen must become zero together.")
        return self


class PendingSettlement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    listing_id: str = Field(min_length=3, max_length=128)
    symbol: str = Field(min_length=3, max_length=32)
    quantity: int = Field(gt=0)
    available_on_date: date
    source_broker_run_id: str = Field(pattern=_SAFE_ID)
    source_order_sequence: int = Field(gt=0)


class AccountStateSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_schema_version: str = "1"
    account_ledger_id: str = Field(pattern=_SAFE_ID)
    parent_account_ledger_id: str | None = Field(default=None, pattern=_SAFE_ID)
    account_id: str = Field(pattern=_SAFE_ID)
    as_of_date: date
    cash_fen: NonNegativeInt
    cumulative_realized_pnl_fen: int = 0
    positions: tuple[LedgerPosition, ...] = ()
    pending_settlements: tuple[PendingSettlement, ...] = ()
    applied_broker_run_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_state(self) -> Self:
        position_ids = [position.listing_id for position in self.positions]
        if len(position_ids) != len(set(position_ids)):
            raise ValueError("positions must use unique listing_id values.")
        if len(self.applied_broker_run_ids) != len(set(self.applied_broker_run_ids)):
            raise ValueError("applied_broker_run_ids must be unique.")
        position_map = {position.listing_id: position for position in self.positions}
        pending_by_id: dict[str, int] = {}
        settlement_keys: list[tuple[str, int]] = []
        for settlement in self.pending_settlements:
            if settlement.available_on_date <= self.as_of_date:
                raise ValueError("pending settlements must become available after as_of_date.")
            pending_by_id[settlement.listing_id] = (
                pending_by_id.get(settlement.listing_id, 0) + settlement.quantity
            )
            settlement_keys.append(
                (settlement.source_broker_run_id, settlement.source_order_sequence)
            )
        if len(settlement_keys) != len(set(settlement_keys)):
            raise ValueError("pending settlement source keys must be unique.")
        for listing_id, position in position_map.items():
            if pending_by_id.get(listing_id, 0) != position.locked_quantity:
                raise ValueError("pending settlement quantity must equal locked_quantity.")
        if set(pending_by_id).difference(position_map):
            raise ValueError("pending settlements require a matching position.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class ParentBrokerReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    broker_run_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    execution_outcomes_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    order_plan_id: str = Field(pattern=_SAFE_ID)
    sample_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ParentAccountLedgerReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account_ledger_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    account_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class AccountLedgerMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    execution_date: date
    next_settlement_date: date | None
    filled_orders: NonNegativeInt
    filled_buy_orders: NonNegativeInt
    filled_sell_orders: NonNegativeInt
    bought_quantity: NonNegativeInt
    sold_quantity: NonNegativeInt
    opening_cash_fen: NonNegativeInt
    ending_cash_fen: NonNegativeInt
    opening_position_count: NonNegativeInt
    ending_position_count: NonNegativeInt
    opening_cost_basis_fen: NonNegativeInt
    ending_cost_basis_fen: NonNegativeInt
    locked_quantity: NonNegativeInt
    released_quantity: NonNegativeInt
    current_realized_pnl_fen: int
    cumulative_realized_pnl_fen: int
    commission_fen: NonNegativeInt
    stamp_tax_fen: NonNegativeInt
    total_fees_fen: NonNegativeInt


class AccountLedgerManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account_ledger_schema_version: str = "1"
    created_at: datetime
    request: AccountLedgerRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_broker: ParentBrokerReference
    parent_account_ledger: ParentAccountLedgerReference | None = None
    cost_method: str = "MOVING_AVERAGE_TOTAL_COST"
    settlement_method: str = "A_SHARE_T1_NEXT_COMMON_SESSION"
    cash_ledger_file: FileManifest
    position_ledger_file: FileManifest
    positions_file: FileManifest
    pending_settlements_file: FileManifest
    account_snapshot_file: FileManifest
    metrics: AccountLedgerMetrics

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_utc(self.created_at)
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
        if self.parent_broker.broker_run_id != self.request.parent_broker_run_id:
            raise ValueError("parent_broker does not match the request.")
        if (self.parent_account_ledger is None) != (self.request.parent_account_ledger_id is None):
            raise ValueError("parent_account_ledger must match the request.")
        if (
            self.parent_account_ledger is not None
            and self.parent_account_ledger.account_ledger_id
            != self.request.parent_account_ledger_id
        ):
            raise ValueError("parent_account_ledger does not match the requested ID.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class AccountLedgerResult:
    manifest: AccountLedgerManifest
    manifest_path: Path
    account_snapshot_path: Path
    positions_path: Path
    cash_ledger_path: Path
    position_ledger_path: Path
    pending_settlements_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundAccountLedger:
    manifest: AccountLedgerManifest
    manifest_path: Path
    snapshot: AccountStateSnapshot
    positions: pd.DataFrame
    cash_ledger: pd.DataFrame
    position_ledger: pd.DataFrame
    pending_settlements: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _ComputedAccountLedger:
    snapshot: AccountStateSnapshot
    positions: pd.DataFrame
    cash_ledger: pd.DataFrame
    position_ledger: pd.DataFrame
    pending_settlements: pd.DataFrame
    metrics: AccountLedgerMetrics


class AccountLedgerBuilder:
    def __init__(
        self,
        *,
        broker_root: Path,
        order_root: Path,
        sample_root: Path,
        universe_data_root: Path,
        market_data_root: Path,
        account_root: Path,
        output_root: Path,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.broker_root = broker_root.resolve()
        self.order_root = order_root.resolve()
        self.sample_root = sample_root.resolve()
        self.universe_data_root = universe_data_root.resolve()
        self.market_data_root = market_data_root.resolve()
        self.account_root = account_root.resolve()
        self.output_root = output_root.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def build(self, request: AccountLedgerRequest) -> AccountLedgerResult:
        broker = load_bound_broker_simulation(
            broker_root=self.broker_root, broker_run_id=request.parent_broker_run_id
        )
        broker_parent = _broker_reference(broker)
        order_plan = load_bound_order_plan(
            order_root=self.order_root,
            order_plan_id=broker.manifest.parent_order_plan.order_plan_id,
        )
        if (
            order_plan.manifest.content_hash()
            != broker.manifest.parent_order_plan.manifest_content_hash
        ):
            raise AccountLedgerError(
                "LEDGER_ORDER_PLAN_CHANGED", "Loaded order plan differs from the Broker parent."
            )
        if broker.manifest.metrics.initial_cash_fen != order_plan.manifest.request.account.cash_fen:
            raise AccountLedgerError(
                "BROKER_OPENING_CASH_MISMATCH",
                "Broker opening cash differs from the bound order account.",
            )
        parent = self._load_parent(request=request, order_plan=order_plan)
        opening = _opening_snapshot(
            order_plan=order_plan,
            parent=parent,
        )
        if request.parent_broker_run_id in opening.applied_broker_run_ids:
            raise AccountLedgerError(
                "BROKER_ALREADY_APPLIED", "The Broker run already exists in the account chain."
            )
        sample = load_bound_research_sample(
            sample_root=self.sample_root,
            sample_id=order_plan.manifest.parent_market_sample.sample_id,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
        )
        if sample.manifest.content_hash() != broker_parent.sample_manifest_content_hash:
            raise AccountLedgerError(
                "LEDGER_SAMPLE_CHANGED", "Loaded research sample differs from the Broker parent."
            )
        execution_date = broker.manifest.metrics.execution_date
        next_session = _next_common_session(
            calendar=sample.market_version.frames["trading_calendar"],
            exchanges=tuple(sorted(set(sample.selected_instruments["exchange"]))),
            after_date=execution_date,
        )
        computed = _apply_account_ledger(
            request=request,
            opening=opening,
            outcomes=broker.execution_outcomes,
            execution_date=execution_date,
            next_settlement_date=next_session,
            expected_ending_cash_fen=broker.manifest.metrics.provisional_cash_after_fills_fen,
        )
        parent_reference = _account_reference(parent) if parent is not None else None
        return self._publish(
            request=request,
            broker_parent=broker_parent,
            parent_reference=parent_reference,
            computed=computed,
        )

    def _load_parent(
        self, *, request: AccountLedgerRequest, order_plan: BoundOrderPlan
    ) -> BoundAccountLedger | None:
        parent_id = request.parent_account_ledger_id
        if parent_id is None:
            if order_plan.manifest.request.account.positions:
                raise AccountLedgerError(
                    "OPENING_COST_BASIS_REQUIRED",
                    "A non-empty bootstrap account requires a parent account ledger.",
                )
            return None
        parent = load_bound_account_ledger(
            account_root=self.account_root, account_ledger_id=parent_id
        )
        expected = account_snapshot_for_date(
            parent.snapshot, as_of_date=order_plan.manifest.request.account.as_of_date
        )
        if _account_identity(expected) != _account_identity(order_plan.manifest.request.account):
            raise AccountLedgerError(
                "ORDER_ACCOUNT_SNAPSHOT_MISMATCH",
                "Order plan account does not match the projected parent ledger state.",
            )
        return parent

    def _publish(
        self,
        *,
        request: AccountLedgerRequest,
        broker_parent: ParentBrokerReference,
        parent_reference: ParentAccountLedgerReference | None,
        computed: _ComputedAccountLedger,
    ) -> AccountLedgerResult:
        artifact_dir = self.output_root / "account_ledgers" / request.account_ledger_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                manifest_path=manifest_path,
                request=request,
                broker_parent=broker_parent,
                parent_reference=parent_reference,
            )
        if artifact_dir.exists():
            raise AccountLedgerError(
                "PARTIAL_ACCOUNT_LEDGER_EXISTS",
                f"Account ledger directory exists without a manifest: {artifact_dir}",
            )
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="account-ledger-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.account_ledger_id
            staged.mkdir()
            paths = _artifact_paths(staged)
            computed.cash_ledger.to_parquet(paths["cash"], engine="pyarrow", index=False)
            computed.position_ledger.to_parquet(paths["entries"], engine="pyarrow", index=False)
            computed.positions.to_parquet(paths["positions"], engine="pyarrow", index=False)
            computed.pending_settlements.to_parquet(
                paths["settlements"], engine="pyarrow", index=False
            )
            paths["snapshot"].write_text(
                f"{computed.snapshot.canonical_json()}\n", encoding="utf-8", newline="\n"
            )
            _verify_staged_round_trip(paths=paths, expected=computed)
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)
        paths = _artifact_paths(artifact_dir)
        execution_date = computed.metrics.execution_date
        manifest = AccountLedgerManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_broker=broker_parent,
            parent_account_ledger=parent_reference,
            cash_ledger_file=_file_manifest(
                root=self.output_root,
                path=paths["cash"],
                rows=len(computed.cash_ledger),
                execution_date=execution_date,
            ),
            position_ledger_file=_file_manifest(
                root=self.output_root,
                path=paths["entries"],
                rows=len(computed.position_ledger),
                execution_date=execution_date,
            ),
            positions_file=_file_manifest(
                root=self.output_root,
                path=paths["positions"],
                rows=len(computed.positions),
                execution_date=execution_date,
            ),
            pending_settlements_file=_file_manifest(
                root=self.output_root,
                path=paths["settlements"],
                rows=len(computed.pending_settlements),
                execution_date=execution_date,
            ),
            account_snapshot_file=_file_manifest(
                root=self.output_root,
                path=paths["snapshot"],
                rows=1,
                execution_date=execution_date,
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
        request: AccountLedgerRequest,
        broker_parent: ParentBrokerReference,
        parent_reference: ParentAccountLedgerReference | None,
    ) -> AccountLedgerResult:
        bound = load_bound_account_ledger(
            account_root=self.output_root,
            account_ledger_id=request.account_ledger_id,
        )
        manifest = bound.manifest
        if (
            manifest.request != request
            or manifest.parent_broker != broker_parent
            or manifest.parent_account_ledger != parent_reference
        ):
            raise AccountLedgerError(
                "ACCOUNT_LEDGER_ID_CONFLICT",
                "account_ledger_id already belongs to different inputs.",
            )
        return _result(manifest, manifest_path, self.output_root, True)


def read_account_ledger_manifest(source: Path) -> AccountLedgerManifest:
    return AccountLedgerManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_account_ledger(*, account_root: Path, account_ledger_id: str) -> BoundAccountLedger:
    root = account_root.resolve()
    manifest_path = root / "account_ledgers" / account_ledger_id / "manifest.json"
    if not manifest_path.is_file():
        raise AccountLedgerError(
            "ACCOUNT_LEDGER_MANIFEST_NOT_FOUND",
            f"Account ledger manifest does not exist: {manifest_path}",
        )
    manifest = read_account_ledger_manifest(manifest_path)
    if manifest.request.account_ledger_id != account_ledger_id:
        raise AccountLedgerError(
            "ACCOUNT_LEDGER_ID_MISMATCH",
            "Manifest contains "
            f"{manifest.request.account_ledger_id}, expected {account_ledger_id}.",
        )
    for entry in _manifest_files(manifest):
        _verify_file(root, entry)
    paths = _manifest_paths(root, manifest)
    snapshot = AccountStateSnapshot.model_validate_json(paths["snapshot"].read_text("utf-8"))
    bound = BoundAccountLedger(
        manifest=manifest,
        manifest_path=manifest_path,
        snapshot=snapshot,
        positions=pd.read_parquet(paths["positions"], engine="pyarrow"),
        cash_ledger=pd.read_parquet(paths["cash"], engine="pyarrow"),
        position_ledger=pd.read_parquet(paths["entries"], engine="pyarrow"),
        pending_settlements=pd.read_parquet(paths["settlements"], engine="pyarrow"),
    )
    _validate_bound(bound)
    return bound


def account_snapshot_for_date(
    snapshot: AccountStateSnapshot, *, as_of_date: date
) -> AccountSnapshot:
    projected, _ = _release_settlements(snapshot=snapshot, as_of_date=as_of_date)
    return AccountSnapshot(
        account_id=projected.account_id,
        as_of_date=as_of_date,
        cash_fen=projected.cash_fen,
        positions=tuple(
            PositionSnapshot(
                listing_id=position.listing_id,
                quantity=position.quantity,
                sellable_quantity=position.sellable_quantity,
            )
            for position in projected.positions
        ),
    )


def _opening_snapshot(
    *,
    order_plan: BoundOrderPlan,
    parent: BoundAccountLedger | None,
) -> AccountStateSnapshot:
    account = order_plan.manifest.request.account
    if parent is not None:
        return parent.snapshot
    return AccountStateSnapshot(
        account_ledger_id=f"bootstrap-{account.account_id}",
        account_id=account.account_id,
        as_of_date=account.as_of_date,
        cash_fen=account.cash_fen,
    )


def _apply_account_ledger(
    *,
    request: AccountLedgerRequest,
    opening: AccountStateSnapshot,
    outcomes: pd.DataFrame,
    execution_date: date,
    next_settlement_date: date,
    expected_ending_cash_fen: int | None = None,
) -> _ComputedAccountLedger:
    if execution_date <= opening.as_of_date:
        raise AccountLedgerError(
            "NON_FORWARD_LEDGER_DATE", "execution_date must follow the opening snapshot."
        )
    if next_settlement_date <= execution_date:
        raise AccountLedgerError(
            "INVALID_SETTLEMENT_DATE", "next_settlement_date must follow execution_date."
        )
    if request.parent_broker_run_id in opening.applied_broker_run_ids:
        raise AccountLedgerError(
            "BROKER_ALREADY_APPLIED", "The Broker run already exists in the account chain."
        )
    _validate_input_outcomes(
        outcomes,
        broker_run_id=request.parent_broker_run_id,
        execution_date=execution_date,
    )
    rolled, releases = _release_settlements(opening, as_of_date=execution_date)
    positions = {
        position.listing_id: {
            "listing_id": position.listing_id,
            "symbol": position.symbol,
            "quantity": position.quantity,
            "sellable_quantity": position.sellable_quantity,
            "locked_quantity": position.locked_quantity,
            "cost_basis_fen": position.cost_basis_fen,
        }
        for position in rolled.positions
    }
    position_rows = _release_entry_rows(
        request=request,
        execution_date=execution_date,
        releases=releases,
        opening=opening,
    )
    cash_rows: list[dict[str, object]] = []
    pending = list(rolled.pending_settlements)
    cash = rolled.cash_fen
    current_realized = 0
    filled = outcomes.loc[outcomes["status"] == "FILLED"].sort_values("sequence", kind="stable")
    entry_sequence = len(position_rows)
    for fill in filled.itertuples(index=False):
        listing_id = str(fill.listing_id)
        side = OrderSide(fill.side)
        position = positions.get(
            listing_id,
            {
                "listing_id": listing_id,
                "symbol": str(fill.symbol),
                "quantity": 0,
                "sellable_quantity": 0,
                "locked_quantity": 0,
                "cost_basis_fen": 0,
            },
        )
        if position["symbol"] != str(fill.symbol):
            raise AccountLedgerError(
                "POSITION_SYMBOL_MISMATCH",
                f"Position and fill symbols differ for {listing_id}.",
            )
        before = position.copy()
        quantity = int(fill.order_quantity)
        allocated_cost = 0
        realized_pnl = 0
        available_on: date | None = None
        if side == OrderSide.BUY:
            if int(fill.stamp_tax_fen) != 0:
                raise AccountLedgerError(
                    "BUY_STAMP_TAX_NOT_ZERO", "Buy fills cannot carry sell stamp tax."
                )
            cost_add = int(fill.gross_notional_fen) + int(fill.commission_fen)
            position["quantity"] += quantity
            position["locked_quantity"] += quantity
            position["cost_basis_fen"] += cost_add
            cost_delta = cost_add
            available_on = next_settlement_date
            pending.append(
                PendingSettlement(
                    listing_id=listing_id,
                    symbol=str(fill.symbol),
                    quantity=quantity,
                    available_on_date=next_settlement_date,
                    source_broker_run_id=request.parent_broker_run_id,
                    source_order_sequence=int(fill.sequence),
                )
            )
        else:
            if quantity > position["quantity"] or quantity > position["sellable_quantity"]:
                raise AccountLedgerError(
                    "LEDGER_POSITION_DEFICIT",
                    f"Sell fill exceeds account position for {listing_id}.",
                )
            allocated_cost = _allocate_cost_basis(
                cost_basis_fen=position["cost_basis_fen"],
                quantity_before=position["quantity"],
                sold_quantity=quantity,
            )
            position["quantity"] -= quantity
            position["sellable_quantity"] -= quantity
            position["cost_basis_fen"] -= allocated_cost
            cost_delta = -allocated_cost
            realized_pnl = int(fill.cash_delta_fen) - allocated_cost
            current_realized += realized_pnl
        if position["quantity"] == 0:
            position["cost_basis_fen"] = 0
        if position["sellable_quantity"] + position["locked_quantity"] != position["quantity"]:
            raise AccountLedgerError(
                "LEDGER_QUANTITY_NOT_CONSERVED",
                f"Sellable and locked quantities do not reconcile for {listing_id}.",
            )
        positions[listing_id] = position
        cash_before = cash
        cash += int(fill.cash_delta_fen)
        if cash < 0:
            raise AccountLedgerError("NEGATIVE_LEDGER_CASH", "A fill made account cash negative.")
        cash_rows.append(
            _cash_entry(
                request=request,
                execution_date=execution_date,
                fill=fill,
                entry_sequence=len(cash_rows) + 1,
                cash_before=cash_before,
                cash_after=cash,
            )
        )
        entry_sequence += 1
        position_rows.append(
            _position_fill_entry(
                request=request,
                execution_date=execution_date,
                fill=fill,
                entry_sequence=entry_sequence,
                before=before,
                after=position,
                cost_delta=cost_delta,
                allocated_cost=allocated_cost,
                realized_pnl=realized_pnl,
                available_on_date=available_on,
            )
        )
    if expected_ending_cash_fen is not None and cash != expected_ending_cash_fen:
        raise AccountLedgerError(
            "BROKER_CASH_MISMATCH",
            f"Ledger ending cash {cash} differs from Broker cash {expected_ending_cash_fen}.",
        )
    final_positions = tuple(
        LedgerPosition.model_validate(position)
        for _, position in sorted(positions.items())
        if position["quantity"] > 0
    )
    final_pending = tuple(
        sorted(
            pending,
            key=lambda item: (
                item.available_on_date,
                item.listing_id,
                item.source_broker_run_id,
                item.source_order_sequence,
            ),
        )
    )
    snapshot = AccountStateSnapshot(
        account_ledger_id=request.account_ledger_id,
        parent_account_ledger_id=request.parent_account_ledger_id,
        account_id=opening.account_id,
        as_of_date=execution_date,
        cash_fen=cash,
        cumulative_realized_pnl_fen=(opening.cumulative_realized_pnl_fen + current_realized),
        positions=final_positions,
        pending_settlements=final_pending,
        applied_broker_run_ids=(
            *opening.applied_broker_run_ids,
            request.parent_broker_run_id,
        ),
    )
    cash_frame = pd.DataFrame(cash_rows, columns=_CASH_COLUMNS)
    position_frame = pd.DataFrame(position_rows, columns=_POSITION_ENTRY_COLUMNS)
    positions_frame = _positions_frame(snapshot)
    settlements_frame = _settlements_frame(snapshot)
    _validate_computed(
        opening=opening,
        snapshot=snapshot,
        cash_ledger=cash_frame,
        position_ledger=position_frame,
        positions=positions_frame,
        settlements=settlements_frame,
    )
    buys = filled["side"].eq(OrderSide.BUY)
    sells = filled["side"].eq(OrderSide.SELL)
    metrics = AccountLedgerMetrics(
        execution_date=execution_date,
        next_settlement_date=next_settlement_date if bool(buys.any()) else None,
        filled_orders=len(filled),
        filled_buy_orders=int(buys.sum()),
        filled_sell_orders=int(sells.sum()),
        bought_quantity=int(filled.loc[buys, "order_quantity"].sum()),
        sold_quantity=int(filled.loc[sells, "order_quantity"].sum()),
        opening_cash_fen=opening.cash_fen,
        ending_cash_fen=cash,
        opening_position_count=len(opening.positions),
        ending_position_count=len(final_positions),
        opening_cost_basis_fen=sum(p.cost_basis_fen for p in opening.positions),
        ending_cost_basis_fen=sum(p.cost_basis_fen for p in final_positions),
        locked_quantity=sum(p.locked_quantity for p in final_positions),
        released_quantity=sum(item.quantity for item in releases),
        current_realized_pnl_fen=current_realized,
        cumulative_realized_pnl_fen=snapshot.cumulative_realized_pnl_fen,
        commission_fen=int(filled["commission_fen"].sum()),
        stamp_tax_fen=int(filled["stamp_tax_fen"].sum()),
        total_fees_fen=int(filled["total_fees_fen"].sum()),
    )
    return _ComputedAccountLedger(
        snapshot=snapshot,
        positions=positions_frame,
        cash_ledger=cash_frame,
        position_ledger=position_frame,
        pending_settlements=settlements_frame,
        metrics=metrics,
    )


def _release_settlements(
    snapshot: AccountStateSnapshot, *, as_of_date: date
) -> tuple[AccountStateSnapshot, tuple[PendingSettlement, ...]]:
    if as_of_date < snapshot.as_of_date:
        raise AccountLedgerError(
            "ACCOUNT_TIME_REVERSAL", "Cannot project an account snapshot backward."
        )
    matured = tuple(
        settlement
        for settlement in snapshot.pending_settlements
        if settlement.available_on_date <= as_of_date
    )
    remaining = tuple(
        settlement
        for settlement in snapshot.pending_settlements
        if settlement.available_on_date > as_of_date
    )
    released_by_id: dict[str, int] = {}
    for settlement in matured:
        released_by_id[settlement.listing_id] = (
            released_by_id.get(settlement.listing_id, 0) + settlement.quantity
        )
    positions = tuple(
        position.model_copy(
            update={
                "sellable_quantity": (
                    position.sellable_quantity + released_by_id.get(position.listing_id, 0)
                ),
                "locked_quantity": (
                    position.locked_quantity - released_by_id.get(position.listing_id, 0)
                ),
            }
        )
        for position in snapshot.positions
    )
    projected = snapshot.model_copy(
        update={
            "as_of_date": as_of_date,
            "positions": positions,
            "pending_settlements": remaining,
        }
    )
    return AccountStateSnapshot.model_validate(projected.model_dump()), matured


def _release_entry_rows(
    *,
    request: AccountLedgerRequest,
    execution_date: date,
    releases: tuple[PendingSettlement, ...],
    opening: AccountStateSnapshot,
) -> list[dict[str, object]]:
    opening_map = {position.listing_id: position for position in opening.positions}
    running: dict[str, tuple[int, int]] = {
        listing_id: (position.sellable_quantity, position.locked_quantity)
        for listing_id, position in opening_map.items()
    }
    rows: list[dict[str, object]] = []
    for sequence, settlement in enumerate(releases, start=1):
        position = opening_map[settlement.listing_id]
        sellable_before, locked_before = running[settlement.listing_id]
        sellable_after = sellable_before + settlement.quantity
        locked_after = locked_before - settlement.quantity
        running[settlement.listing_id] = (sellable_after, locked_after)
        rows.append(
            {
                "account_ledger_id": request.account_ledger_id,
                "entry_sequence": sequence,
                "entry_type": "T1_RELEASE",
                "broker_run_id": request.parent_broker_run_id,
                "source_broker_run_id": settlement.source_broker_run_id,
                "order_sequence": settlement.source_order_sequence,
                "execution_date": execution_date,
                "listing_id": settlement.listing_id,
                "symbol": settlement.symbol,
                "side": None,
                "quantity_delta": 0,
                "quantity_before": position.quantity,
                "quantity_after": position.quantity,
                "sellable_delta": settlement.quantity,
                "sellable_before": sellable_before,
                "sellable_after": sellable_after,
                "locked_before": locked_before,
                "locked_after": locked_after,
                "cost_basis_delta_fen": 0,
                "cost_basis_before_fen": position.cost_basis_fen,
                "cost_basis_after_fen": position.cost_basis_fen,
                "allocated_cost_basis_fen": 0,
                "realized_pnl_fen": 0,
                "available_on_date": settlement.available_on_date,
            }
        )
    return rows


def _cash_entry(
    *,
    request: AccountLedgerRequest,
    execution_date: date,
    fill: object,
    entry_sequence: int,
    cash_before: int,
    cash_after: int,
) -> dict[str, object]:
    return {
        "account_ledger_id": request.account_ledger_id,
        "broker_run_id": request.parent_broker_run_id,
        "execution_date": execution_date,
        "entry_sequence": entry_sequence,
        "order_sequence": int(fill.sequence),
        "listing_id": fill.listing_id,
        "symbol": fill.symbol,
        "side": fill.side,
        "gross_notional_fen": int(fill.gross_notional_fen),
        "commission_fen": int(fill.commission_fen),
        "stamp_tax_fen": int(fill.stamp_tax_fen),
        "total_fees_fen": int(fill.total_fees_fen),
        "cash_delta_fen": int(fill.cash_delta_fen),
        "cash_before_fen": cash_before,
        "cash_after_fen": cash_after,
    }


def _position_fill_entry(
    *,
    request: AccountLedgerRequest,
    execution_date: date,
    fill: object,
    entry_sequence: int,
    before: dict[str, object],
    after: dict[str, object],
    cost_delta: int,
    allocated_cost: int,
    realized_pnl: int,
    available_on_date: date | None,
) -> dict[str, object]:
    return {
        "account_ledger_id": request.account_ledger_id,
        "entry_sequence": entry_sequence,
        "entry_type": "FILL",
        "broker_run_id": request.parent_broker_run_id,
        "source_broker_run_id": request.parent_broker_run_id,
        "order_sequence": int(fill.sequence),
        "execution_date": execution_date,
        "listing_id": fill.listing_id,
        "symbol": fill.symbol,
        "side": fill.side,
        "quantity_delta": (
            int(fill.order_quantity) if fill.side == OrderSide.BUY else -int(fill.order_quantity)
        ),
        "quantity_before": before["quantity"],
        "quantity_after": after["quantity"],
        "sellable_delta": (-int(fill.order_quantity) if fill.side == OrderSide.SELL else 0),
        "sellable_before": before["sellable_quantity"],
        "sellable_after": after["sellable_quantity"],
        "locked_before": before["locked_quantity"],
        "locked_after": after["locked_quantity"],
        "cost_basis_delta_fen": cost_delta,
        "cost_basis_before_fen": before["cost_basis_fen"],
        "cost_basis_after_fen": after["cost_basis_fen"],
        "allocated_cost_basis_fen": allocated_cost,
        "realized_pnl_fen": realized_pnl,
        "available_on_date": available_on_date,
    }


def _allocate_cost_basis(*, cost_basis_fen: int, quantity_before: int, sold_quantity: int) -> int:
    if quantity_before <= 0 or sold_quantity <= 0 or sold_quantity > quantity_before:
        raise AccountLedgerError("INVALID_COST_ALLOCATION", "Cannot allocate position cost basis.")
    return int(
        (
            Decimal(cost_basis_fen) * Decimal(sold_quantity) / Decimal(quantity_before)
        ).to_integral_value(rounding=ROUND_HALF_UP)
    )


def _positions_frame(snapshot: AccountStateSnapshot) -> pd.DataFrame:
    rows = [
        {
            "account_ledger_id": snapshot.account_ledger_id,
            "account_id": snapshot.account_id,
            "as_of_date": snapshot.as_of_date,
            "listing_id": position.listing_id,
            "symbol": position.symbol,
            "quantity": position.quantity,
            "sellable_quantity": position.sellable_quantity,
            "locked_quantity": position.locked_quantity,
            "cost_basis_fen": position.cost_basis_fen,
            "average_cost_fen": round(position.cost_basis_fen / position.quantity, 6),
        }
        for position in snapshot.positions
    ]
    return pd.DataFrame(rows, columns=_POSITION_COLUMNS)


def _settlements_frame(snapshot: AccountStateSnapshot) -> pd.DataFrame:
    rows = [
        {
            "account_ledger_id": snapshot.account_ledger_id,
            "account_id": snapshot.account_id,
            "listing_id": settlement.listing_id,
            "symbol": settlement.symbol,
            "quantity": settlement.quantity,
            "available_on_date": settlement.available_on_date,
            "source_broker_run_id": settlement.source_broker_run_id,
            "source_order_sequence": settlement.source_order_sequence,
        }
        for settlement in snapshot.pending_settlements
    ]
    return pd.DataFrame(rows, columns=_SETTLEMENT_COLUMNS)


def _validate_input_outcomes(
    outcomes: pd.DataFrame, *, broker_run_id: str, execution_date: date
) -> None:
    required = {
        "broker_run_id",
        "execution_date",
        "sequence",
        "listing_id",
        "symbol",
        "side",
        "order_quantity",
        "status",
        "gross_notional_fen",
        "commission_fen",
        "stamp_tax_fen",
        "total_fees_fen",
        "cash_delta_fen",
    }
    if missing := required.difference(outcomes.columns):
        raise AccountLedgerError(
            "LEDGER_OUTCOME_SCHEMA_MISMATCH", f"Missing Broker columns: {sorted(missing)}"
        )
    if outcomes.empty or outcomes.duplicated("sequence").any():
        raise AccountLedgerError(
            "INVALID_LEDGER_OUTCOMES", "Broker outcomes must be non-empty and unique."
        )
    if set(outcomes["broker_run_id"]) != {broker_run_id}:
        raise AccountLedgerError("LEDGER_BROKER_ID_MISMATCH", "Broker run IDs do not match.")
    if set(outcomes["execution_date"]) != {execution_date}:
        raise AccountLedgerError("LEDGER_EXECUTION_DATE_MISMATCH", "Execution dates do not match.")
    non_fills = outcomes["status"] != "FILLED"
    if not outcomes.loc[non_fills, "cash_delta_fen"].eq(0).all():
        raise AccountLedgerError("NON_FILL_CASH_DELTA", "Non-fills cannot change account cash.")


def _validate_computed(
    *,
    opening: AccountStateSnapshot,
    snapshot: AccountStateSnapshot,
    cash_ledger: pd.DataFrame,
    position_ledger: pd.DataFrame,
    positions: pd.DataFrame,
    settlements: pd.DataFrame,
) -> None:
    _validate_frames(
        cash_ledger=cash_ledger,
        position_ledger=position_ledger,
        positions=positions,
        settlements=settlements,
    )
    if not cash_ledger.empty:
        if cash_ledger.iloc[0]["cash_before_fen"] != opening.cash_fen:
            raise AccountLedgerError("OPENING_CASH_MISMATCH", "Cash ledger opening is invalid.")
        if cash_ledger.iloc[-1]["cash_after_fen"] != snapshot.cash_fen:
            raise AccountLedgerError("ENDING_CASH_MISMATCH", "Cash ledger ending is invalid.")
        if (
            not (cash_ledger["cash_before_fen"] + cash_ledger["cash_delta_fen"])
            .eq(cash_ledger["cash_after_fen"])
            .all()
        ):
            raise AccountLedgerError("CASH_NOT_CONSERVED", "A cash ledger entry does not balance.")
        observed_before = cash_ledger["cash_before_fen"].iloc[1:].reset_index(drop=True)
        prior_after = cash_ledger["cash_after_fen"].iloc[:-1].reset_index(drop=True)
        if not observed_before.eq(prior_after).all():
            raise AccountLedgerError("CASH_CHAIN_BROKEN", "Cash entries are not continuous.")
    elif snapshot.cash_fen != opening.cash_fen:
        raise AccountLedgerError("CASH_NOT_CONSERVED", "Cash changed without a ledger entry.")
    if not position_ledger.empty:
        if (
            not (position_ledger["quantity_before"] + position_ledger["quantity_delta"])
            .eq(position_ledger["quantity_after"])
            .all()
        ):
            raise AccountLedgerError(
                "POSITION_NOT_CONSERVED", "A position quantity entry does not balance."
            )
        if (
            not (position_ledger["sellable_before"] + position_ledger["sellable_delta"])
            .eq(position_ledger["sellable_after"])
            .all()
        ):
            raise AccountLedgerError(
                "SELLABLE_NOT_CONSERVED", "A sellable quantity entry does not balance."
            )
        if (
            not (position_ledger["cost_basis_before_fen"] + position_ledger["cost_basis_delta_fen"])
            .eq(position_ledger["cost_basis_after_fen"])
            .all()
        ):
            raise AccountLedgerError(
                "COST_BASIS_NOT_CONSERVED", "A position cost entry does not balance."
            )
        for _, entries in position_ledger.groupby("listing_id", sort=False):
            ordered = entries.sort_values("entry_sequence")
            if len(ordered) <= 1:
                continue
            pairs = (
                ("quantity_before", "quantity_after"),
                ("sellable_before", "sellable_after"),
                ("locked_before", "locked_after"),
                ("cost_basis_before_fen", "cost_basis_after_fen"),
            )
            for before_column, after_column in pairs:
                observed_before = ordered[before_column].iloc[1:].reset_index(drop=True)
                prior_after = ordered[after_column].iloc[:-1].reset_index(drop=True)
                if not observed_before.eq(prior_after).all():
                    raise AccountLedgerError(
                        "POSITION_CHAIN_BROKEN",
                        f"Position entries are not continuous for {before_column}.",
                    )
    opening_cost = sum(position.cost_basis_fen for position in opening.positions)
    cost_delta = int(position_ledger["cost_basis_delta_fen"].sum())
    ending_cost = sum(position.cost_basis_fen for position in snapshot.positions)
    if opening_cost + cost_delta != ending_cost:
        raise AccountLedgerError(
            "COST_BASIS_NOT_CONSERVED", "Total account cost basis does not balance."
        )
    realized = int(position_ledger["realized_pnl_fen"].sum())
    if opening.cumulative_realized_pnl_fen + realized != snapshot.cumulative_realized_pnl_fen:
        raise AccountLedgerError(
            "REALIZED_PNL_NOT_CONSERVED", "Cumulative realized PnL does not balance."
        )


def _validate_frames(
    *,
    cash_ledger: pd.DataFrame,
    position_ledger: pd.DataFrame,
    positions: pd.DataFrame,
    settlements: pd.DataFrame,
) -> None:
    if tuple(cash_ledger.columns) != _CASH_COLUMNS:
        raise AccountLedgerError("CASH_LEDGER_SCHEMA_MISMATCH", "Cash ledger columns are invalid.")
    if tuple(position_ledger.columns) != _POSITION_ENTRY_COLUMNS:
        raise AccountLedgerError(
            "POSITION_LEDGER_SCHEMA_MISMATCH", "Position ledger columns are invalid."
        )
    if tuple(positions.columns) != _POSITION_COLUMNS:
        raise AccountLedgerError("POSITIONS_SCHEMA_MISMATCH", "Position columns are invalid.")
    if tuple(settlements.columns) != _SETTLEMENT_COLUMNS:
        raise AccountLedgerError("SETTLEMENT_SCHEMA_MISMATCH", "Settlement columns are invalid.")
    if not cash_ledger.empty and cash_ledger.duplicated(["broker_run_id", "order_sequence"]).any():
        raise AccountLedgerError("DUPLICATE_CASH_ENTRY", "Cash entries must be unique.")
    if positions.duplicated("listing_id").any():
        raise AccountLedgerError("DUPLICATE_POSITION", "Final positions must be unique.")
    if not positions.empty:
        if (
            not (positions["sellable_quantity"] + positions["locked_quantity"])
            .eq(positions["quantity"])
            .all()
        ):
            raise AccountLedgerError(
                "POSITION_NOT_CONSERVED", "Position quantities do not balance."
            )
        if (positions[["quantity", "cost_basis_fen"]] <= 0).any().any():
            raise AccountLedgerError(
                "INVALID_FINAL_POSITION", "Final position quantity and cost must be positive."
            )
    locked = int(positions["locked_quantity"].sum()) if not positions.empty else 0
    pending = int(settlements["quantity"].sum()) if not settlements.empty else 0
    if locked != pending:
        raise AccountLedgerError(
            "SETTLEMENT_NOT_CONSERVED", "Locked and pending quantities do not balance."
        )


def _verify_staged_round_trip(*, paths: dict[str, Path], expected: _ComputedAccountLedger) -> None:
    observed_snapshot = AccountStateSnapshot.model_validate_json(
        paths["snapshot"].read_text(encoding="utf-8")
    )
    if observed_snapshot != expected.snapshot:
        raise AccountLedgerError("SNAPSHOT_ROUND_TRIP_FAILED", "Account snapshot changed.")
    pairs = (
        ("cash", expected.cash_ledger),
        ("entries", expected.position_ledger),
        ("positions", expected.positions),
        ("settlements", expected.pending_settlements),
    )
    for name, expected_frame in pairs:
        observed = pd.read_parquet(paths[name], engine="pyarrow")
        try:
            pd.testing.assert_frame_equal(observed, expected_frame, check_dtype=False)
        except AssertionError as exc:
            raise AccountLedgerError(
                "ACCOUNT_LEDGER_ROUND_TRIP_FAILED", f"{name} changed during round trip."
            ) from exc


def _validate_bound(bound: BoundAccountLedger) -> None:
    if bound.snapshot.account_ledger_id != bound.manifest.request.account_ledger_id:
        raise AccountLedgerError(
            "SNAPSHOT_LEDGER_ID_MISMATCH", "Snapshot and manifest ledger IDs differ."
        )
    _validate_frames(
        cash_ledger=bound.cash_ledger,
        position_ledger=bound.position_ledger,
        positions=bound.positions,
        settlements=bound.pending_settlements,
    )
    metrics = bound.manifest.metrics
    if len(bound.cash_ledger) != metrics.filled_orders:
        raise AccountLedgerError(
            "CASH_ENTRY_COUNT_MISMATCH", "Cash entry count differs from manifest metrics."
        )
    if bound.cash_ledger.empty:
        if metrics.opening_cash_fen != metrics.ending_cash_fen:
            raise AccountLedgerError(
                "CASH_NOT_CONSERVED", "Cash changed without a persisted cash entry."
            )
    else:
        if bound.cash_ledger.iloc[0]["cash_before_fen"] != metrics.opening_cash_fen:
            raise AccountLedgerError(
                "OPENING_CASH_MISMATCH", "Cash ledger opening differs from metrics."
            )
        if bound.cash_ledger.iloc[-1]["cash_after_fen"] != metrics.ending_cash_fen:
            raise AccountLedgerError(
                "ENDING_CASH_MISMATCH", "Cash ledger ending differs from metrics."
            )
        if (
            not (bound.cash_ledger["cash_before_fen"] + bound.cash_ledger["cash_delta_fen"])
            .eq(bound.cash_ledger["cash_after_fen"])
            .all()
        ):
            raise AccountLedgerError(
                "CASH_NOT_CONSERVED", "A persisted cash entry does not balance."
            )
    if bound.snapshot.cash_fen != metrics.ending_cash_fen:
        raise AccountLedgerError(
            "SNAPSHOT_CASH_MISMATCH", "Snapshot cash differs from manifest metrics."
        )
    if len(bound.snapshot.positions) != metrics.ending_position_count:
        raise AccountLedgerError(
            "SNAPSHOT_POSITION_COUNT_MISMATCH",
            "Snapshot position count differs from manifest metrics.",
        )
    if sum(position.cost_basis_fen for position in bound.snapshot.positions) != (
        metrics.ending_cost_basis_fen
    ):
        raise AccountLedgerError(
            "SNAPSHOT_COST_BASIS_MISMATCH",
            "Snapshot cost basis differs from manifest metrics.",
        )
    if bound.snapshot.cumulative_realized_pnl_fen != metrics.cumulative_realized_pnl_fen:
        raise AccountLedgerError(
            "SNAPSHOT_REALIZED_PNL_MISMATCH",
            "Snapshot realized PnL differs from manifest metrics.",
        )
    expected_positions = _positions_frame(bound.snapshot)
    expected_settlements = _settlements_frame(bound.snapshot)
    try:
        pd.testing.assert_frame_equal(bound.positions, expected_positions, check_dtype=False)
        pd.testing.assert_frame_equal(
            bound.pending_settlements, expected_settlements, check_dtype=False
        )
    except AssertionError as exc:
        raise AccountLedgerError(
            "SNAPSHOT_TABLE_MISMATCH", "Snapshot and account state tables differ."
        ) from exc


def _account_identity(account: AccountSnapshot) -> tuple[object, ...]:
    return (
        account.account_id,
        account.as_of_date,
        account.cash_fen,
        tuple(
            sorted(
                (position.listing_id, position.quantity, position.sellable_quantity)
                for position in account.positions
            )
        ),
    )


def _next_common_session(
    *, calendar: pd.DataFrame, exchanges: tuple[str, ...], after_date: date
) -> date:
    pivot = calendar.loc[calendar["exchange"].isin(exchanges)].pivot(
        index="calendar_date", columns="exchange", values="is_open"
    )
    candidates = [
        session
        for session, row in pivot.sort_index().iterrows()
        if session > after_date and row.notna().all() and bool(row.all())
    ]
    if not candidates:
        raise AccountLedgerError(
            "NEXT_SETTLEMENT_SESSION_NOT_FOUND",
            "No common trading session follows execution_date.",
        )
    return candidates[0]


def _broker_reference(broker: BoundBrokerSimulation) -> ParentBrokerReference:
    manifest = broker.manifest
    return ParentBrokerReference(
        broker_run_id=manifest.request.broker_run_id,
        manifest_sha256=_sha256_file(broker.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        execution_outcomes_sha256=manifest.execution_outcomes_file.sha256,
        order_plan_id=manifest.parent_order_plan.order_plan_id,
        sample_manifest_content_hash=(manifest.parent_order_plan.sample_manifest_content_hash),
    )


def _account_reference(parent: BoundAccountLedger) -> ParentAccountLedgerReference:
    manifest = parent.manifest
    return ParentAccountLedgerReference(
        account_ledger_id=manifest.request.account_ledger_id,
        manifest_sha256=_sha256_file(parent.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        account_snapshot_sha256=manifest.account_snapshot_file.sha256,
    )


def _artifact_paths(root: Path) -> dict[str, Path]:
    return {
        "cash": root / "cash_ledger.parquet",
        "entries": root / "position_ledger.parquet",
        "positions": root / "positions.parquet",
        "settlements": root / "pending_settlements.parquet",
        "snapshot": root / "account_snapshot.json",
    }


def _manifest_paths(root: Path, manifest: AccountLedgerManifest) -> dict[str, Path]:
    return {
        "cash": root / manifest.cash_ledger_file.relative_path,
        "entries": root / manifest.position_ledger_file.relative_path,
        "positions": root / manifest.positions_file.relative_path,
        "settlements": root / manifest.pending_settlements_file.relative_path,
        "snapshot": root / manifest.account_snapshot_file.relative_path,
    }


def _manifest_files(manifest: AccountLedgerManifest) -> tuple[FileManifest, ...]:
    return (
        manifest.cash_ledger_file,
        manifest.position_ledger_file,
        manifest.positions_file,
        manifest.pending_settlements_file,
        manifest.account_snapshot_file,
    )


def _file_manifest(*, root: Path, path: Path, rows: int, execution_date: date) -> FileManifest:
    return build_file_manifest(
        root=root,
        file_path=path,
        row_count=rows,
        schema_version="1",
        min_date=execution_date,
        max_date=execution_date,
    )


def _result(
    manifest: AccountLedgerManifest,
    manifest_path: Path,
    root: Path,
    reused: bool,
) -> AccountLedgerResult:
    paths = _manifest_paths(root, manifest)
    return AccountLedgerResult(
        manifest=manifest,
        manifest_path=manifest_path,
        account_snapshot_path=paths["snapshot"],
        positions_path=paths["positions"],
        cash_ledger_path=paths["cash"],
        position_ledger_path=paths["entries"],
        pending_settlements_path=paths["settlements"],
        idempotent_reuse=reused,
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
        raise AccountLedgerError(
            "ACCOUNT_LEDGER_FILE_MISSING", f"Cannot verify {entry.relative_path}."
        ) from exc
    if actual != entry:
        raise AccountLedgerError(
            "ACCOUNT_LEDGER_FILE_CHANGED", f"Account ledger file changed: {entry.relative_path}"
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
