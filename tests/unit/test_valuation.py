from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ashare_quant.execution.account_ledger import (
    AccountStateSnapshot,
    LedgerPosition,
    PendingSettlement,
)
from ashare_quant.valuation import MarkPriceSource, ValuationError, value_account_at_close


def test_close_valuation_carries_price_releases_t1_and_conserves_pnl() -> None:
    snapshot = _snapshot()

    valuation = value_account_at_close(
        snapshot=snapshot,
        valuation_date=date(2024, 1, 10),
        initial_cash_fen=1_000_000,
        current_closes={},
        fallback_closes={"AAA": Decimal("10.00")},
    )

    assert valuation.cash_fen == 899_500
    assert valuation.market_value_fen == 100_000
    assert valuation.total_equity_fen == 999_500
    assert valuation.total_pnl_fen == -500
    assert valuation.realized_pnl_fen == 0
    assert valuation.unrealized_pnl_fen == -500
    assert valuation.positions[0].sellable_quantity == 100
    assert valuation.positions[0].locked_quantity == 0
    assert valuation.positions[0].mark_price_source is MarkPriceSource.LAST_CLOSE_CARRY_FORWARD


def test_close_valuation_rejects_position_without_any_mark() -> None:
    with pytest.raises(ValuationError) as captured:
        value_account_at_close(
            snapshot=_snapshot(),
            valuation_date=date(2024, 1, 10),
            initial_cash_fen=1_000_000,
            current_closes={},
            fallback_closes={},
        )

    assert captured.value.code == "MISSING_VALUATION_PRICE"


def _snapshot() -> AccountStateSnapshot:
    return AccountStateSnapshot(
        account_ledger_id="paper-account-ledger",
        account_id="paper-account",
        as_of_date=date(2024, 1, 9),
        cash_fen=899_500,
        positions=(
            LedgerPosition(
                listing_id="AAA",
                symbol="AAA.SH",
                quantity=100,
                sellable_quantity=0,
                locked_quantity=100,
                cost_basis_fen=100_500,
            ),
        ),
        pending_settlements=(
            PendingSettlement(
                listing_id="AAA",
                symbol="AAA.SH",
                quantity=100,
                available_on_date=date(2024, 1, 10),
                source_broker_run_id="paper-broker-run",
                source_order_sequence=1,
            ),
        ),
    )
