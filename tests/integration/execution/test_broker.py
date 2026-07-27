from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_quant.execution.broker as broker_module
from ashare_quant.execution import (
    BrokerSimulationError,
    BrokerSimulator,
    PreTradeRiskPolicy,
    load_bound_broker_simulation,
)
from tests.integration.data.test_research_sample import CREATED_AT
from tests.unit.execution.test_broker import EXECUTION_DATE, request


def test_publication_is_idempotent_and_detects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_hash = "f" * 64
    order_manifest_path = tmp_path / "order-manifest.json"
    order_manifest_path.write_text("order", encoding="utf-8")
    order_plan = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                order_plan_id="first-orders-m3b",
                account=SimpleNamespace(cash_fen=100_000_000),
            ),
            request_hash="a" * 64,
            order_intents_file=SimpleNamespace(sha256="b" * 64),
            parent_market_sample=SimpleNamespace(
                sample_id="shared-sample", manifest_content_hash=sample_hash
            ),
            metrics=SimpleNamespace(execution_date=EXECUTION_DATE),
            content_hash=lambda: "c" * 64,
        ),
        manifest_path=order_manifest_path,
        order_intents=pd.DataFrame(
            {
                "order_plan_id": ["first-orders-m3b"],
                "execution_date": [EXECUTION_DATE],
                "sequence": [1],
                "listing_id": ["SSE:600001:20000101"],
                "symbol": ["600001.SH"],
                "side": ["BUY"],
                "order_quantity": [100],
                "status": ["PLANNED"],
                "reason": [None],
            }
        ),
    )
    limit_manifest_path = tmp_path / "limit-manifest.json"
    limit_manifest_path.write_text("limit", encoding="utf-8")
    price_limits = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(price_limit_id="sample-2024-limits-m3c"),
            request_hash="d" * 64,
            price_limits_file=SimpleNamespace(sha256="e" * 64),
            parent_sample=SimpleNamespace(manifest_content_hash=sample_hash),
            content_hash=lambda: "1" * 64,
        ),
        manifest_path=limit_manifest_path,
        price_limits=pd.DataFrame(
            {
                "listing_id": ["SSE:600001:20000101"],
                "trading_date": [EXECUTION_DATE],
                "status": ["SUPPORTED"],
                "limit_up": [11.0],
                "limit_down": [9.0],
                "price_tick": [0.01],
            }
        ),
    )
    sample = SimpleNamespace(
        manifest=SimpleNamespace(content_hash=lambda: sample_hash),
        market_version=SimpleNamespace(
            frames={
                "daily_status": pd.DataFrame(
                    {
                        "listing_id": ["SSE:600001:20000101"],
                        "trading_date": [EXECUTION_DATE],
                        "is_suspended": [False],
                    }
                ),
                "bars_daily": pd.DataFrame(
                    {
                        "listing_id": ["SSE:600001:20000101"],
                        "trading_date": [EXECUTION_DATE],
                        "open": [10.0],
                        "high": [10.5],
                        "low": [9.5],
                    }
                ),
            }
        ),
    )
    monkeypatch.setattr(broker_module, "load_bound_order_plan", lambda **_: order_plan)
    monkeypatch.setattr(broker_module, "load_bound_price_limits", lambda **_: price_limits)
    monkeypatch.setattr(broker_module, "load_bound_research_sample", lambda **_: sample)
    builder = BrokerSimulator(
        order_root=tmp_path,
        price_limit_root=tmp_path,
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        output_root=tmp_path / "broker",
        clock=lambda: CREATED_AT,
    )

    first = builder.simulate(request())
    second = builder.simulate(request())
    bound = load_bound_broker_simulation(
        broker_root=tmp_path / "broker", broker_run_id=request().broker_run_id
    )
    risk_manifest_path = tmp_path / "risk-manifest.json"
    risk_manifest_path.write_text("risk", encoding="utf-8")
    pretrade_risk = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                pretrade_risk_id="approved-orders-m4b",
                policy=PreTradeRiskPolicy(),
            ),
            request_hash="2" * 64,
            parent_order_plan=SimpleNamespace(manifest_content_hash="c" * 64),
            broker_orders_file=SimpleNamespace(sha256="3" * 64),
            content_hash=lambda: "4" * 64,
        ),
        manifest_path=risk_manifest_path,
        broker_orders=order_plan.order_intents.assign(order_quantity=100),
    )
    monkeypatch.setattr(
        broker_module,
        "load_bound_pretrade_risk",
        lambda **_: pretrade_risk,
    )
    risk_builder = BrokerSimulator(
        order_root=tmp_path,
        risk_root=tmp_path,
        price_limit_root=tmp_path,
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        output_root=tmp_path / "broker-risk",
        clock=lambda: CREATED_AT,
    )
    risk_request = request(
        broker_run_id="risk-approved-broker-m4b",
        parent_pretrade_risk_id="approved-orders-m4b",
    )

    risk_result = risk_builder.simulate(risk_request)

    assert risk_result.manifest.order_input_method == "PRETRADE_RISK_APPROVED_BATCH"
    assert risk_result.manifest.parent_pretrade_risk is not None
    assert risk_result.manifest.metrics.filled_quantity == 100
    with pytest.raises(BrokerSimulationError) as cost_mismatch:
        risk_builder.simulate(
            risk_request.model_copy(
                update={"broker_run_id": "risk-cost-mismatch-m4b", "commission_bps": 4}
            )
        )
    assert cost_mismatch.value.code == "BROKER_RISK_COST_ASSUMPTION_MISMATCH"
    with first.execution_outcomes_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert len(bound.execution_outcomes) == 1
    with pytest.raises(BrokerSimulationError) as captured:
        builder.simulate(request())
    assert captured.value.code == "BROKER_FILE_CHANGED"
