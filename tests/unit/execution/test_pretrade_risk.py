from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd

from ashare_quant.execution.order_plan import AccountSnapshot, PositionSnapshot
from ashare_quant.execution.pretrade_risk import (
    PreTradeRiskPolicy,
    PreTradeRiskRequest,
    RiskAction,
    _evaluate_pretrade_risk,
)

SIGNAL_DATE = date(2024, 1, 8)
EXECUTION_DATE = date(2024, 1, 9)


def test_single_order_notional_scales_to_board_lot() -> None:
    computed = _evaluate_pretrade_risk(
        request=_request(maximum_single_order_notional_fen=500_000),
        order_plan=_order_plan([_order(quantity=1_000)]),
    )
    decision = computed.risk_decisions.iloc[0]

    assert decision["action"] == RiskAction.SCALE.value
    assert decision["reason"] == "MAXIMUM_SINGLE_ORDER_NOTIONAL"
    assert decision["approved_quantity"] == 500
    assert computed.broker_orders.iloc[0]["order_quantity"] == 500
    assert computed.broker_orders.iloc[0]["status"] == "PLANNED"


def test_disabling_scaling_rejects_the_whole_order() -> None:
    computed = _evaluate_pretrade_risk(
        request=_request(
            maximum_single_order_notional_fen=500_000,
            allow_scaling=False,
        ),
        order_plan=_order_plan([_order(quantity=1_000)]),
    )
    decision = computed.risk_decisions.iloc[0]

    assert decision["action"] == RiskAction.REJECT.value
    assert decision["approved_quantity"] == 0
    assert computed.broker_orders.iloc[0]["status"] == "REJECTED"
    assert computed.broker_orders.iloc[0]["reason"].startswith("PRETRADE_")


def test_sell_is_scaled_to_t1_sellable_quantity() -> None:
    position = PositionSnapshot(listing_id="AAA", quantity=1_000, sellable_quantity=400)
    computed = _evaluate_pretrade_risk(
        request=_request(),
        order_plan=_order_plan(
            [
                _order(
                    side="SELL",
                    current=1_000,
                    target=200,
                    quantity=800,
                    sellable=400,
                )
            ],
            cash_fen=100_000,
            positions=(position,),
            equity_fen=1_100_000,
        ),
    )
    decision = computed.risk_decisions.iloc[0]

    assert decision["action"] == RiskAction.SCALE.value
    assert decision["reason"] == "T1_SELLABLE_QUANTITY"
    assert decision["approved_quantity"] == 400
    assert decision["projected_cash_after_fen"] > 100_000


def test_scaled_sell_is_floored_to_board_lot() -> None:
    position = PositionSnapshot(listing_id="AAA", quantity=1_000, sellable_quantity=450)
    computed = _evaluate_pretrade_risk(
        request=_request(),
        order_plan=_order_plan(
            [
                _order(
                    side="SELL",
                    current=1_000,
                    target=200,
                    quantity=800,
                    sellable=450,
                )
            ],
            cash_fen=100_000,
            positions=(position,),
            equity_fen=1_100_000,
        ),
    )

    assert computed.risk_decisions.iloc[0]["approved_quantity"] == 400


def test_minimum_cash_reserve_scales_later_buy() -> None:
    computed = _evaluate_pretrade_risk(
        request=_request(minimum_projected_cash_weight=0.20),
        order_plan=_order_plan(
            [
                _order(sequence=1, listing_id="AAA", quantity=500),
                _order(sequence=2, listing_id="BBB", price=20.0, quantity=300),
            ]
        ),
    )
    decisions = computed.risk_decisions.set_index("listing_id")

    assert decisions.loc["AAA", "action"] == RiskAction.PASS.value
    assert decisions.loc["BBB", "action"] == RiskAction.SCALE.value
    assert decisions.loc["BBB", "reason"] == "MINIMUM_PROJECTED_CASH"
    assert decisions.loc["BBB", "approved_quantity"] == 100
    assert computed.metrics.projected_cash_fen >= computed.metrics.minimum_cash_fen


def test_single_position_weight_scales_target_to_round_lot() -> None:
    computed = _evaluate_pretrade_risk(
        request=_request(maximum_single_position_weight=0.25),
        order_plan=_order_plan([_order(quantity=500)]),
    )
    decision = computed.risk_decisions.iloc[0]

    assert decision["action"] == RiskAction.SCALE.value
    assert decision["reason"] == "MAXIMUM_SINGLE_POSITION_WEIGHT"
    assert decision["approved_quantity"] == 200


def test_position_count_rejects_new_listing() -> None:
    existing = PositionSnapshot(listing_id="BBB", quantity=100, sellable_quantity=100)
    computed = _evaluate_pretrade_risk(
        request=_request(maximum_position_count=1),
        order_plan=_order_plan([_order(listing_id="AAA")], positions=(existing,)),
    )
    decision = computed.risk_decisions.iloc[0]

    assert decision["action"] == RiskAction.REJECT.value
    assert decision["reason"] == "MAXIMUM_POSITION_COUNT"
    assert decision["approved_quantity"] == 0


def test_sell_proceeds_are_available_to_later_buy() -> None:
    existing = PositionSnapshot(listing_id="AAA", quantity=1_000, sellable_quantity=1_000)
    computed = _evaluate_pretrade_risk(
        request=_request(),
        order_plan=_order_plan(
            [
                _order(
                    sequence=1,
                    listing_id="AAA",
                    side="SELL",
                    current=1_000,
                    target=500,
                    quantity=500,
                ),
                _order(sequence=2, listing_id="BBB", quantity=500),
            ],
            cash_fen=100_000,
            positions=(existing,),
            equity_fen=1_100_000,
        ),
    )

    assert computed.risk_decisions["action"].tolist() == [
        RiskAction.PASS.value,
        RiskAction.PASS.value,
    ]
    assert computed.metrics.projected_cash_fen > 0


def _request(**policy_overrides: object) -> PreTradeRiskRequest:
    policy: dict[str, object] = {
        "maximum_single_order_notional_fen": 2_000_000,
        "minimum_projected_cash_weight": 0.0,
        "maximum_single_position_weight": 1.0,
        "maximum_position_count": 10,
        "slippage_bps": 0,
        "commission_bps": 3,
        "minimum_commission_fen": 500,
        "sell_stamp_tax_bps": 5,
    }
    policy.update(policy_overrides)
    return PreTradeRiskRequest(
        pretrade_risk_id="paper-risk-m4b",
        parent_order_plan_id="paper-orders-m3b",
        policy=PreTradeRiskPolicy.model_validate(policy),
        code_commit="a" * 40,
    )


def _order_plan(
    rows: list[dict[str, object]],
    *,
    cash_fen: int = 1_000_000,
    positions: tuple[PositionSnapshot, ...] = (),
    equity_fen: int = 1_000_000,
) -> SimpleNamespace:
    account = AccountSnapshot(
        account_id="paper-account",
        as_of_date=SIGNAL_DATE,
        cash_fen=cash_fen,
        positions=positions,
    )
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                order_plan_id="paper-orders-m3b",
                lot_size=100,
                account=account,
            ),
            metrics=SimpleNamespace(
                total_equity_fen=equity_fen,
                execution_date=EXECUTION_DATE,
            ),
        ),
        order_intents=pd.DataFrame(rows),
    )


def _order(
    *,
    sequence: int = 1,
    listing_id: str = "AAA",
    side: str = "BUY",
    price: float = 10.0,
    current: int = 0,
    target: int | None = None,
    quantity: int = 100,
    sellable: int | None = None,
    status: str = "PLANNED",
    reason: str | None = None,
) -> dict[str, object]:
    target_quantity = target if target is not None else current + quantity
    return {
        "order_plan_id": "paper-orders-m3b",
        "signal_date": SIGNAL_DATE,
        "execution_date": EXECUTION_DATE,
        "sequence": sequence,
        "listing_id": listing_id,
        "symbol": f"{listing_id}.SH",
        "side": side,
        "current_quantity": current,
        "target_quantity": target_quantity,
        "order_quantity": quantity,
        "sellable_quantity": current if sellable is None else sellable,
        "reference_close": price,
        "estimated_notional_fen": int(price * 100 * quantity),
        "status": status,
        "reason": reason,
    }
