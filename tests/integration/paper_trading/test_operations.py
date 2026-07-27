from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_quant.paper_trading.operations as operations_module
from ashare_quant.paper_trading.daily_run import DailyPaperReport, DailyRunStateSnapshot
from ashare_quant.paper_trading.operations import (
    DailyOperationsBuilder,
    DailyOperationsError,
    DailyOperationsRequest,
    NextAction,
    load_bound_daily_operations,
)

TRADING_DATE = date(2024, 1, 9)
CREATED_AT = datetime(2026, 7, 27, 9, 0, tzinfo=UTC)


def test_operations_publication_is_idempotent_and_detects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "output"
    daily = _daily(output_root)
    state_path = output_root / "paper_run_journals" / "paper-20240109-m4c" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        DailyRunStateSnapshot(
            daily_run_id="paper-20240109-m4c",
            request_hash="b" * 64,
            state="PUBLISHED",
            last_completed_state="PUBLISHED",
            attempt=1,
            updated_at=CREATED_AT,
        ).canonical_json()
        + "\n",
        encoding="utf-8",
    )
    calls = {"daily": 0}

    class FakeDailyBuilder:
        def __init__(self, **_: object) -> None:
            pass

        def run(self, _: object) -> SimpleNamespace:
            calls["daily"] += 1
            return SimpleNamespace(
                idempotent_reuse=calls["daily"] > 1,
                state_path=state_path,
            )

    monkeypatch.setattr(operations_module, "DailyPaperRunBuilder", FakeDailyBuilder)
    monkeypatch.setattr(
        operations_module,
        "load_bound_daily_paper_run",
        lambda **_: daily,
    )
    builder = _builder(tmp_path, output_root)
    request = _request()

    first = builder.run(request)
    second = builder.run(request)
    bound = load_bound_daily_operations(
        operations_root=output_root,
        operations_id=request.operations_id,
    )

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert second.daily_run_reused
    assert bound.report.next_action is NextAction.ADVANCE_NEXT_SESSION
    assert bound.alerts.empty
    assert bound.reconciliation.empty
    assert calls["daily"] == 2

    with first.alerts_path.open("ab") as handle:
        handle.write(b"tampered")
    with pytest.raises(DailyOperationsError) as captured:
        builder.run(request)
    assert captured.value.code == "DAILY_OPERATIONS_FILE_CHANGED"


def _request() -> DailyOperationsRequest:
    return DailyOperationsRequest(
        operations_id="ops-20240109-m4c",
        daily_run_id="paper-20240109-m4c",
        trading_date=TRADING_DATE,
        parent_sample_id="paper-sample",
        parent_price_limit_id="paper-limits",
        account_id="paper-account",
        initial_cash_fen=1_000_000,
        code_commit="a" * 40,
    )


def _builder(tmp_path: Path, output_root: Path) -> DailyOperationsBuilder:
    return DailyOperationsBuilder(
        target_root=tmp_path,
        order_root=output_root,
        price_limit_root=tmp_path,
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        account_root=output_root,
        daily_run_root=output_root,
        output_root=output_root,
        clock=lambda: CREATED_AT,
    )


def _daily(output_root: Path) -> SimpleNamespace:
    daily_id = "paper-20240109-m4c"
    manifest_path = output_root / "paper_daily_runs" / daily_id / "manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text("daily-manifest", encoding="utf-8")
    report = DailyPaperReport(
        daily_run_id=daily_id,
        trading_date=TRADING_DATE,
        account_id="paper-account",
        account_ledger_id="bootstrap-paper-account",
        account_updated=False,
        signal_status="NONE",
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
    reconciliation = pd.DataFrame(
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
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(daily_run_id=daily_id),
            content_hash=lambda: "c" * 64,
        ),
        manifest_path=manifest_path,
        report=report,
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
        reconciliation=reconciliation,
    )
