from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from pydantic import ValidationError

from ashare_quant.execution.account_ledger import AccountStateSnapshot, LedgerPosition
from ashare_quant.execution.order_plan import AccountSnapshot
from ashare_quant.execution.pretrade_risk import PreTradeRiskPolicy
from ashare_quant.paper_trading.daily_run import (
    DailyPaperRunBuilder,
    DailyPaperRunRequest,
    ReconciliationStatus,
    RiskPolicy,
    RiskStatus,
    SignalStatus,
    _compute_risk_checks,
    _reconcile_positions,
)
from ashare_quant.valuation import value_account_at_close

TRADING_DATE = date(2024, 1, 9)


def test_parent_account_requires_parent_daily_run() -> None:
    with pytest.raises(ValidationError):
        _request(parent_account_ledger_id="prior-account-ledger")


def test_risk_enabled_incoming_order_requires_risk_artifact() -> None:
    with pytest.raises(ValidationError):
        _request(
            incoming_order_plan_id="prior-orders-m4b",
            pretrade_risk_enabled=True,
        )


def test_disabled_risk_rejects_non_default_hidden_policy() -> None:
    with pytest.raises(ValidationError):
        _request(
            pretrade_risk_policy=PreTradeRiskPolicy(maximum_single_order_notional_fen=1_000_000)
        )


def test_risk_checks_record_cash_concentration_and_drawdown_breaches() -> None:
    snapshot = AccountStateSnapshot(
        account_ledger_id="paper-account-ledger",
        account_id="paper-account",
        as_of_date=TRADING_DATE,
        cash_fen=50_000,
        positions=(
            LedgerPosition(
                listing_id="AAA",
                symbol="AAA.SH",
                quantity=100,
                sellable_quantity=100,
                locked_quantity=0,
                cost_basis_fen=950_000,
            ),
        ),
    )
    valuation = value_account_at_close(
        snapshot=snapshot,
        valuation_date=TRADING_DATE,
        initial_cash_fen=1_000_000,
        current_closes={"AAA": Decimal("95")},
        fallback_closes={},
    )

    checks = _compute_risk_checks(
        daily_run_id="paper-20240109-m4a",
        valuation=valuation,
        policy=RiskPolicy(
            minimum_cash_weight=0.10,
            maximum_single_position_weight=0.50,
            maximum_position_count=10,
            maximum_drawdown=0.10,
        ),
        previous_high_water_fen=1_200_000,
    ).set_index("check_name")

    assert checks.loc["MINIMUM_CASH_WEIGHT", "status"] == RiskStatus.BREACH.value
    assert checks.loc["MAXIMUM_SINGLE_POSITION_WEIGHT", "status"] == RiskStatus.BREACH.value
    assert checks.loc["MAXIMUM_DRAWDOWN", "status"] == RiskStatus.BREACH.value
    assert checks.loc["PNL_CONSERVATION", "status"] == RiskStatus.PASS.value


def test_post_trade_risk_breach_blocks_next_signal_order(tmp_path: Path) -> None:
    builder = DailyPaperRunBuilder(
        target_root=tmp_path,
        order_root=tmp_path,
        price_limit_root=tmp_path,
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        account_root=tmp_path,
        daily_run_root=tmp_path,
        output_root=tmp_path,
    )
    request = _request(signal_target_portfolio_id="top1-weekly-m3a")
    snapshot = AccountStateSnapshot(
        account_ledger_id="paper-account-ledger",
        account_id="paper-account",
        as_of_date=TRADING_DATE,
        cash_fen=1_000_000,
    )

    outgoing, outgoing_risk, status = builder._process_signal(
        request=request,
        sample=SimpleNamespace(),
        snapshot=snapshot,
        risk_breaches=1,
    )

    assert outgoing is None
    assert outgoing_risk is None
    assert status is SignalStatus.BLOCKED_BY_RISK


@pytest.mark.parametrize(
    (
        "outcome_status",
        "outcome_reason",
        "order_quantity",
        "actual_quantity",
        "expected_status",
    ),
    [
        ("FILLED", None, 100, 100, ReconciliationStatus.MATCHED),
        ("REJECTED", "SUSPENDED", 100, 0, ReconciliationStatus.EXECUTION_DEVIATION),
        ("FILLED", None, 100, 50, ReconciliationStatus.ACCOUNT_MISMATCH),
        ("FILLED", None, 50, 50, ReconciliationStatus.EXECUTION_DEVIATION),
    ],
)
def test_reconciliation_distinguishes_execution_deviation_from_account_mismatch(
    outcome_status: str,
    outcome_reason: str | None,
    order_quantity: int,
    actual_quantity: int,
    expected_status: ReconciliationStatus,
) -> None:
    incoming = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                account=AccountSnapshot(
                    account_id="paper-account", as_of_date=date(2024, 1, 8), cash_fen=1_000_000
                )
            )
        ),
        order_intents=pd.DataFrame(
            {
                "listing_id": ["AAA"],
                "symbol": ["AAA.SH"],
                "target_quantity": [100],
            }
        ),
    )
    broker = SimpleNamespace(
        execution_outcomes=pd.DataFrame(
            {
                "listing_id": ["AAA"],
                "status": [outcome_status],
                "reason": [outcome_reason],
                "order_quantity": [order_quantity],
                "side": ["BUY"],
            }
        )
    )
    positions = (
        (
            LedgerPosition(
                listing_id="AAA",
                symbol="AAA.SH",
                quantity=actual_quantity,
                sellable_quantity=actual_quantity,
                locked_quantity=0,
                cost_basis_fen=actual_quantity * 1_000,
            ),
        )
        if actual_quantity
        else ()
    )
    snapshot = AccountStateSnapshot(
        account_ledger_id="paper-account-ledger",
        account_id="paper-account",
        as_of_date=TRADING_DATE,
        cash_fen=1_000_000 - actual_quantity * 1_000,
        positions=positions,
    )

    reconciliation = _reconcile_positions(
        daily_run_id="paper-20240109-m4a",
        trading_date=TRADING_DATE,
        incoming=incoming,
        broker=broker,
        snapshot=snapshot,
    )

    assert reconciliation.iloc[0]["status"] == expected_status.value
    if expected_status is ReconciliationStatus.EXECUTION_DEVIATION:
        expected_reason = outcome_reason or "TARGET_NOT_REACHED"
        assert reconciliation.iloc[0]["reason"] == expected_reason


def _request(**overrides: object) -> DailyPaperRunRequest:
    values: dict[str, object] = {
        "daily_run_id": "paper-20240109-m4a",
        "trading_date": TRADING_DATE,
        "parent_sample_id": "paper-sample",
        "parent_price_limit_id": "paper-limits",
        "account_id": "paper-account",
        "initial_cash_fen": 1_000_000,
        "code_commit": "a" * 40,
    }
    values.update(overrides)
    return DailyPaperRunRequest.model_validate(values)
