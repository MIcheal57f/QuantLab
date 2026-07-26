from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd

from ashare_quant.execution.broker import (
    BrokerSimulationRequest,
    ExecutionStatus,
    _simulate_orders,
)
from tests.integration.data.test_research_sample import COMMIT

EXECUTION_DATE = date(2024, 1, 9)


def request(**overrides: object) -> BrokerSimulationRequest:
    values: dict[str, object] = {
        "broker_run_id": "first-broker-m3c",
        "parent_order_plan_id": "first-orders-m3b",
        "parent_price_limit_id": "sample-2024-limits-m3c",
        "slippage_bps": 5,
        "commission_bps": 3,
        "minimum_commission_fen": 500,
        "sell_stamp_tax_bps": 5,
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return BrokerSimulationRequest.model_validate(values)


def test_sells_execute_before_buys_and_fees_use_integer_fen() -> None:
    orders = _orders(
        [
            _order(1, "SELL", "SELL", 1_000),
            _order(2, "BUY", "BUY", 800),
        ]
    )
    computed = _simulate_orders(
        request=request(),
        order_plan=_order_plan(orders, cash_fen=100_000),
        price_limits=_price_limits([_limit("SELL"), _limit("BUY")]),
        bars=_bars([_bar("SELL"), _bar("BUY")]),
        daily_status=_statuses([_status("SELL"), _status("BUY")]),
        execution_date=EXECUTION_DATE,
    )
    outcomes = computed.outcomes.set_index("listing_id")

    assert outcomes.loc["SELL", "fill_price"] == 10.0
    assert outcomes.loc["SELL", "gross_notional_fen"] == 1_000_000
    assert outcomes.loc["SELL", "commission_fen"] == 500
    assert outcomes.loc["SELL", "stamp_tax_fen"] == 500
    assert outcomes.loc["BUY", "fill_price"] == 10.01
    assert outcomes.loc["BUY", "gross_notional_fen"] == 800_800
    assert outcomes.loc["BUY", "commission_fen"] == 500
    assert computed.metrics.total_fees_fen == 1_500
    assert computed.metrics.provisional_cash_after_fills_fen == 297_700


def test_slippage_is_capped_by_observed_daily_range() -> None:
    computed = _simulate_orders(
        request=request(slippage_bps=100),
        order_plan=_order_plan(_orders([_order(1, "BUY", "BUY", 100)])),
        price_limits=_price_limits([_limit("BUY")]),
        bars=_bars([_bar("BUY", high=10.03)]),
        daily_status=_statuses([_status("BUY")]),
        execution_date=EXECUTION_DATE,
    )

    assert computed.outcomes.iloc[0]["fill_price"] == 10.03


def test_execution_rejections_are_structured_and_do_not_change_cash() -> None:
    orders = _orders(
        [
            _order(1, "UPSTREAM", "BUY", 100, status="REJECTED", reason="PLAN_REJECTED"),
            _order(2, "SUSPENDED", "BUY", 100),
            _order(3, "LIMIT_UP", "BUY", 100),
            _order(4, "LIMIT_DOWN", "SELL", 100),
            _order(5, "NO_LIMIT", "BUY", 100),
        ]
    )
    statuses = _statuses(
        [
            _status("UPSTREAM"),
            _status("SUSPENDED", is_suspended=True),
            _status("LIMIT_UP"),
            _status("LIMIT_DOWN"),
            _status("NO_LIMIT"),
        ]
    )
    bars = _bars(
        [
            _bar("UPSTREAM"),
            _bar("LIMIT_UP", open_price=11.0),
            _bar("LIMIT_DOWN", open_price=9.0),
            _bar("NO_LIMIT"),
        ]
    )
    limits = _price_limits(
        [_limit("LIMIT_UP"), _limit("LIMIT_DOWN"), _limit("NO_LIMIT", status="UNSUPPORTED")]
    )

    computed = _simulate_orders(
        request=request(),
        order_plan=_order_plan(orders),
        price_limits=limits,
        bars=bars,
        daily_status=statuses,
        execution_date=EXECUTION_DATE,
    )
    outcomes = computed.outcomes.set_index("listing_id")

    assert outcomes.loc["UPSTREAM", "status"] == ExecutionStatus.SKIPPED
    assert outcomes.loc["UPSTREAM", "reason"] == "UPSTREAM_PLAN_REJECTED"
    assert outcomes.loc["SUSPENDED", "reason"] == "SUSPENDED"
    assert outcomes.loc["LIMIT_UP", "reason"] == "LIMIT_UP_BUY_BLOCKED"
    assert outcomes.loc["LIMIT_DOWN", "reason"] == "LIMIT_DOWN_SELL_BLOCKED"
    assert outcomes.loc["NO_LIMIT", "reason"] == "PRICE_LIMIT_UNAVAILABLE"
    assert outcomes["cash_delta_fen"].eq(0).all()
    assert computed.metrics.provisional_cash_after_fills_fen == 100_000_000


def test_buy_is_rejected_when_fees_exceed_available_cash() -> None:
    computed = _simulate_orders(
        request=request(),
        order_plan=_order_plan(_orders([_order(1, "BUY", "BUY", 100)]), cash_fen=100_000),
        price_limits=_price_limits([_limit("BUY")]),
        bars=_bars([_bar("BUY")]),
        daily_status=_statuses([_status("BUY")]),
        execution_date=EXECUTION_DATE,
    )

    outcome = computed.outcomes.iloc[0]
    assert outcome["status"] == ExecutionStatus.REJECTED
    assert outcome["reason"] == "INSUFFICIENT_CASH_AFTER_COSTS"
    assert computed.metrics.provisional_cash_after_fills_fen == 100_000


def _order_plan(orders: pd.DataFrame, cash_fen: int = 100_000_000) -> SimpleNamespace:
    return SimpleNamespace(
        order_intents=orders,
        manifest=SimpleNamespace(
            request=SimpleNamespace(account=SimpleNamespace(cash_fen=cash_fen))
        ),
    )


def _price_limits(rows: list[dict[str, object]]) -> SimpleNamespace:
    return SimpleNamespace(price_limits=pd.DataFrame(rows))


def _orders(rows: list[dict[str, object]]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _order(
    sequence: int,
    listing_id: str,
    side: str,
    quantity: int,
    *,
    status: str = "PLANNED",
    reason: str | None = None,
) -> dict[str, object]:
    return {
        "order_plan_id": "first-orders-m3b",
        "execution_date": EXECUTION_DATE,
        "sequence": sequence,
        "listing_id": listing_id,
        "symbol": f"{listing_id}.SH",
        "side": side,
        "order_quantity": quantity,
        "status": status,
        "reason": reason,
    }


def _bar(
    listing_id: str,
    *,
    open_price: float = 10.0,
    high: float = 10.5,
    low: float = 9.5,
) -> dict[str, object]:
    return {
        "listing_id": listing_id,
        "trading_date": EXECUTION_DATE,
        "open": open_price,
        "high": high,
        "low": low,
    }


def _bars(rows: list[dict[str, object]]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _status(listing_id: str, *, is_suspended: bool = False) -> dict[str, object]:
    return {
        "listing_id": listing_id,
        "trading_date": EXECUTION_DATE,
        "is_suspended": is_suspended,
    }


def _statuses(rows: list[dict[str, object]]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _limit(listing_id: str, *, status: str = "SUPPORTED") -> dict[str, object]:
    return {
        "listing_id": listing_id,
        "trading_date": EXECUTION_DATE,
        "status": status,
        "limit_up": 11.0,
        "limit_down": 9.0,
        "price_tick": 0.01,
    }
