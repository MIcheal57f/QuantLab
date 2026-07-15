from __future__ import annotations

import sys
from datetime import UTC, date, datetime, time
from types import SimpleNamespace

import pandas as pd
import pytest

from ashare_quant.data.cross_table import MarketDataBatchValidator
from ashare_quant.data.tushare_source import TushareDataSource, TushareSourceError

DATA_VERSION = "v20240102-tushare-test"
TRADING_DATE = date(2024, 1, 2)
FETCHED_AT = datetime(2024, 1, 2, 9, 0, tzinfo=UTC)

STOCK_COLUMNS = [
    "ts_code",
    "symbol",
    "name",
    "market",
    "exchange",
    "list_date",
    "delist_date",
]


class FakeTushareClient:
    def __init__(self) -> None:
        self.fail_endpoint: str | None = None
        self.stock_responses = {
            "L": pd.DataFrame(
                [
                    {
                        "ts_code": "600000.SH",
                        "symbol": "600000",
                        "name": "Test Shanghai",
                        "market": "主板",
                        "exchange": "SSE",
                        "list_date": "19991110",
                        "delist_date": None,
                    },
                    {
                        "ts_code": "000001.SZ",
                        "symbol": "000001",
                        "name": "Test Shenzhen",
                        "market": "主板",
                        "exchange": "SZSE",
                        "list_date": "19910403",
                        "delist_date": None,
                    },
                ],
                columns=STOCK_COLUMNS,
            ),
            "P": pd.DataFrame(columns=STOCK_COLUMNS),
            "D": pd.DataFrame(columns=STOCK_COLUMNS),
        }
        self.calendar_responses = {
            exchange: pd.DataFrame([{"exchange": exchange, "cal_date": "20240102", "is_open": "1"}])
            for exchange in ("SSE", "SZSE")
        }
        self.responses = {
            "daily": pd.DataFrame(
                [
                    {
                        "ts_code": "600000.SH",
                        "trade_date": "20240102",
                        "open": 10.0,
                        "high": 10.5,
                        "low": 9.9,
                        "close": 10.2,
                        "pre_close": 9.8,
                        "vol": 10_000.0,
                        "amount": 10_200.0,
                    }
                ]
            ),
            "stk_limit": pd.DataFrame(
                [
                    {
                        "ts_code": "600000.SH",
                        "trade_date": "20240102",
                        "up_limit": 10.78,
                        "down_limit": 8.82,
                    }
                ]
            ),
            "adj_factor": pd.DataFrame(
                [
                    {
                        "ts_code": "600000.SH",
                        "trade_date": "20240102",
                        "adj_factor": 1.234,
                    }
                ]
            ),
            "suspend_d": pd.DataFrame(
                [
                    {
                        "ts_code": "000001.SZ",
                        "trade_date": "20240102",
                        "suspend_type": "S",
                        "suspend_timing": "全天",
                    }
                ]
            ),
            "stock_st": pd.DataFrame(
                [
                    {
                        "ts_code": "600000.SH",
                        "trade_date": "20240102",
                        "name": "ST Test Shanghai",
                        "type": "S",
                    }
                ]
            ),
        }

    def _reply(self, endpoint: str) -> pd.DataFrame:
        if self.fail_endpoint == endpoint:
            raise RuntimeError("simulated provider outage")
        return self.responses[endpoint].copy()

    def stock_basic(self, **kwargs: object) -> pd.DataFrame:
        if self.fail_endpoint == "stock_basic":
            raise RuntimeError("simulated provider outage")
        return self.stock_responses[str(kwargs["list_status"])].copy()

    def trade_cal(self, **kwargs: object) -> pd.DataFrame:
        if self.fail_endpoint == "trade_cal":
            raise RuntimeError("simulated provider outage")
        return self.calendar_responses[str(kwargs["exchange"])].copy()

    def daily(self, **kwargs: object) -> pd.DataFrame:
        return self._reply("daily")

    def stk_limit(self, **kwargs: object) -> pd.DataFrame:
        return self._reply("stk_limit")

    def adj_factor(self, **kwargs: object) -> pd.DataFrame:
        return self._reply("adj_factor")

    def suspend_d(self, **kwargs: object) -> pd.DataFrame:
        return self._reply("suspend_d")

    def stock_st(self, **kwargs: object) -> pd.DataFrame:
        return self._reply("stock_st")


def load_instruments(source: TushareDataSource) -> pd.DataFrame:
    return source.load_instruments(
        data_version=DATA_VERSION,
        system_available_at=FETCHED_AT,
    )


def load_market_day(source: TushareDataSource, instruments: pd.DataFrame):
    return source.load_market_day(
        trading_date=TRADING_DATE,
        instruments=instruments,
        data_version=DATA_VERSION,
        system_available_at=FETCHED_AT,
    )


def test_instrument_master_is_normalized_to_stable_listing_ids() -> None:
    source = TushareDataSource(FakeTushareClient())

    instruments = load_instruments(source)

    assert list(instruments["listing_id"]) == [
        "SSE:600000:19991110",
        "SZSE:000001:19910403",
    ]
    assert list(instruments["board"]) == ["MAIN", "MAIN"]
    assert set(instruments["source"]) == {"tushare_pro"}
    assert all(instruments["lot_size"] == 100)


def test_exchange_calendars_keep_open_session_semantics() -> None:
    source = TushareDataSource(FakeTushareClient())

    calendar = source.load_calendar(
        start_date=TRADING_DATE,
        end_date=TRADING_DATE,
        data_version=DATA_VERSION,
        system_available_at=FETCHED_AT,
    )

    assert list(calendar["exchange"]) == ["SSE", "SZSE"]
    assert all(calendar["is_open"])
    assert set(calendar["session_open"]) == {time(9, 30)}
    assert set(calendar["session_close"]) == {time(15, 0)}


def test_market_day_normalizes_units_limits_status_and_adjustment() -> None:
    source = TushareDataSource(FakeTushareClient())
    instruments = load_instruments(source)

    market_day = load_market_day(source, instruments)

    bar = market_day.bars_daily.iloc[0]
    assert bar["volume"] == 1_000_000.0
    assert bar["amount"] == 10_200_000.0
    assert bar["limit_up"] == 10.78
    assert bar["limit_down"] == 8.82
    assert bar["market_available_at"] == datetime(2024, 1, 2, 8, 0, tzinfo=UTC)

    status = market_day.daily_status.set_index("listing_id")
    assert bool(status.loc["SSE:600000:19991110", "is_st"])
    assert bool(status.loc["SZSE:000001:19910403", "is_suspended"])
    assert "全天" in status.loc["SZSE:000001:19910403", "status_reason"]

    factor = market_day.adjustment_factors.iloc[0]
    assert factor["adj_factor"] == 1.234
    assert factor["market_available_at"] == datetime(2024, 1, 2, 1, 20, tzinfo=UTC)


def test_normalized_provider_output_passes_existing_cross_table_validation() -> None:
    source = TushareDataSource(FakeTushareClient())
    instruments = load_instruments(source)
    calendar = source.load_calendar(
        start_date=TRADING_DATE,
        end_date=TRADING_DATE,
        data_version=DATA_VERSION,
        system_available_at=FETCHED_AT,
    )
    market_day = load_market_day(source, instruments)
    tables = {
        "instruments": instruments,
        "trading_calendar": calendar,
        "bars_daily": market_day.bars_daily,
        "daily_status": market_day.daily_status,
    }

    validated = MarketDataBatchValidator().validate(tables)

    assert validated is tables


def test_provider_exception_preserves_endpoint_and_machine_code() -> None:
    client = FakeTushareClient()
    source = TushareDataSource(client)
    instruments = load_instruments(source)
    client.fail_endpoint = "daily"

    with pytest.raises(TushareSourceError) as captured:
        load_market_day(source, instruments)

    assert captured.value.code == "PROVIDER_REQUEST_FAILED"
    assert captured.value.endpoint == "daily"


def test_missing_provider_column_is_rejected_before_normalization() -> None:
    client = FakeTushareClient()
    client.responses["daily"] = client.responses["daily"].drop(columns="high")
    source = TushareDataSource(client)

    with pytest.raises(TushareSourceError) as captured:
        load_market_day(source, load_instruments(source))

    assert captured.value.code == "MISSING_PROVIDER_COLUMNS"
    assert captured.value.endpoint == "daily"


def test_unknown_supported_symbol_is_not_silently_dropped() -> None:
    client = FakeTushareClient()
    unknown = client.responses["daily"].iloc[[0]].copy()
    unknown.loc[:, "ts_code"] = "999999.SH"
    client.responses["daily"] = pd.concat([client.responses["daily"], unknown], ignore_index=True)
    source = TushareDataSource(client)

    with pytest.raises(TushareSourceError) as captured:
        load_market_day(source, load_instruments(source))

    assert captured.value.code == "UNKNOWN_SOURCE_SYMBOL"


def test_unexplained_missing_bar_blocks_the_whole_market_day() -> None:
    client = FakeTushareClient()
    client.responses["suspend_d"] = client.responses["suspend_d"].iloc[0:0]
    source = TushareDataSource(client)

    with pytest.raises(TushareSourceError) as captured:
        load_market_day(source, load_instruments(source))

    assert captured.value.code == "UNEXPLAINED_MISSING_BAR"


def test_daily_bar_requires_matching_limit_and_adjustment_rows() -> None:
    client = FakeTushareClient()
    unrelated_limit = client.responses["stk_limit"].copy()
    unrelated_limit.loc[:, "ts_code"] = "000001.SZ"
    client.responses["stk_limit"] = unrelated_limit
    source = TushareDataSource(client)

    with pytest.raises(TushareSourceError) as captured:
        load_market_day(source, load_instruments(source))

    assert captured.value.code == "MISSING_RELATED_PROVIDER_ROW"
    assert captured.value.endpoint == "stk_limit"


def test_response_at_provider_limit_is_treated_as_potentially_truncated() -> None:
    client = FakeTushareClient()
    client.responses["stock_st"] = pd.concat(
        [client.responses["stock_st"]] * 1000, ignore_index=True
    )
    source = TushareDataSource(client)

    with pytest.raises(TushareSourceError) as captured:
        load_market_day(source, load_instruments(source))

    assert captured.value.code == "PROVIDER_RESPONSE_LIMIT_REACHED"
    assert captured.value.endpoint == "stock_st"


def test_v1_rejects_dates_before_daily_st_coverage() -> None:
    source = TushareDataSource(FakeTushareClient())

    with pytest.raises(TushareSourceError) as captured:
        source.load_market_day(
            trading_date=date(2015, 12, 31),
            instruments=load_instruments(source),
            data_version=DATA_VERSION,
            system_available_at=FETCHED_AT,
        )

    assert captured.value.code == "UNSUPPORTED_ST_HISTORY"


def test_real_client_requires_token_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)

    with pytest.raises(TushareSourceError) as captured:
        TushareDataSource.from_environment()

    assert captured.value.code == "MISSING_TUSHARE_TOKEN"


def test_real_client_is_created_from_environment_without_exposing_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeTushareClient()
    received: list[str] = []
    fake_module = SimpleNamespace(pro_api=lambda token: received.append(token) or client)
    monkeypatch.setenv("TUSHARE_TOKEN", "secret-test-token")
    monkeypatch.setitem(sys.modules, "tushare", fake_module)

    source = TushareDataSource.from_environment()

    assert len(load_instruments(source)) == 2
    assert received == ["secret-test-token"]


def test_invalid_calendar_range_and_provider_boolean_are_rejected() -> None:
    client = FakeTushareClient()
    source = TushareDataSource(client)

    with pytest.raises(TushareSourceError) as range_error:
        source.load_calendar(
            start_date=date(2024, 1, 3),
            end_date=TRADING_DATE,
            data_version=DATA_VERSION,
            system_available_at=FETCHED_AT,
        )
    assert range_error.value.code == "INVALID_DATE_RANGE"

    client.calendar_responses["SSE"].loc[:, "is_open"] = "unknown"
    with pytest.raises(TushareSourceError) as boolean_error:
        source.load_calendar(
            start_date=TRADING_DATE,
            end_date=TRADING_DATE,
            data_version=DATA_VERSION,
            system_available_at=FETCHED_AT,
        )
    assert boolean_error.value.code == "INVALID_PROVIDER_BOOLEAN"


def test_invalid_provider_date_and_number_are_rejected() -> None:
    client = FakeTushareClient()
    client.stock_responses["L"].loc[0, "list_date"] = "not-a-date"
    source = TushareDataSource(client)

    with pytest.raises(TushareSourceError) as date_error:
        load_instruments(source)
    assert date_error.value.code == "INVALID_PROVIDER_DATE"

    client = FakeTushareClient()
    source = TushareDataSource(client)
    instruments = load_instruments(source)
    client.responses["daily"]["open"] = client.responses["daily"]["open"].astype(object)
    client.responses["daily"].loc[0, "open"] = "not-a-number"
    with pytest.raises(TushareSourceError) as number_error:
        load_market_day(source, instruments)
    assert number_error.value.code == "INVALID_PROVIDER_NUMBER"


def test_required_empty_response_and_duplicate_provider_key_are_rejected() -> None:
    client = FakeTushareClient()
    client.responses["daily"] = client.responses["daily"].iloc[0:0]
    source = TushareDataSource(client)

    with pytest.raises(TushareSourceError) as empty_error:
        load_market_day(source, load_instruments(source))
    assert empty_error.value.code == "EMPTY_PROVIDER_RESPONSE"

    client = FakeTushareClient()
    client.responses["daily"] = pd.concat(
        [client.responses["daily"], client.responses["daily"]], ignore_index=True
    )
    source = TushareDataSource(client)
    with pytest.raises(TushareSourceError) as duplicate_error:
        load_market_day(source, load_instruments(source))
    assert duplicate_error.value.code == "DUPLICATE_PROVIDER_KEY"


def test_duplicate_instrument_mapping_and_empty_supported_universe_are_rejected() -> None:
    client = FakeTushareClient()
    source = TushareDataSource(client)
    instruments = load_instruments(source)
    duplicate = instruments.iloc[[0]].copy()
    duplicate.loc[:, "listing_id"] = "SSE:600000:duplicate"
    duplicate.loc[:, "list_date"] = date(1999, 11, 11)
    duplicated_instruments = pd.concat([instruments, duplicate], ignore_index=True)

    with pytest.raises(TushareSourceError) as duplicate_error:
        load_market_day(source, duplicated_instruments)
    assert duplicate_error.value.code == "DUPLICATE_SOURCE_SYMBOL"

    client = FakeTushareClient()
    client.stock_responses["L"].loc[:, "exchange"] = "BSE"
    with pytest.raises(TushareSourceError) as universe_error:
        load_instruments(TushareDataSource(client))
    assert universe_error.value.code == "EMPTY_SUPPORTED_UNIVERSE"


def test_daily_data_cannot_be_acquired_before_conservative_publication_time() -> None:
    source = TushareDataSource(FakeTushareClient())
    instruments = load_instruments(source)

    with pytest.raises(TushareSourceError) as captured:
        source.load_market_day(
            trading_date=TRADING_DATE,
            instruments=instruments,
            data_version=DATA_VERSION,
            system_available_at=datetime(2024, 1, 2, 7, 59, tzinfo=UTC),
        )

    assert captured.value.code == "SOURCE_NOT_YET_AVAILABLE"


def test_system_timestamp_must_include_timezone() -> None:
    source = TushareDataSource(FakeTushareClient())

    with pytest.raises(TushareSourceError) as captured:
        source.load_instruments(
            data_version=DATA_VERSION,
            system_available_at=datetime(2024, 1, 2, 9, 0),
        )

    assert captured.value.code == "NAIVE_SYSTEM_TIMESTAMP"


def test_nullable_provider_numbers_remain_missing_after_normalization() -> None:
    client = FakeTushareClient()
    client.responses["daily"].loc[0, ["pre_close", "amount"]] = None
    source = TushareDataSource(client)

    bar = load_market_day(source, load_instruments(source)).bars_daily.iloc[0]

    assert pd.isna(bar["prev_close"])
    assert pd.isna(bar["amount"])
