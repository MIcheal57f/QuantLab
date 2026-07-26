from __future__ import annotations

from datetime import date

import pandas as pd

from ashare_quant.execution.order_plan import (
    AccountSnapshot,
    OrderIntentStatus,
    OrderPlanRequest,
    PositionSnapshot,
    _compute_order_plan,
)
from tests.integration.data.test_research_sample import COMMIT


def request(**overrides: object) -> OrderPlanRequest:
    values: dict[str, object] = {
        "order_plan_id": "first-orders-m3b",
        "parent_target_portfolio_id": "three-factor-top2-m3a",
        "rebalance_date": date(2024, 1, 8),
        "account": {
            "account_id": "paper-account",
            "as_of_date": date(2024, 1, 8),
            "cash_fen": 100_000_000,
            "positions": (),
        },
        "lot_size": 100,
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return OrderPlanRequest.model_validate(values)


def test_initial_cash_account_sizes_targets_in_round_lots() -> None:
    computed = _compute_order_plan(
        request=request(),
        target_positions=_targets(),
        prices=_prices(),
        execution_date=date(2024, 1, 9),
    )
    orders = computed.orders.set_index("listing_id")

    assert orders.loc["AAA", "target_quantity"] == 45_000
    assert orders.loc["BBB", "target_quantity"] == 22_500
    assert orders["order_quantity"].mod(100).eq(0).all()
    assert computed.metrics.estimated_buy_notional_fen == 90_000_000
    assert computed.metrics.projected_cash_before_costs_fen == 10_000_000
    assert computed.metrics.execution_date == date(2024, 1, 9)


def test_unsellable_position_is_rejected_with_structured_reason() -> None:
    account = AccountSnapshot(
        account_id="paper-account",
        as_of_date=date(2024, 1, 8),
        cash_fen=100_000_000,
        positions=(PositionSnapshot(listing_id="CCC", quantity=1_000, sellable_quantity=0),),
    )

    computed = _compute_order_plan(
        request=request(account=account),
        target_positions=_targets(),
        prices=_prices(),
        execution_date=date(2024, 1, 9),
    )
    rejected = computed.orders.loc[computed.orders["listing_id"] == "CCC"].iloc[0]

    assert rejected["status"] == OrderIntentStatus.REJECTED
    assert rejected["reason"] == "INSUFFICIENT_SELLABLE_QUANTITY"
    assert computed.metrics.rejected_orders == 1


def _targets() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "target_portfolio_id": "three-factor-top2-m3a",
                "rebalance_date": date(2024, 1, 8),
                "listing_id": "AAA",
                "symbol": "AAA",
                "score_rank": 1,
                "composite_score": 1.0,
                "target_weight": 0.45,
                "score_available_at": pd.Timestamp("2024-01-08T08:00:00Z"),
            },
            {
                "target_portfolio_id": "three-factor-top2-m3a",
                "rebalance_date": date(2024, 1, 8),
                "listing_id": "BBB",
                "symbol": "BBB",
                "score_rank": 2,
                "composite_score": 0.5,
                "target_weight": 0.45,
                "score_available_at": pd.Timestamp("2024-01-08T08:00:00Z"),
            },
        ]
    )


def _prices() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "listing_id": ["AAA", "BBB", "CCC"],
            "close": [10.0, 20.0, 15.0],
            "symbol": ["AAA", "BBB", "CCC"],
        }
    )
