from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest
from pydantic import ValidationError

from ashare_quant.execution.price_limits import (
    PriceLimitRequest,
    PriceLimitStatus,
    _compute_price_limits,
    _derive_row,
)
from tests.integration.data.test_research_sample import COMMIT


def request(**overrides: object) -> PriceLimitRequest:
    values: dict[str, object] = {
        "price_limit_id": "sample-2024-limits-m3c",
        "parent_sample_id": "shared-sample",
        "start_date": date(2024, 1, 2),
        "end_date": date(2024, 1, 3),
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return PriceLimitRequest.model_validate(values)


def test_main_board_and_chinext_rates_are_board_aware() -> None:
    normal_main = _derive_row(request=request(), row=_row())
    st_main = _derive_row(request=request(), row=_row(is_st=True))
    st_chinext = _derive_row(
        request=request(),
        row=_row(
            listing_id="SZSE:300001:20100101",
            symbol="300001.SZ",
            ticker="300001",
            exchange="SZSE",
            is_st=True,
        ),
    )

    assert normal_main["limit_rate"] == 0.10
    assert normal_main["limit_up"] == 11.0
    assert normal_main["limit_down"] == 9.0
    assert st_main["limit_rate"] == 0.05
    assert st_main["limit_up"] == 10.5
    assert st_chinext["board_rule"] == "CHINEXT"
    assert st_chinext["limit_rate"] == 0.20
    assert st_chinext["limit_up"] == 12.0


def test_rounding_uses_half_up_at_the_instrument_tick() -> None:
    derived = _derive_row(request=request(), row=_row(prev_close=12.67, high=13.0, low=12.0))

    assert derived["limit_up"] == 13.94
    assert derived["limit_down"] == 11.4


@pytest.mark.parametrize(
    ("overrides", "status", "reason"),
    [
        (
            {"ticker": "688001", "symbol": "688001.SH"},
            PriceLimitStatus.UNSUPPORTED,
            "UNSUPPORTED_EXCHANGE_TICKER_PREFIX",
        ),
        (
            {"list_date": date(2024, 1, 2)},
            PriceLimitStatus.UNSUPPORTED,
            "NEW_LISTING_RULE_NOT_SUPPORTED",
        ),
        (
            {"is_suspended": True, "prev_close": None, "high": None, "low": None},
            PriceLimitStatus.NOT_APPLICABLE,
            "SUSPENDED",
        ),
        (
            {"high": 11.01},
            PriceLimitStatus.UNSUPPORTED,
            "OBSERVED_PRICE_OUTSIDE_LIMIT",
        ),
    ],
)
def test_unsupported_or_suspended_rows_never_become_free_trading(
    overrides: dict[str, object], status: PriceLimitStatus, reason: str
) -> None:
    derived = _derive_row(request=request(), row=_row(**overrides))

    assert derived["status"] == status
    assert derived["reason"] == reason


def test_compute_covers_status_rows_and_records_metrics() -> None:
    instruments = pd.DataFrame(
        [
            {
                "listing_id": "SSE:600001:20000101",
                "symbol": "600001.SH",
                "ticker": "600001",
                "exchange": "SSE",
                "asset_type": "COMMON_STOCK",
                "list_date": date(2000, 1, 1),
                "price_tick": 0.01,
            },
            {
                "listing_id": "SZSE:300001:20100101",
                "symbol": "300001.SZ",
                "ticker": "300001",
                "exchange": "SZSE",
                "asset_type": "COMMON_STOCK",
                "list_date": date(2010, 1, 1),
                "price_tick": 0.01,
            },
        ]
    )
    status = pd.DataFrame(
        {
            "listing_id": ["SSE:600001:20000101", "SZSE:300001:20100101"],
            "trading_date": [date(2024, 1, 2), date(2024, 1, 2)],
            "is_suspended": [False, True],
            "is_st": [False, False],
        }
    )
    bars = pd.DataFrame(
        {
            "listing_id": ["SSE:600001:20000101"],
            "trading_date": [date(2024, 1, 2)],
            "prev_close": [10.0],
            "high": [10.5],
            "low": [9.5],
        }
    )
    sample = SimpleNamespace(
        selected_instruments=instruments[["listing_id"]],
        market_version=SimpleNamespace(
            frames={"instruments": instruments, "daily_status": status, "bars_daily": bars}
        ),
    )

    computed = _compute_price_limits(request=request(), sample=sample)

    assert computed.metrics.rows == 2
    assert computed.metrics.supported_rows == 1
    assert computed.metrics.suspended_rows == 1
    assert computed.metrics.unsupported_rows == 0


def test_request_rejects_dates_outside_the_bounded_rule_year() -> None:
    with pytest.raises(ValidationError, match="calendar year 2024"):
        request(start_date=date(2023, 12, 29))


def _row(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "listing_id": "SSE:600001:20000101",
        "symbol": "600001.SH",
        "ticker": "600001",
        "exchange": "SSE",
        "asset_type": "COMMON_STOCK",
        "list_date": date(2000, 1, 1),
        "price_tick": 0.01,
        "trading_date": date(2024, 1, 2),
        "is_st": False,
        "is_suspended": False,
        "prev_close": 10.0,
        "high": 10.5,
        "low": 9.5,
    }
    values.update(overrides)
    return SimpleNamespace(**values)
