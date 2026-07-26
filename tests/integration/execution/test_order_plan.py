from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_quant.execution.order_plan as order_plan_module
from ashare_quant.execution import OrderPlanBuilder, OrderPlanError, load_bound_order_plan
from tests.integration.data.test_research_sample import CREATED_AT
from tests.unit.execution.test_order_plan import _prices, _targets, request


def test_publication_is_idempotent_and_detects_tampering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target_manifest_path = tmp_path / "target-manifest.json"
    target_manifest_path.write_text("target", encoding="utf-8")
    target = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(target_portfolio_id="three-factor-top2-m3a"),
            request_hash="a" * 64,
            target_positions_file=SimpleNamespace(sha256="b" * 64),
            content_hash=lambda: "c" * 64,
        ),
        manifest_path=target_manifest_path,
        target_positions=_targets(),
        composite_scores=_scores(),
    )
    sample_manifest_path = tmp_path / "sample-manifest.json"
    sample_manifest_path.write_text("sample", encoding="utf-8")
    sample = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(sample_id="shared-sample"),
            request_hash="d" * 64,
            market_version=SimpleNamespace(manifest_content_hash="e" * 64),
            content_hash=lambda: "f" * 64,
        ),
        manifest_path=sample_manifest_path,
        selected_instruments=pd.DataFrame(
            {
                "listing_id": ["AAA", "BBB", "CCC"],
                "symbol": ["AAA", "BBB", "CCC"],
                "exchange": ["SSE", "SSE", "SSE"],
            }
        ),
        market_version=SimpleNamespace(
            frames={
                "bars_daily": _prices().assign(trading_date=date(2024, 1, 8)),
                "trading_calendar": pd.DataFrame(
                    {
                        "exchange": ["SSE", "SSE"],
                        "calendar_date": [date(2024, 1, 8), date(2024, 1, 9)],
                        "is_open": [True, True],
                    }
                ),
            }
        ),
    )
    monkeypatch.setattr(order_plan_module, "load_bound_target_portfolio", lambda **_: target)
    monkeypatch.setattr(order_plan_module, "load_bound_research_sample", lambda **_: sample)
    builder = OrderPlanBuilder(
        target_root=tmp_path,
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        output_root=tmp_path / "orders",
        clock=lambda: CREATED_AT,
    )

    first = builder.build(request())
    second = builder.build(request())
    bound = load_bound_order_plan(
        order_root=tmp_path / "orders", order_plan_id=request().order_plan_id
    )
    with first.order_intents_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert len(bound.order_intents) == 2
    with pytest.raises(OrderPlanError) as captured:
        builder.build(request())
    assert captured.value.code == "ORDER_PLAN_FILE_CHANGED"


def _scores() -> pd.DataFrame:
    targets = _targets()
    return targets.rename(columns={"rebalance_date": "factor_date"}).assign(
        sample_id="shared-sample"
    )
