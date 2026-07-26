from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_quant.execution.price_limits as price_limit_module
from ashare_quant.execution import PriceLimitBuilder, PriceLimitError, load_bound_price_limits
from tests.integration.data.test_research_sample import CREATED_AT
from tests.unit.execution.test_price_limits import request


def test_publication_is_idempotent_and_detects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_manifest_path = tmp_path / "sample-manifest.json"
    sample_manifest_path.write_text("sample", encoding="utf-8")
    instruments = pd.DataFrame(
        {
            "listing_id": ["SSE:600001:20000101"],
            "symbol": ["600001.SH"],
            "ticker": ["600001"],
            "exchange": ["SSE"],
            "asset_type": ["COMMON_STOCK"],
            "list_date": [date(2000, 1, 1)],
            "price_tick": [0.01],
        }
    )
    sample = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(sample_id="shared-sample"),
            request_hash="a" * 64,
            market_version=SimpleNamespace(manifest_content_hash="b" * 64),
            content_hash=lambda: "c" * 64,
        ),
        manifest_path=sample_manifest_path,
        selected_instruments=instruments[["listing_id"]],
        market_version=SimpleNamespace(
            frames={
                "instruments": instruments,
                "daily_status": pd.DataFrame(
                    {
                        "listing_id": ["SSE:600001:20000101"],
                        "trading_date": [date(2024, 1, 2)],
                        "is_suspended": [False],
                        "is_st": [False],
                    }
                ),
                "bars_daily": pd.DataFrame(
                    {
                        "listing_id": ["SSE:600001:20000101"],
                        "trading_date": [date(2024, 1, 2)],
                        "prev_close": [10.0],
                        "high": [10.5],
                        "low": [9.5],
                    }
                ),
            }
        ),
    )
    monkeypatch.setattr(price_limit_module, "load_bound_research_sample", lambda **_: sample)
    builder = PriceLimitBuilder(
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        output_root=tmp_path / "limits",
        clock=lambda: CREATED_AT,
    )

    first = builder.build(request(end_date=date(2024, 1, 2)))
    second = builder.build(request(end_date=date(2024, 1, 2)))
    bound = load_bound_price_limits(
        price_limit_root=tmp_path / "limits", price_limit_id=request().price_limit_id
    )
    with first.price_limits_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert len(bound.price_limits) == 1
    with pytest.raises(PriceLimitError) as captured:
        builder.build(request(end_date=date(2024, 1, 2)))
    assert captured.value.code == "PRICE_LIMIT_FILE_CHANGED"
