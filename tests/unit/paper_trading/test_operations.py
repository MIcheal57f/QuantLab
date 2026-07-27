from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from pydantic import ValidationError

import ashare_quant.paper_trading.operations as operations_module
from ashare_quant.execution.pretrade_risk import PreTradeRiskPolicy
from ashare_quant.paper_trading.daily_run import (
    DailyPaperReport,
    DailyRunState,
    DailyRunStateSnapshot,
    RiskPolicy,
    SignalStatus,
)
from ashare_quant.paper_trading.operations import (
    DailyOperationsBuilder,
    DailyOperationsRequest,
    NextAction,
    OperationsStatus,
    _compute_operations,
)

TRADING_DATE = date(2024, 1, 9)
CREATED_AT = datetime(2026, 7, 27, 9, 0, tzinfo=UTC)


def test_parent_manifest_resolves_order_risk_and_active_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                risk_policy=RiskPolicy(minimum_cash_weight=0.10),
                pretrade_risk_policy=PreTradeRiskPolicy(
                    maximum_single_order_notional_fen=10_000_000
                ),
            ),
            outgoing_order_plan=SimpleNamespace(artifact_id="parent-orders-m4b"),
            outgoing_pretrade_risk=SimpleNamespace(artifact_id="parent-risk-m4b"),
            account_ledger=SimpleNamespace(artifact_id="parent-account-m4b"),
        )
    )
    monkeypatch.setattr(
        operations_module,
        "load_bound_daily_paper_run",
        lambda **_: parent,
    )

    resolved = _builder(tmp_path)._resolve_daily_request(
        _request(parent_daily_run_id="paper-20240108-m4b")
    )

    assert resolved.incoming_order_plan_id == "parent-orders-m4b"
    assert resolved.incoming_pretrade_risk_id == "parent-risk-m4b"
    assert resolved.parent_account_ledger_id == "parent-account-m4b"
    assert resolved.pretrade_risk_enabled
    assert resolved.risk_policy.minimum_cash_weight == 0.10
    assert resolved.pretrade_risk_policy.maximum_single_order_notional_fen == 10_000_000


def test_explicit_policy_override_does_not_inherit_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                risk_policy=RiskPolicy(minimum_cash_weight=0.10),
                pretrade_risk_policy=PreTradeRiskPolicy(
                    maximum_single_order_notional_fen=10_000_000
                ),
            ),
            outgoing_order_plan=None,
            outgoing_pretrade_risk=None,
            account_ledger=None,
        )
    )
    monkeypatch.setattr(operations_module, "load_bound_daily_paper_run", lambda **_: parent)

    resolved = _builder(tmp_path)._resolve_daily_request(
        _request(
            parent_daily_run_id="paper-20240108-m4b",
            override_parent_policies=True,
        )
    )

    assert resolved.risk_policy == RiskPolicy()
    assert resolved.pretrade_risk_policy == PreTradeRiskPolicy()


def test_parent_policy_change_requires_explicit_override() -> None:
    with pytest.raises(ValidationError):
        _request(
            parent_daily_run_id="paper-20240108-m4b",
            pretrade_risk_policy=PreTradeRiskPolicy(maximum_single_order_notional_fen=10_000_000),
        )


def test_scaled_outgoing_orders_create_actionable_operator_alert() -> None:
    daily = _daily(signal_status=SignalStatus.ORDER_GENERATED)
    outgoing_risk = _risk(
        risk_id="paper-20240109-m4c-risk",
        decisions=[
            {
                "listing_id": "AAA",
                "symbol": "AAA.SH",
                "requested_quantity": 500,
                "approved_quantity": 200,
                "action": "SCALE",
                "reason": "MAXIMUM_SINGLE_ORDER_NOTIONAL",
            }
        ],
        passed=0,
        scaled=1,
        rejected=0,
        requested=500,
        approved=200,
    )

    computed = _compute_operations(
        request=_request(),
        daily=daily,
        state=_state(),
        incoming_risk=None,
        outgoing_risk=outgoing_risk,
        broker=None,
    )

    assert computed.report.operations_status is OperationsStatus.REVIEW_REQUIRED
    assert computed.report.next_action is NextAction.REVIEW_REQUIRED
    assert computed.report.warning_alerts == 1
    assert computed.alerts.iloc[0]["code"] == "PRETRADE_SCALE"
    assert "requested 500, approved 200" in computed.alerts.iloc[0]["message"]


def test_execution_summary_and_reconciliation_deviation_are_not_hidden() -> None:
    incoming_risk = _risk(
        risk_id="paper-20240108-m4c-risk",
        decisions=[],
        passed=0,
        scaled=1,
        rejected=0,
        requested=500,
        approved=200,
    )
    daily = _daily(
        reconciliation=pd.DataFrame(
            [
                {
                    "daily_run_id": "paper-20240109-m4c",
                    "trading_date": TRADING_DATE,
                    "listing_id": "AAA",
                    "symbol": "AAA.SH",
                    "target_quantity": 500,
                    "expected_quantity": 200,
                    "actual_quantity": 200,
                    "target_difference": 300,
                    "account_difference": 0,
                    "status": "EXECUTION_DEVIATION",
                    "reason": "TARGET_NOT_REACHED",
                }
            ]
        )
    )
    broker = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(broker_run_id="paper-20240109-m4c-broker"),
            metrics=SimpleNamespace(
                input_orders=1,
                filled_orders=1,
                rejected_orders=0,
                skipped_orders=0,
                filled_quantity=200,
                gross_buy_notional_fen=200_000,
                gross_sell_notional_fen=0,
                total_fees_fen=500,
            ),
        )
    )

    computed = _compute_operations(
        request=_request(),
        daily=daily,
        state=_state(),
        incoming_risk=incoming_risk,
        outgoing_risk=None,
        broker=broker,
    )

    assert computed.report.incoming_pretrade is not None
    assert computed.report.incoming_pretrade.approved_quantity == 200
    assert computed.report.execution is not None
    assert computed.report.execution.filled_quantity == 200
    assert computed.report.warning_alerts == 1
    assert computed.alerts.iloc[0]["code"] == "EXECUTION_DEVIATION"


def test_post_trade_breach_has_critical_review_action() -> None:
    daily = _daily(signal_status=SignalStatus.BLOCKED_BY_RISK)
    daily.risk_checks.loc[0, ["status", "message"]] = ["BREACH", "Cash is below policy."]

    computed = _compute_operations(
        request=_request(),
        daily=daily,
        state=_state(attempt=2),
        incoming_risk=None,
        outgoing_risk=None,
        broker=None,
    )

    assert computed.report.info_alerts == 1
    assert computed.report.critical_alerts == 1
    assert computed.report.next_action is NextAction.REVIEW_RISK_BREACH
    assert set(computed.alerts["category"]) == {"RECOVERY", "POST_TRADE_RISK"}


def _request(**overrides: object) -> DailyOperationsRequest:
    values: dict[str, object] = {
        "operations_id": "ops-20240109-m4c",
        "daily_run_id": "paper-20240109-m4c",
        "trading_date": TRADING_DATE,
        "parent_sample_id": "paper-sample",
        "parent_price_limit_id": "paper-limits",
        "account_id": "paper-account",
        "initial_cash_fen": 1_000_000,
        "code_commit": "a" * 40,
    }
    values.update(overrides)
    return DailyOperationsRequest.model_validate(values)


def _builder(tmp_path: Path) -> DailyOperationsBuilder:
    return DailyOperationsBuilder(
        target_root=tmp_path,
        order_root=tmp_path,
        price_limit_root=tmp_path,
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        account_root=tmp_path,
        daily_run_root=tmp_path,
        output_root=tmp_path,
        clock=lambda: CREATED_AT,
    )


def _daily(
    *,
    signal_status: SignalStatus = SignalStatus.NONE,
    reconciliation: pd.DataFrame | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        report=_daily_report(signal_status=signal_status),
        risk_checks=pd.DataFrame(
            [
                {
                    "check_name": "MINIMUM_CASH_WEIGHT",
                    "status": "PASS",
                    "listing_id": None,
                    "message": "Cash is within policy.",
                }
            ]
        ),
        reconciliation=(
            reconciliation
            if reconciliation is not None
            else pd.DataFrame(
                columns=[
                    "daily_run_id",
                    "trading_date",
                    "listing_id",
                    "symbol",
                    "target_quantity",
                    "expected_quantity",
                    "actual_quantity",
                    "target_difference",
                    "account_difference",
                    "status",
                    "reason",
                ]
            )
        ),
    )


def _daily_report(*, signal_status: SignalStatus) -> DailyPaperReport:
    return DailyPaperReport(
        daily_run_id="paper-20240109-m4c",
        trading_date=TRADING_DATE,
        account_id="paper-account",
        account_ledger_id="paper-account-ledger",
        account_updated=False,
        signal_status=signal_status,
        overall_status="PASS",
        initial_cash_fen=1_000_000,
        previous_equity_fen=1_000_000,
        cash_fen=1_000_000,
        market_value_fen=0,
        total_equity_fen=1_000_000,
        high_water_mark_fen=1_000_000,
        daily_return=0.0,
        cumulative_return=0.0,
        drawdown=0.0,
        position_count=0,
        total_quantity=0,
        sellable_quantity=0,
        locked_quantity=0,
        cost_basis_fen=0,
        realized_pnl_fen=0,
        unrealized_pnl_fen=0,
        total_pnl_fen=0,
        input_orders=0,
        filled_orders=0,
        rejected_orders=0,
        skipped_orders=0,
        trading_cost_fen=0,
        risk_breaches=0,
        target_deviations=0,
        account_mismatches=0,
    )


def _state(*, attempt: int = 1) -> DailyRunStateSnapshot:
    return DailyRunStateSnapshot(
        daily_run_id="paper-20240109-m4c",
        request_hash="b" * 64,
        state=DailyRunState.PUBLISHED,
        last_completed_state=DailyRunState.PUBLISHED,
        attempt=attempt,
        updated_at=CREATED_AT,
    )


def _risk(
    *,
    risk_id: str,
    decisions: list[dict[str, object]],
    passed: int,
    scaled: int,
    rejected: int,
    requested: int,
    approved: int,
) -> SimpleNamespace:
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(pretrade_risk_id=risk_id),
            metrics=SimpleNamespace(
                input_orders=passed + scaled + rejected,
                passed_orders=passed,
                scaled_orders=scaled,
                rejected_orders=rejected,
                requested_quantity=requested,
                approved_quantity=approved,
                projected_cash_fen=500_000,
            ),
        ),
        risk_decisions=pd.DataFrame(decisions),
    )
