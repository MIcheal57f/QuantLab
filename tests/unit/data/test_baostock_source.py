from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from ashare_quant.data.baostock_source import BaoStockDataSource, BaoStockSourceError
from ashare_quant.data.evidence import EvidenceStatus, ProviderRequestEvidence

DATA_VERSION = "v20240102-baostock-test"
TRADING_DATE = date(2024, 1, 2)
FETCHED_AT = datetime(2024, 1, 2, 9, 0, tzinfo=UTC)
CODES = ("sh.600000", "sz.000001")

HISTORY_FIELDS = [
    "date",
    "code",
    "open",
    "high",
    "low",
    "close",
    "preclose",
    "volume",
    "amount",
    "adjustflag",
    "tradestatus",
    "isST",
]
FACTOR_FIELDS = [
    "code",
    "dividOperateDate",
    "foreAdjustFactor",
    "backAdjustFactor",
    "adjustFactor",
]


class FakeResult:
    def __init__(
        self,
        fields: list[str] | None = None,
        rows: list[list[str]] | None = None,
        *,
        error_code: str = "0",
        error_msg: str = "success",
    ) -> None:
        self.fields = fields or []
        self.rows = rows or []
        self.error_code = error_code
        self.error_msg = error_msg
        self._index = -1

    def next(self) -> bool:
        self._index += 1
        return self._index < len(self.rows)

    def get_row_data(self) -> list[str]:
        return self.rows[self._index]


class FakeBaoStockClient:
    def __init__(self) -> None:
        self.login_count = 0
        self.logout_count = 0
        self.fail_endpoint: str | None = None
        self.history_calls: list[tuple[str, dict[str, object]]] = []
        self.basic = {
            "sh.600000": ["sh.600000", "Test Shanghai", "1999-11-10", "", "1", "1"],
            "sz.000001": ["sz.000001", "ST Test Shenzhen", "1991-04-03", "", "1", "1"],
        }
        self.calendar_rows = [["2024-01-02", "1"]]
        self.history = {
            "sh.600000": [
                [
                    "2024-01-02",
                    "sh.600000",
                    "10.00",
                    "10.50",
                    "9.90",
                    "10.20",
                    "9.80",
                    "1000000",
                    "10200000",
                    "3",
                    "1",
                    "0",
                ]
            ],
            "sz.000001": [
                [
                    "2024-01-02",
                    "sz.000001",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "3",
                    "0",
                    "1",
                ]
            ],
        }
        self.factors = {
            "sh.600000": [["sh.600000", "1999-11-10", "0.1", "1.0", "1.0"]],
            "sz.000001": [["sz.000001", "1991-04-03", "0.2", "1.0", "1.0"]],
        }

    def _error_or(self, endpoint: str, result: FakeResult) -> FakeResult:
        if self.fail_endpoint == endpoint:
            return FakeResult(error_code="1001", error_msg="simulated provider failure")
        return result

    def login(self) -> FakeResult:
        self.login_count += 1
        return self._error_or("login", FakeResult())

    def logout(self) -> FakeResult:
        self.logout_count += 1
        return self._error_or("logout", FakeResult())

    def query_stock_basic(self, **kwargs: object) -> FakeResult:
        code = str(kwargs["code"])
        return self._error_or(
            "query_stock_basic",
            FakeResult(
                ["code", "code_name", "ipoDate", "outDate", "type", "status"],
                [self.basic[code]],
            ),
        )

    def query_trade_dates(self, **kwargs: object) -> FakeResult:
        return self._error_or(
            "query_trade_dates",
            FakeResult(["calendar_date", "is_trading_day"], self.calendar_rows),
        )

    def query_history_k_data_plus(self, code: str, **kwargs: object) -> FakeResult:
        self.history_calls.append((code, kwargs.copy()))
        return self._error_or(
            "query_history_k_data_plus",
            FakeResult(HISTORY_FIELDS, self.history[code]),
        )

    def query_adjust_factor(self, **kwargs: object) -> FakeResult:
        code = str(kwargs["code"])
        return self._error_or(
            "query_adjust_factor",
            FakeResult(FACTOR_FIELDS, self.factors[code]),
        )


class CollectingEvidenceSink:
    def __init__(self) -> None:
        self.records: list[ProviderRequestEvidence] = []

    def record(self, evidence: ProviderRequestEvidence) -> None:
        self.records.append(evidence)


def load_slice(
    source: BaoStockDataSource,
    *,
    codes: tuple[str, ...] = CODES,
    fetched_at: datetime = FETCHED_AT,
):
    return source.load_slice(
        codes=codes,
        start_date=TRADING_DATE,
        end_date=TRADING_DATE,
        data_version=DATA_VERSION,
        system_available_at=fetched_at,
    )


def test_slice_normalizes_real_provider_shapes_into_stable_contracts() -> None:
    client = FakeBaoStockClient()

    result = load_slice(BaoStockDataSource(client))

    assert list(result.instruments["listing_id"]) == [
        "SSE:600000:19991110",
        "SZSE:000001:19910403",
    ]
    assert list(result.instruments["symbol"]) == ["600000.SH", "000001.SZ"]
    assert set(result.trading_calendar["exchange"]) == {"SSE", "SZSE"}
    assert len(result.bars_daily) == 1
    bar = result.bars_daily.iloc[0]
    assert bar["volume"] == 1_000_000.0
    assert bar["amount"] == 10_200_000.0
    assert pd.isna(bar["limit_up"])
    assert pd.isna(bar["limit_down"])
    status = result.daily_status.set_index("listing_id")
    assert not bool(status.loc["SSE:600000:19991110", "is_suspended"])
    assert bool(status.loc["SZSE:000001:19910403", "is_suspended"])
    assert bool(status.loc["SZSE:000001:19910403", "is_st"])
    assert set(result.adjustment_factors["adj_factor"]) == {1.0}


def test_one_slice_uses_one_anonymous_session_and_unadjusted_daily_prices() -> None:
    client = FakeBaoStockClient()

    load_slice(BaoStockDataSource(client))

    assert client.login_count == 1
    assert client.logout_count == 1
    assert len(client.history_calls) == 2
    assert all(call[1]["adjustflag"] == "3" for call in client.history_calls)
    assert all(call[1]["frequency"] == "d" for call in client.history_calls)


def test_provider_error_has_machine_code_endpoint_and_still_logs_out() -> None:
    client = FakeBaoStockClient()
    client.fail_endpoint = "query_trade_dates"

    with pytest.raises(BaoStockSourceError) as captured:
        load_slice(BaoStockDataSource(client))

    assert captured.value.code == "PROVIDER_ERROR"
    assert captured.value.endpoint == "query_trade_dates"
    assert client.logout_count == 1


def test_login_failure_does_not_attempt_logout() -> None:
    client = FakeBaoStockClient()
    client.fail_endpoint = "login"

    with pytest.raises(BaoStockSourceError) as captured:
        load_slice(BaoStockDataSource(client))

    assert captured.value.code == "LOGIN_FAILED"
    assert client.logout_count == 0


def test_successful_load_fails_when_logout_fails() -> None:
    client = FakeBaoStockClient()
    client.fail_endpoint = "logout"

    with pytest.raises(BaoStockSourceError) as captured:
        load_slice(BaoStockDataSource(client))

    assert captured.value.code == "LOGOUT_FAILED"


def test_missing_provider_column_is_rejected_before_normalization() -> None:
    client = FakeBaoStockClient()

    def incomplete_history(code: str, **kwargs: object) -> FakeResult:
        return FakeResult(HISTORY_FIELDS[:-1], [client.history[code][0][:-1]])

    client.query_history_k_data_plus = incomplete_history  # type: ignore[method-assign]

    with pytest.raises(BaoStockSourceError) as captured:
        load_slice(BaoStockDataSource(client))

    assert captured.value.code == "MISSING_PROVIDER_COLUMNS"
    assert captured.value.endpoint == "query_history_k_data_plus"


def test_provider_row_width_mismatch_is_rejected() -> None:
    client = FakeBaoStockClient()
    client.calendar_rows = [["2024-01-02"]]

    with pytest.raises(BaoStockSourceError) as captured:
        load_slice(BaoStockDataSource(client))

    assert captured.value.code == "PROVIDER_ROW_WIDTH_MISMATCH"


def test_missing_active_stock_day_is_not_treated_as_a_suspension() -> None:
    client = FakeBaoStockClient()
    client.history["sz.000001"] = []

    with pytest.raises(BaoStockSourceError) as captured:
        load_slice(BaoStockDataSource(client))

    assert captured.value.code == "MISSING_DAILY_STATUS"
    assert captured.value.endpoint == "query_history_k_data_plus"


def test_duplicate_provider_key_is_rejected() -> None:
    client = FakeBaoStockClient()
    client.calendar_rows *= 2

    with pytest.raises(BaoStockSourceError) as captured:
        load_slice(BaoStockDataSource(client))

    assert captured.value.code == "DUPLICATE_PROVIDER_KEY"


@pytest.mark.parametrize(
    ("codes", "expected_code"),
    [
        ((), "EMPTY_UNIVERSE"),
        (("sh.600000", "SH.600000"), "DUPLICATE_UNIVERSE_CODE"),
        (("600000.SH",), "INVALID_BAOSTOCK_CODE"),
        (("sh.abc",), "INVALID_BAOSTOCK_CODE"),
    ],
)
def test_invalid_universe_is_rejected_before_login(
    codes: tuple[str, ...], expected_code: str
) -> None:
    client = FakeBaoStockClient()

    with pytest.raises(BaoStockSourceError) as captured:
        load_slice(BaoStockDataSource(client), codes=codes)

    assert captured.value.code == expected_code
    assert client.login_count == 0


def test_invalid_range_and_naive_timestamp_are_rejected_before_login() -> None:
    client = FakeBaoStockClient()
    source = BaoStockDataSource(client)

    with pytest.raises(BaoStockSourceError) as range_error:
        source.load_slice(
            codes=("sh.600000",),
            start_date=date(2024, 1, 3),
            end_date=TRADING_DATE,
            data_version=DATA_VERSION,
            system_available_at=FETCHED_AT,
        )
    assert range_error.value.code == "INVALID_DATE_RANGE"

    with pytest.raises(BaoStockSourceError) as time_error:
        load_slice(source, codes=("sh.600000",), fetched_at=datetime(2024, 1, 2, 17, 0))
    assert time_error.value.code == "NAIVE_SYSTEM_TIMESTAMP"
    assert client.login_count == 0


def test_daily_data_cannot_be_fetched_before_conservative_close_time() -> None:
    source = BaoStockDataSource(FakeBaoStockClient())

    with pytest.raises(BaoStockSourceError) as captured:
        load_slice(
            source,
            codes=("sh.600000",),
            fetched_at=datetime(2024, 1, 2, 7, 59, tzinfo=UTC),
        )

    assert captured.value.code == "SOURCE_NOT_YET_AVAILABLE"


def test_invalid_provider_number_and_boolean_are_rejected() -> None:
    client = FakeBaoStockClient()
    client.history["sh.600000"][0][2] = "not-a-number"
    with pytest.raises(BaoStockSourceError) as number_error:
        load_slice(BaoStockDataSource(client))
    assert number_error.value.code == "INVALID_PROVIDER_NUMBER"

    client = FakeBaoStockClient()
    client.history["sh.600000"][0][10] = "unknown"
    with pytest.raises(BaoStockSourceError) as boolean_error:
        load_slice(BaoStockDataSource(client))
    assert boolean_error.value.code == "INVALID_PROVIDER_BOOLEAN"


def test_adjustment_factor_uses_back_factor_and_rejects_duplicates() -> None:
    client = FakeBaoStockClient()
    client.factors["sh.600000"][0][3] = "12.5"
    result = load_slice(BaoStockDataSource(client))
    factors = result.adjustment_factors.set_index("listing_id")
    assert factors.loc["SSE:600000:19991110", "adj_factor"] == 12.5

    client = FakeBaoStockClient()
    client.factors["sh.600000"] *= 2
    with pytest.raises(BaoStockSourceError) as duplicate_error:
        load_slice(BaoStockDataSource(client))
    assert duplicate_error.value.code == "DUPLICATE_PROVIDER_KEY"


def test_from_installed_accepts_a_replaceable_module_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeBaoStockClient()
    fake_module = SimpleNamespace(
        login=client.login,
        logout=client.logout,
        query_stock_basic=client.query_stock_basic,
        query_trade_dates=client.query_trade_dates,
        query_history_k_data_plus=client.query_history_k_data_plus,
        query_adjust_factor=client.query_adjust_factor,
    )
    monkeypatch.setitem(sys.modules, "baostock", fake_module)

    result = load_slice(BaoStockDataSource.from_installed())

    assert len(result.instruments) == 2
    assert client.login_count == 1


def test_source_records_raw_success_and_provider_error_before_normalization() -> None:
    client = FakeBaoStockClient()
    sink = CollectingEvidenceSink()

    load_slice(BaoStockDataSource(client, evidence_sink=sink))

    assert len(sink.records) == 7
    history = [record for record in sink.records if record.endpoint == "query_history_k_data_plus"]
    assert len(history) == 2
    assert all(record.status is EvidenceStatus.SUCCESS for record in history)
    assert history[0].rows[0][0] == "2024-01-02"
    assert history[0].request_kwargs["adjustflag"] == "3"

    client = FakeBaoStockClient()
    client.fail_endpoint = "query_trade_dates"
    sink = CollectingEvidenceSink()
    with pytest.raises(BaoStockSourceError):
        load_slice(BaoStockDataSource(client, evidence_sink=sink))
    failed = sink.records[-1]
    assert failed.endpoint == "query_trade_dates"
    assert failed.status is EvidenceStatus.PROVIDER_ERROR
    assert failed.provider_error_code == "1001"
