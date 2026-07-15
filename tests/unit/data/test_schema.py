from datetime import UTC, date, datetime, time, timedelta

import pandas as pd
import pytest

from ashare_quant.data.errors import DataValidationError
from ashare_quant.data.schema import get_schema


def valid_bar_frame() -> pd.DataFrame:
    market_time = datetime(2024, 1, 2, 7, 5, tzinfo=UTC)
    return pd.DataFrame(
        [
            {
                "listing_id": "SSE:600000:19991110",
                "trading_date": date(2024, 1, 2),
                "open": 10.0,
                "high": 10.8,
                "low": 9.9,
                "close": 10.5,
                "prev_close": 9.8,
                "volume": 1_000_000.0,
                "amount": 10_300_000.0,
                "limit_up": 10.78,
                "limit_down": 8.82,
                "market_available_at": market_time,
                "system_available_at": market_time + timedelta(minutes=2),
                "source": "fixture",
                "source_row_id": "row-1",
                "data_version": "v20240102-test",
            }
        ]
    )


def issue_codes(error: DataValidationError) -> set[str]:
    return {issue.code for issue in error.issues}


def test_valid_bars_return_the_same_frame_without_coercion() -> None:
    frame = valid_bar_frame()

    validated = get_schema("bars_daily").validate(frame)

    assert validated is frame


def test_missing_columns_are_reported_together() -> None:
    frame = valid_bar_frame().drop(columns=["high", "volume"])

    with pytest.raises(DataValidationError) as captured:
        get_schema("bars_daily").validate(frame)

    assert issue_codes(captured.value) == {"MISSING_COLUMNS"}
    assert "high, volume" in str(captured.value)


def test_unknown_columns_block_normalized_schema_drift() -> None:
    frame = valid_bar_frame().assign(vendor_debug_field="unexpected")

    with pytest.raises(DataValidationError) as captured:
        get_schema("bars_daily").validate(frame)

    assert "EXTRA_COLUMNS" in issue_codes(captured.value)


def test_duplicate_primary_keys_are_blocked() -> None:
    frame = pd.concat([valid_bar_frame(), valid_bar_frame()], ignore_index=True)

    with pytest.raises(DataValidationError) as captured:
        get_schema("bars_daily").validate(frame)

    assert "DUPLICATE_PRIMARY_KEY" in issue_codes(captured.value)


def test_invalid_ohlc_relationships_are_reported() -> None:
    frame = valid_bar_frame()
    frame.loc[0, "high"] = 10.1
    frame.loc[0, "low"] = 10.6

    with pytest.raises(DataValidationError) as captured:
        get_schema("bars_daily").validate(frame)

    assert {"INVALID_HIGH", "INVALID_LOW", "HIGH_BELOW_LOW"}.issubset(issue_codes(captured.value))


def test_negative_volume_is_blocked() -> None:
    frame = valid_bar_frame()
    frame.loc[0, "volume"] = -1.0

    with pytest.raises(DataValidationError) as captured:
        get_schema("bars_daily").validate(frame)

    assert "NEGATIVE_ACTIVITY" in issue_codes(captured.value)


def test_naive_audit_timestamp_is_blocked() -> None:
    frame = valid_bar_frame()
    frame["system_available_at"] = frame["system_available_at"].astype(object)
    frame.at[0, "system_available_at"] = datetime(2024, 1, 2, 7, 7)

    with pytest.raises(DataValidationError) as captured:
        get_schema("bars_daily").validate(frame)

    assert "INVALID_TYPE" in issue_codes(captured.value)


def test_system_time_cannot_precede_market_time() -> None:
    frame = valid_bar_frame()
    frame.at[0, "system_available_at"] = datetime(2024, 1, 2, 7, 4, tzinfo=UTC)

    with pytest.raises(DataValidationError) as captured:
        get_schema("bars_daily").validate(frame)

    assert "SYSTEM_TIME_BEFORE_MARKET_TIME" in issue_codes(captured.value)


def test_instrument_listing_and_tick_rules_are_enforced() -> None:
    market_time = datetime(2024, 1, 2, tzinfo=UTC)
    frame = pd.DataFrame(
        [
            {
                "listing_id": "SSE:600000:19991110",
                "symbol": "600000.SH",
                "ticker": "600000",
                "exchange": "SSE",
                "asset_type": "COMMON_STOCK",
                "name": "Fixture Bank",
                "list_date": date(2024, 1, 3),
                "delist_date": date(2024, 1, 2),
                "board": "MAIN",
                "lot_size": 0,
                "price_tick": "not-a-number",
                "currency": "CNY",
                "source": "fixture",
                "source_symbol": "600000.SH",
                "market_available_at": market_time,
                "system_available_at": market_time,
                "data_version": "v20240102-test",
            }
        ]
    )

    with pytest.raises(DataValidationError) as captured:
        get_schema("instruments").validate(frame)

    assert {
        "DELIST_BEFORE_LIST",
        "NON_POSITIVE_LOT_SIZE",
        "INVALID_PRICE_TICK",
    }.issubset(issue_codes(captured.value))


def test_open_calendar_day_requires_session_times() -> None:
    market_time = datetime(2024, 1, 1, tzinfo=UTC)
    frame = pd.DataFrame(
        [
            {
                "exchange": "SSE",
                "calendar_date": date(2024, 1, 2),
                "is_open": True,
                "session_open": None,
                "session_close": time(15, 0),
                "market_available_at": market_time,
                "system_available_at": market_time,
                "data_version": "v20240102-test",
            }
        ]
    )

    with pytest.raises(DataValidationError) as captured:
        get_schema("trading_calendar").validate(frame)

    assert "OPEN_DAY_WITHOUT_SESSION" in issue_codes(captured.value)


def test_adjustment_factor_must_be_positive() -> None:
    market_time = datetime(2024, 1, 2, tzinfo=UTC)
    frame = pd.DataFrame(
        [
            {
                "listing_id": "SSE:600000:19991110",
                "effective_date": date(2024, 1, 2),
                "adj_factor": 0.0,
                "market_available_at": market_time,
                "system_available_at": market_time,
                "source": "fixture",
                "data_version": "v20240102-test",
            }
        ]
    )

    with pytest.raises(DataValidationError) as captured:
        get_schema("adjustment_factors").validate(frame)

    assert "NON_POSITIVE_ADJUSTMENT_FACTOR" in issue_codes(captured.value)


def test_unknown_table_name_fails_explicitly() -> None:
    with pytest.raises(KeyError, match="Unknown normalized table"):
        get_schema("secret_vendor_table")
