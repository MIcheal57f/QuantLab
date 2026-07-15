from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.data.cross_table import MarketDataBatchValidator
from ashare_quant.data.csv_adapter import ContractCsvAdapter
from ashare_quant.data.errors import DataValidationError

FIXTURE_DIR = Path(__file__).parents[2] / "fixtures" / "data" / "contract_csv_v1"
TABLES = ("instruments", "trading_calendar", "bars_daily", "daily_status")


def load_tables() -> dict[str, pd.DataFrame]:
    adapter = ContractCsvAdapter()
    return {
        table_name: adapter.read(
            table_name=table_name,
            source=FIXTURE_DIR / f"{table_name}.csv",
        )
        for table_name in TABLES
    }


def issue_codes(error: DataValidationError) -> set[str]:
    return {issue.code for issue in error.issues}


def test_valid_core_market_tables_are_consistent() -> None:
    tables = load_tables()

    validated = MarketDataBatchValidator().validate(tables)

    assert validated is tables


def test_unknown_listing_id_is_rejected() -> None:
    tables = load_tables()
    tables["bars_daily"] = tables["bars_daily"].copy()
    tables["bars_daily"].loc[0, "listing_id"] = "SSE:999999:20240101"

    with pytest.raises(DataValidationError) as captured:
        MarketDataBatchValidator().validate(tables)

    assert "UNKNOWN_LISTING_ID" in issue_codes(captured.value)


def test_bar_on_closed_exchange_date_is_rejected() -> None:
    tables = load_tables()
    calendar = tables["trading_calendar"].copy()
    closed = (calendar["exchange"] == "SSE") & (
        calendar["calendar_date"] == tables["bars_daily"].loc[0, "trading_date"]
    )
    calendar.loc[closed, "is_open"] = False
    calendar.loc[closed, ["session_open", "session_close"]] = None
    tables["trading_calendar"] = calendar

    with pytest.raises(DataValidationError) as captured:
        MarketDataBatchValidator().validate(tables)

    assert "NON_TRADING_DATE" in issue_codes(captured.value)


def test_rows_before_listing_date_are_rejected() -> None:
    tables = load_tables()
    instruments = tables["instruments"].copy()
    instruments.loc[0, "list_date"] = tables["bars_daily"].loc[2, "trading_date"]
    tables["instruments"] = instruments

    with pytest.raises(DataValidationError) as captured:
        MarketDataBatchValidator().validate(tables)

    assert "OUTSIDE_LISTING_PERIOD" in issue_codes(captured.value)


def test_every_bar_requires_a_daily_status_row() -> None:
    tables = load_tables()
    tables["daily_status"] = tables["daily_status"].iloc[1:].reset_index(drop=True)

    with pytest.raises(DataValidationError) as captured:
        MarketDataBatchValidator().validate(tables)

    assert "MISSING_DAILY_STATUS" in issue_codes(captured.value)


def test_missing_core_table_is_rejected() -> None:
    tables = load_tables()
    del tables["daily_status"]

    with pytest.raises(DataValidationError) as captured:
        MarketDataBatchValidator().validate(tables)

    assert issue_codes(captured.value) == {"MISSING_BATCH_TABLES"}


def test_natural_listing_identity_cannot_map_to_two_listing_ids() -> None:
    tables = load_tables()
    instruments = tables["instruments"]
    duplicate = instruments.iloc[[0]].copy()
    duplicate.loc[:, "listing_id"] = "SSE:600000:duplicate"
    invalid = pd.concat([instruments, duplicate], ignore_index=True)

    with pytest.raises(DataValidationError) as captured:
        MarketDataBatchValidator().validate({**tables, "instruments": invalid})

    assert "DUPLICATE_LISTING_IDENTITY" in issue_codes(captured.value)
