"""Shared close valuation for historical replay and daily paper trading."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

from ashare_quant.execution.account_ledger import (
    AccountStateSnapshot,
    account_snapshot_for_date,
)


class ValuationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class MarkPriceSource(StrEnum):
    CLOSE = "CLOSE"
    LAST_CLOSE_CARRY_FORWARD = "LAST_CLOSE_CARRY_FORWARD"


class PositionCloseValuation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    listing_id: str = Field(min_length=3, max_length=128)
    symbol: str = Field(min_length=3, max_length=32)
    quantity: PositiveInt
    sellable_quantity: NonNegativeInt
    locked_quantity: NonNegativeInt
    cost_basis_fen: PositiveInt
    mark_price: Decimal = Field(gt=0)
    mark_price_source: MarkPriceSource
    market_value_fen: PositiveInt
    unrealized_pnl_fen: int
    position_weight: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_position(self) -> Self:
        if self.sellable_quantity + self.locked_quantity != self.quantity:
            raise ValueError("sellable_quantity plus locked_quantity must equal quantity.")
        if self.market_value_fen - self.cost_basis_fen != self.unrealized_pnl_fen:
            raise ValueError("Position unrealized PnL does not reconcile.")
        return self


class DailyAccountValuation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    valuation_date: date
    account_ledger_id: str = Field(min_length=3, max_length=128)
    account_id: str = Field(min_length=3, max_length=128)
    initial_cash_fen: PositiveInt
    cash_fen: NonNegativeInt
    market_value_fen: NonNegativeInt
    total_equity_fen: PositiveInt
    position_count: NonNegativeInt
    total_quantity: NonNegativeInt
    sellable_quantity: NonNegativeInt
    locked_quantity: NonNegativeInt
    cost_basis_fen: NonNegativeInt
    realized_pnl_fen: int
    unrealized_pnl_fen: int
    total_pnl_fen: int
    cash_weight: float = Field(ge=0, le=1)
    positions: tuple[PositionCloseValuation, ...] = ()

    @model_validator(mode="after")
    def validate_conservation(self) -> Self:
        if self.cash_fen + self.market_value_fen != self.total_equity_fen:
            raise ValueError("Cash plus market value must equal total equity.")
        if self.total_equity_fen - self.initial_cash_fen != self.total_pnl_fen:
            raise ValueError("Total PnL must equal equity less initial cash.")
        if self.realized_pnl_fen + self.unrealized_pnl_fen != self.total_pnl_fen:
            raise ValueError("Realized plus unrealized PnL must equal total PnL.")
        if self.position_count != len(self.positions):
            raise ValueError("position_count does not match positions.")
        if self.total_quantity != sum(position.quantity for position in self.positions):
            raise ValueError("total_quantity does not match positions.")
        if self.sellable_quantity != sum(position.sellable_quantity for position in self.positions):
            raise ValueError("sellable_quantity does not match positions.")
        if self.locked_quantity != sum(position.locked_quantity for position in self.positions):
            raise ValueError("locked_quantity does not match positions.")
        if self.cost_basis_fen != sum(position.cost_basis_fen for position in self.positions):
            raise ValueError("cost_basis_fen does not match positions.")
        return self


def value_account_at_close(
    *,
    snapshot: AccountStateSnapshot,
    valuation_date: date,
    initial_cash_fen: int,
    current_closes: Mapping[str, Decimal],
    fallback_closes: Mapping[str, Decimal],
) -> DailyAccountValuation:
    """Project T+1 availability and mark every held position at a verified close."""

    account_view = account_snapshot_for_date(snapshot, as_of_date=valuation_date)
    ledger_positions = {position.listing_id: position for position in snapshot.positions}
    marked: list[tuple[object, Decimal, MarkPriceSource, int]] = []
    market_value = 0
    for position in sorted(account_view.positions, key=lambda item: item.listing_id):
        listing_id = position.listing_id
        if listing_id in current_closes:
            price = Decimal(str(current_closes[listing_id]))
            source = MarkPriceSource.CLOSE
        elif listing_id in fallback_closes:
            price = Decimal(str(fallback_closes[listing_id]))
            source = MarkPriceSource.LAST_CLOSE_CARRY_FORWARD
        else:
            raise ValuationError(
                "MISSING_VALUATION_PRICE",
                f"No close is available to value {listing_id} on {valuation_date}.",
            )
        value_fen = _price_fen(price) * position.quantity
        market_value += value_fen
        marked.append((position, price, source, value_fen))
    equity = account_view.cash_fen + market_value
    if equity <= 0:
        raise ValuationError("NON_POSITIVE_ACCOUNT_EQUITY", "Daily equity must be positive.")
    position_values = tuple(
        PositionCloseValuation(
            listing_id=position.listing_id,
            symbol=ledger_positions[position.listing_id].symbol,
            quantity=position.quantity,
            sellable_quantity=position.sellable_quantity,
            locked_quantity=position.quantity - position.sellable_quantity,
            cost_basis_fen=ledger_positions[position.listing_id].cost_basis_fen,
            mark_price=price,
            mark_price_source=source,
            market_value_fen=value_fen,
            unrealized_pnl_fen=(value_fen - ledger_positions[position.listing_id].cost_basis_fen),
            position_weight=value_fen / equity,
        )
        for position, price, source, value_fen in marked
    )
    cost_basis = sum(position.cost_basis_fen for position in snapshot.positions)
    unrealized = market_value - cost_basis
    total_pnl = equity - initial_cash_fen
    if total_pnl != snapshot.cumulative_realized_pnl_fen + unrealized:
        raise ValuationError(
            "VALUATION_PNL_NOT_CONSERVED",
            f"Realized and unrealized PnL do not reconcile on {valuation_date}.",
        )
    return DailyAccountValuation(
        valuation_date=valuation_date,
        account_ledger_id=snapshot.account_ledger_id,
        account_id=snapshot.account_id,
        initial_cash_fen=initial_cash_fen,
        cash_fen=account_view.cash_fen,
        market_value_fen=market_value,
        total_equity_fen=equity,
        position_count=len(position_values),
        total_quantity=sum(position.quantity for position in position_values),
        sellable_quantity=sum(position.sellable_quantity for position in position_values),
        locked_quantity=sum(position.locked_quantity for position in position_values),
        cost_basis_fen=cost_basis,
        realized_pnl_fen=snapshot.cumulative_realized_pnl_fen,
        unrealized_pnl_fen=unrealized,
        total_pnl_fen=total_pnl,
        cash_weight=account_view.cash_fen / equity,
        positions=position_values,
    )


def _price_fen(price: Decimal) -> int:
    result = int((price * Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP))
    if result <= 0:
        raise ValuationError("NON_POSITIVE_MARK_PRICE", "Mark prices must be positive.")
    return result
