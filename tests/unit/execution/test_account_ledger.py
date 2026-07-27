from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from pydantic import ValidationError

from ashare_quant.execution.account_ledger import (
    AccountLedgerBuilder,
    AccountLedgerError,
    AccountLedgerRequest,
    AccountStateSnapshot,
    LedgerPosition,
    PendingSettlement,
    _allocate_cost_basis,
    _apply_account_ledger,
    account_snapshot_for_date,
)
from ashare_quant.execution.order_plan import AccountSnapshot, PositionSnapshot

EXECUTION_DATE = date(2024, 1, 9)
NEXT_SESSION = date(2024, 1, 10)
COMMIT = "a" * 40


def request(**overrides: object) -> AccountLedgerRequest:
    values: dict[str, object] = {
        "account_ledger_id": "account-after-first-broker-m3d",
        "parent_broker_run_id": "first-broker-m3c",
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return AccountLedgerRequest.model_validate(values)


def test_buys_update_cash_cost_positions_and_t1_locks_together() -> None:
    opening = _empty_snapshot(cash_fen=10_000_000)
    outcomes = _outcomes(
        [
            _fill(1, "AAA", "BUY", 1_000, gross=1_000_000, commission=500),
            _fill(2, "BBB", "BUY", 500, gross=1_000_000, commission=500),
        ]
    )

    computed = _apply_account_ledger(
        request=request(),
        opening=opening,
        outcomes=outcomes,
        execution_date=EXECUTION_DATE,
        next_settlement_date=NEXT_SESSION,
        expected_ending_cash_fen=7_999_000,
    )
    positions = computed.positions.set_index("listing_id")

    assert computed.snapshot.cash_fen == 7_999_000
    assert positions.loc["AAA", "quantity"] == 1_000
    assert positions.loc["AAA", "sellable_quantity"] == 0
    assert positions.loc["AAA", "locked_quantity"] == 1_000
    assert positions.loc["AAA", "cost_basis_fen"] == 1_000_500
    assert positions.loc["BBB", "cost_basis_fen"] == 1_000_500
    assert computed.metrics.ending_cost_basis_fen == 2_001_000
    assert computed.metrics.locked_quantity == 1_500
    assert computed.metrics.next_settlement_date == NEXT_SESSION
    assert len(computed.pending_settlements) == 2
    assert computed.cash_ledger.iloc[-1]["cash_after_fen"] == 7_999_000


def test_real_m3c_fills_produce_complete_first_account_state() -> None:
    outcomes = _outcomes(
        [
            _fill(
                1,
                "SSE:600176:19990422",
                "BUY",
                14_900,
                gross=18_788_900,
                commission=5_637,
            ),
            _fill(
                2,
                "SZSE:002938:20180918",
                "BUY",
                6_800,
                gross=18_856_400,
                commission=5_657,
            ),
            _fill(
                3,
                "SSE:601838:20180131",
                "BUY",
                12_000,
                gross=18_948_000,
                commission=5_684,
            ),
            _fill(
                4,
                "SSE:601766:20080818",
                "BUY",
                26_800,
                gross=18_947_600,
                commission=5_684,
            ),
            _fill(
                5,
                "SSE:600309:20010105",
                "BUY",
                2_100,
                gross=18_805_500,
                commission=5_642,
            ),
        ]
    )

    computed = _apply_account_ledger(
        request=request(),
        opening=_empty_snapshot(cash_fen=100_000_000),
        outcomes=outcomes,
        execution_date=EXECUTION_DATE,
        next_settlement_date=NEXT_SESSION,
        expected_ending_cash_fen=5_625_296,
    )

    assert computed.snapshot.cash_fen == 5_625_296
    assert len(computed.snapshot.positions) == 5
    assert computed.metrics.bought_quantity == 62_600
    assert computed.metrics.locked_quantity == 62_600
    assert computed.metrics.ending_cost_basis_fen == 94_374_704
    assert computed.positions["sellable_quantity"].eq(0).all()
    assert int(computed.pending_settlements["quantity"].sum()) == 62_600


def test_next_session_release_and_partial_sell_preserve_cost_and_realized_pnl() -> None:
    opening = AccountStateSnapshot(
        account_ledger_id="prior-ledger-m3d",
        account_id="paper-account",
        as_of_date=EXECUTION_DATE,
        cash_fen=100_000,
        positions=(
            LedgerPosition(
                listing_id="AAA",
                symbol="AAA.SH",
                quantity=1_000,
                sellable_quantity=0,
                locked_quantity=1_000,
                cost_basis_fen=1_000_500,
            ),
        ),
        pending_settlements=(
            PendingSettlement(
                listing_id="AAA",
                symbol="AAA.SH",
                quantity=1_000,
                available_on_date=NEXT_SESSION,
                source_broker_run_id="first-broker-m3c",
                source_order_sequence=1,
            ),
        ),
        applied_broker_run_ids=("first-broker-m3c",),
    )
    outcomes = _outcomes(
        [
            _fill(
                1,
                "AAA",
                "SELL",
                400,
                gross=480_000,
                commission=500,
                stamp_tax=500,
                broker_run_id="second-broker-m3c",
                execution_date=NEXT_SESSION,
            )
        ]
    )

    computed = _apply_account_ledger(
        request=request(
            account_ledger_id="account-after-second-broker-m3d",
            parent_broker_run_id="second-broker-m3c",
            parent_account_ledger_id="prior-ledger-m3d",
        ),
        opening=opening,
        outcomes=outcomes,
        execution_date=NEXT_SESSION,
        next_settlement_date=date(2024, 1, 11),
        expected_ending_cash_fen=579_000,
    )
    position = computed.snapshot.positions[0]
    entries = computed.position_ledger

    assert list(entries["entry_type"]) == ["T1_RELEASE", "FILL"]
    assert position.quantity == 600
    assert position.sellable_quantity == 600
    assert position.locked_quantity == 0
    assert position.cost_basis_fen == 600_300
    assert computed.metrics.released_quantity == 1_000
    assert computed.metrics.current_realized_pnl_fen == 78_800
    assert computed.snapshot.cumulative_realized_pnl_fen == 78_800
    assert computed.pending_settlements.empty


def test_account_projection_unlocks_without_mutating_source_snapshot() -> None:
    source = AccountStateSnapshot(
        account_ledger_id="prior-ledger-m3d",
        account_id="paper-account",
        as_of_date=EXECUTION_DATE,
        cash_fen=100_000,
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
                available_on_date=NEXT_SESSION,
                source_broker_run_id="first-broker-m3c",
                source_order_sequence=1,
            ),
        ),
    )

    projected = account_snapshot_for_date(source, as_of_date=NEXT_SESSION)

    assert projected.positions[0].sellable_quantity == 100
    assert source.positions[0].sellable_quantity == 0
    assert source.pending_settlements[0].quantity == 100


def test_non_fills_create_no_cash_or_position_mutation() -> None:
    opening = _empty_snapshot(cash_fen=1_000_000)
    outcomes = _outcomes([_rejection(1, "AAA")])

    computed = _apply_account_ledger(
        request=request(),
        opening=opening,
        outcomes=outcomes,
        execution_date=EXECUTION_DATE,
        next_settlement_date=NEXT_SESSION,
        expected_ending_cash_fen=1_000_000,
    )

    assert computed.cash_ledger.empty
    assert computed.position_ledger.empty
    assert computed.positions.empty
    assert computed.metrics.filled_orders == 0
    assert computed.snapshot.applied_broker_run_ids == ("first-broker-m3c",)


def test_duplicate_broker_application_is_rejected() -> None:
    opening = _empty_snapshot(cash_fen=1_000_000, applied_broker_run_ids=("first-broker-m3c",))

    with pytest.raises(AccountLedgerError) as captured:
        _apply_account_ledger(
            request=request(),
            opening=opening,
            outcomes=_outcomes([_rejection(1, "AAA")]),
            execution_date=EXECUTION_DATE,
            next_settlement_date=NEXT_SESSION,
        )
    assert captured.value.code == "BROKER_ALREADY_APPLIED"


def test_sell_cannot_exceed_the_sellable_position() -> None:
    opening = AccountStateSnapshot(
        account_ledger_id="prior-ledger-m3d",
        account_id="paper-account",
        as_of_date=date(2024, 1, 8),
        cash_fen=100_000,
        positions=(
            LedgerPosition(
                listing_id="AAA",
                symbol="AAA.SH",
                quantity=100,
                sellable_quantity=100,
                locked_quantity=0,
                cost_basis_fen=100_000,
            ),
        ),
    )

    with pytest.raises(AccountLedgerError) as captured:
        _apply_account_ledger(
            request=request(parent_account_ledger_id="prior-ledger-m3d"),
            opening=opening,
            outcomes=_outcomes([_fill(1, "AAA", "SELL", 200, gross=200_000, commission=500)]),
            execution_date=EXECUTION_DATE,
            next_settlement_date=NEXT_SESSION,
        )
    assert captured.value.code == "LEDGER_POSITION_DEFICIT"


def test_full_sell_removes_position_and_realizes_net_profit() -> None:
    opening = AccountStateSnapshot(
        account_ledger_id="prior-ledger-m3d",
        account_id="paper-account",
        as_of_date=date(2024, 1, 8),
        cash_fen=0,
        positions=(
            LedgerPosition(
                listing_id="AAA",
                symbol="AAA.SH",
                quantity=100,
                sellable_quantity=100,
                locked_quantity=0,
                cost_basis_fen=100_000,
            ),
        ),
    )

    computed = _apply_account_ledger(
        request=request(parent_account_ledger_id="prior-ledger-m3d"),
        opening=opening,
        outcomes=_outcomes(
            [
                _fill(
                    1,
                    "AAA",
                    "SELL",
                    100,
                    gross=120_000,
                    commission=500,
                    stamp_tax=500,
                )
            ]
        ),
        execution_date=EXECUTION_DATE,
        next_settlement_date=NEXT_SESSION,
        expected_ending_cash_fen=119_000,
    )

    assert computed.snapshot.positions == ()
    assert computed.positions.empty
    assert computed.metrics.ending_cost_basis_fen == 0
    assert computed.metrics.current_realized_pnl_fen == 19_000


def test_nonempty_bootstrap_requires_a_parent_cost_ledger(tmp_path: Path) -> None:
    builder = AccountLedgerBuilder(
        broker_root=tmp_path,
        order_root=tmp_path,
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        account_root=tmp_path,
        output_root=tmp_path,
    )
    order_plan = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                account=AccountSnapshot(
                    account_id="paper-account",
                    as_of_date=date(2024, 1, 8),
                    cash_fen=100_000,
                    positions=(
                        PositionSnapshot(listing_id="AAA", quantity=100, sellable_quantity=100),
                    ),
                )
            )
        )
    )

    with pytest.raises(AccountLedgerError) as captured:
        builder._load_parent(request=request(), order_plan=order_plan)
    assert captured.value.code == "OPENING_COST_BASIS_REQUIRED"


def test_broker_and_ledger_cash_must_match() -> None:
    with pytest.raises(AccountLedgerError) as captured:
        _apply_account_ledger(
            request=request(),
            opening=_empty_snapshot(cash_fen=2_000_000),
            outcomes=_outcomes([_fill(1, "AAA", "BUY", 100, gross=100_000, commission=500)]),
            execution_date=EXECUTION_DATE,
            next_settlement_date=NEXT_SESSION,
            expected_ending_cash_fen=1,
        )
    assert captured.value.code == "BROKER_CASH_MISMATCH"


def test_cost_allocation_rounds_half_up_and_conserves_the_remainder() -> None:
    allocated = _allocate_cost_basis(cost_basis_fen=1_000_001, quantity_before=3, sold_quantity=2)

    assert allocated == 666_667
    assert 1_000_001 - allocated == 333_334


def test_snapshot_requires_pending_quantity_to_equal_locked_quantity() -> None:
    with pytest.raises(ValidationError, match="pending settlement quantity"):
        AccountStateSnapshot(
            account_ledger_id="invalid-ledger-m3d",
            account_id="paper-account",
            as_of_date=EXECUTION_DATE,
            cash_fen=100_000,
            positions=(
                LedgerPosition(
                    listing_id="AAA",
                    symbol="AAA.SH",
                    quantity=100,
                    sellable_quantity=0,
                    locked_quantity=100,
                    cost_basis_fen=100_000,
                ),
            ),
        )


def _empty_snapshot(
    *, cash_fen: int, applied_broker_run_ids: tuple[str, ...] = ()
) -> AccountStateSnapshot:
    return AccountStateSnapshot(
        account_ledger_id="bootstrap-paper-account",
        account_id="paper-account",
        as_of_date=date(2024, 1, 8),
        cash_fen=cash_fen,
        applied_broker_run_ids=applied_broker_run_ids,
    )


def _outcomes(rows: list[dict[str, object]]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _fill(
    sequence: int,
    listing_id: str,
    side: str,
    quantity: int,
    *,
    gross: int,
    commission: int,
    stamp_tax: int = 0,
    broker_run_id: str = "first-broker-m3c",
    execution_date: date = EXECUTION_DATE,
) -> dict[str, object]:
    fees = commission + stamp_tax
    cash_delta = gross - fees if side == "SELL" else -(gross + fees)
    return {
        "broker_run_id": broker_run_id,
        "execution_date": execution_date,
        "sequence": sequence,
        "listing_id": listing_id,
        "symbol": f"{listing_id}.SH",
        "side": side,
        "order_quantity": quantity,
        "status": "FILLED",
        "gross_notional_fen": gross,
        "commission_fen": commission,
        "stamp_tax_fen": stamp_tax,
        "total_fees_fen": fees,
        "cash_delta_fen": cash_delta,
    }


def _rejection(sequence: int, listing_id: str) -> dict[str, object]:
    return {
        "broker_run_id": "first-broker-m3c",
        "execution_date": EXECUTION_DATE,
        "sequence": sequence,
        "listing_id": listing_id,
        "symbol": f"{listing_id}.SH",
        "side": "BUY",
        "order_quantity": 100,
        "status": "REJECTED",
        "gross_notional_fen": 0,
        "commission_fen": 0,
        "stamp_tax_fen": 0,
        "total_fees_fen": 0,
        "cash_delta_fen": 0,
    }
