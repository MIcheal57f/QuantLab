from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_quant.execution.pretrade_risk as risk_module
from ashare_quant.execution.order_plan import AccountSnapshot
from ashare_quant.execution.pretrade_risk import (
    PreTradeRiskBuilder,
    PreTradeRiskError,
    PreTradeRiskRequest,
    load_bound_pretrade_risk,
)
from tests.unit.execution.test_pretrade_risk import _order

CREATED_AT = datetime(2026, 7, 27, 4, 0, tzinfo=UTC)
EXECUTION_DATE = date(2024, 1, 9)


def test_publication_is_idempotent_and_detects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest_path = tmp_path / "order-manifest.json"
    manifest_path.write_text("order", encoding="utf-8")
    order_plan = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                order_plan_id="paper-orders-m3b",
                lot_size=100,
                account=AccountSnapshot(
                    account_id="paper-account",
                    as_of_date=date(2024, 1, 8),
                    cash_fen=1_000_000,
                ),
            ),
            request_hash="a" * 64,
            order_intents_file=SimpleNamespace(sha256="b" * 64),
            parent_market_sample=SimpleNamespace(manifest_content_hash="c" * 64),
            metrics=SimpleNamespace(total_equity_fen=1_000_000, execution_date=EXECUTION_DATE),
            content_hash=lambda: "d" * 64,
        ),
        manifest_path=manifest_path,
        order_intents=pd.DataFrame([_order(quantity=100)]),
    )
    monkeypatch.setattr(risk_module, "load_bound_order_plan", lambda **_: order_plan)
    output_root = tmp_path / "risk"
    builder = PreTradeRiskBuilder(
        order_root=tmp_path,
        output_root=output_root,
        clock=lambda: CREATED_AT,
    )
    request = PreTradeRiskRequest(
        pretrade_risk_id="paper-risk-m4b",
        parent_order_plan_id="paper-orders-m3b",
        code_commit="e" * 40,
    )

    first = builder.build(request)
    second = builder.build(request)
    bound = load_bound_pretrade_risk(
        risk_root=output_root,
        pretrade_risk_id=request.pretrade_risk_id,
    )
    with first.broker_orders_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert bound.manifest.metrics.passed_orders == 1
    assert len(bound.risk_decisions) == 1
    with pytest.raises(PreTradeRiskError) as captured:
        builder.build(request)
    assert captured.value.code == "PRETRADE_FILE_CHANGED"
