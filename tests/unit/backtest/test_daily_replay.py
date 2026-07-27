from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from ashare_quant.backtest.daily_replay import (
    BacktestError,
    BacktestRequest,
    _compute_backtest,
    _ReplayCycle,
)
from ashare_quant.execution.account_ledger import (
    AccountStateSnapshot,
    LedgerPosition,
    PendingSettlement,
)

START = date(2024, 1, 8)
EXECUTION = date(2024, 1, 9)
END = date(2024, 1, 10)


def request(**overrides: object) -> BacktestRequest:
    values: dict[str, object] = {
        "backtest_id": "top1-daily-replay-m3e",
        "parent_target_portfolio_id": "top1-weekly-m3a",
        "parent_price_limit_id": "sample-limits-m3c",
        "account_id": "paper-account",
        "initial_cash_fen": 1_000_000,
        "analysis_start": START,
        "analysis_end": END,
        "code_commit": "a" * 40,
    }
    values.update(overrides)
    return BacktestRequest.model_validate(values)


def test_daily_replay_marks_close_carries_suspension_and_releases_t1() -> None:
    computed = _compute_backtest(
        request=request(),
        sample=_sample(
            pd.DataFrame(
                {
                    "listing_id": ["AAA"],
                    "trading_date": [EXECUTION],
                    "close": [10.0],
                }
            )
        ),
        cycles=(_cycle(),),
    )
    values = computed.daily_values.set_index("trading_date")
    positions = computed.daily_positions.set_index(["trading_date", "listing_id"])

    assert values.loc[START, "total_equity_fen"] == 1_000_000
    assert values.loc[EXECUTION, "market_value_fen"] == 100_000
    assert values.loc[EXECUTION, "total_equity_fen"] == 999_500
    assert values.loc[EXECUTION, "daily_return"] == pytest.approx(-0.0005)
    assert values.loc[EXECUTION, "turnover"] == pytest.approx(0.1)
    assert positions.loc[(EXECUTION, "AAA"), "mark_price_source"] == "CLOSE"
    assert positions.loc[(EXECUTION, "AAA"), "locked_quantity"] == 100
    assert positions.loc[(END, "AAA"), "mark_price_source"] == "LAST_CLOSE_CARRY_FORWARD"
    assert positions.loc[(END, "AAA"), "sellable_quantity"] == 100
    assert values.loc[END, "unrealized_pnl_fen"] == -500
    assert values.loc[END, "realized_pnl_fen"] == 0
    assert values.loc[END, "total_pnl_fen"] == -500


def test_performance_metrics_use_daily_equity_and_prior_close_turnover() -> None:
    computed = _compute_backtest(
        request=request(),
        sample=_sample(
            pd.DataFrame(
                {
                    "listing_id": ["AAA", "AAA"],
                    "trading_date": [EXECUTION, END],
                    "close": [10.0, 12.0],
                }
            )
        ),
        cycles=(_cycle(),),
    )

    assert computed.metrics.final_cash_fen == 899_500
    assert computed.metrics.final_market_value_fen == 120_000
    assert computed.metrics.final_equity_fen == 1_019_500
    assert computed.metrics.total_return == pytest.approx(0.0195)
    assert computed.metrics.max_drawdown == pytest.approx(0.0005)
    assert computed.metrics.total_turnover == pytest.approx(0.1)
    assert computed.metrics.total_trading_cost_fen == 500
    assert computed.metrics.sharpe_ratio is not None
    event = computed.rebalance_events.iloc[0]
    assert event["turnover_denominator_fen"] == 1_000_000


def test_missing_current_or_prior_close_rejects_valuation() -> None:
    bars = pd.DataFrame(columns=["listing_id", "trading_date", "close"])

    with pytest.raises(BacktestError) as captured:
        _compute_backtest(request=request(), sample=_sample(bars), cycles=(_cycle(),))

    assert captured.value.code == "MISSING_VALUATION_PRICE"


def test_broker_and_account_execution_dates_must_match() -> None:
    cycle = _cycle()
    cycle.account.snapshot = cycle.account.snapshot.model_copy(update={"as_of_date": END})

    with pytest.raises(BacktestError) as captured:
        _compute_backtest(
            request=request(),
            sample=_sample(
                pd.DataFrame(
                    {
                        "listing_id": ["AAA"],
                        "trading_date": [EXECUTION],
                        "close": [10.0],
                    }
                )
            ),
            cycles=(cycle,),
        )

    assert captured.value.code == "REPLAY_CYCLE_DATE_MISMATCH"


def _sample(bars: pd.DataFrame) -> SimpleNamespace:
    calendar = pd.DataFrame(
        {
            "exchange": ["SSE", "SSE", "SSE"],
            "calendar_date": [START, EXECUTION, END],
            "is_open": [True, True, True],
        }
    )
    return SimpleNamespace(
        selected_instruments=pd.DataFrame(
            {"listing_id": ["AAA"], "symbol": ["AAA.SH"], "exchange": ["SSE"]}
        ),
        market_version=SimpleNamespace(frames={"trading_calendar": calendar, "bars_daily": bars}),
    )


def _cycle(manifest_root: Path | None = None) -> _ReplayCycle:
    order_id = "top1-daily-replay-m3e-20240108-orders"
    broker_id = "top1-daily-replay-m3e-20240108-broker"
    account_id = "top1-daily-replay-m3e-20240108-account"
    order_path = _child_manifest(manifest_root, "order_plans", order_id, "order")
    broker_path = _child_manifest(manifest_root, "broker_simulations", broker_id, "broker")
    account_path = _child_manifest(manifest_root, "account_ledgers", account_id, "account")
    snapshot = AccountStateSnapshot(
        account_ledger_id=account_id,
        account_id="paper-account",
        as_of_date=EXECUTION,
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
                available_on_date=END,
                source_broker_run_id=broker_id,
                source_order_sequence=1,
            ),
        ),
        applied_broker_run_ids=(broker_id,),
    )
    order = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(order_plan_id=order_id),
            content_hash=lambda: "1" * 64,
        ),
        manifest_path=order_path,
    )
    broker = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(broker_run_id=broker_id),
            metrics=SimpleNamespace(
                execution_date=EXECUTION,
                input_orders=1,
                filled_orders=1,
                rejected_orders=0,
                skipped_orders=0,
                gross_buy_notional_fen=100_000,
                gross_sell_notional_fen=0,
                total_fees_fen=500,
                commission_fen=500,
                stamp_tax_fen=0,
            ),
            content_hash=lambda: "2" * 64,
        ),
        manifest_path=broker_path,
    )
    account = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(account_ledger_id=account_id),
            metrics=SimpleNamespace(ending_cash_fen=899_500, ending_position_count=1),
            content_hash=lambda: "3" * 64,
        ),
        manifest_path=account_path,
        snapshot=snapshot,
    )
    return _ReplayCycle(signal_date=START, order_plan=order, broker=broker, account=account)


def _child_manifest(root: Path | None, kind: str, artifact_id: str, content: str) -> Path:
    if root is None:
        return Path(f"{artifact_id}.json")
    path = root / kind / artifact_id / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path
