"""BaoStock adapter for account-free A-share daily market data."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any, Protocol, Self
from zoneinfo import ZoneInfo

import pandas as pd

from ashare_quant.data.cross_table import MarketDataBatchValidator
from ashare_quant.data.evidence import (
    EvidenceStatus,
    NullEvidenceSink,
    ProviderEvidenceSink,
    ProviderRequestEvidence,
)
from ashare_quant.data.schema import get_schema

SOURCE = "baostock"
SHANGHAI = ZoneInfo("Asia/Shanghai")
_HISTORY_FIELDS = "date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus,isST"
_SUPPORTED_PREFIXES = {"sh": "SSE", "sz": "SZSE"}


class BaoStockResult(Protocol):
    """Minimal result-set boundary exposed by the BaoStock package."""

    error_code: str
    error_msg: str
    fields: list[str]

    def next(self) -> bool: ...

    def get_row_data(self) -> list[str]: ...


class BaoStockClient(Protocol):
    """Module-level BaoStock API narrowed to the calls used by this project."""

    def login(self) -> BaoStockResult: ...

    def logout(self) -> BaoStockResult: ...

    def query_stock_basic(self, **kwargs: Any) -> BaoStockResult: ...

    def query_hs300_stocks(self, **kwargs: Any) -> BaoStockResult: ...

    def query_zz500_stocks(self, **kwargs: Any) -> BaoStockResult: ...

    def query_sz50_stocks(self, **kwargs: Any) -> BaoStockResult: ...

    def query_trade_dates(self, **kwargs: Any) -> BaoStockResult: ...

    def query_history_k_data_plus(self, *args: Any, **kwargs: Any) -> BaoStockResult: ...

    def query_adjust_factor(self, **kwargs: Any) -> BaoStockResult: ...


class BaoStockSourceError(RuntimeError):
    """Failure with a stable code and provider endpoint for operational handling."""

    def __init__(self, code: str, message: str, *, endpoint: str | None = None) -> None:
        self.code = code
        self.endpoint = endpoint
        location = f" endpoint={endpoint}" if endpoint else ""
        super().__init__(f"{code}:{location} {message}".strip())


@dataclass(frozen=True, slots=True)
class BaoStockDataSlice:
    """Normalized data returned atomically for one explicit stock universe and date range."""

    instruments: pd.DataFrame
    trading_calendar: pd.DataFrame
    bars_daily: pd.DataFrame
    daily_status: pd.DataFrame
    adjustment_factors: pd.DataFrame


class BaoStockDataSource:
    """Fetch an explicit BaoStock universe and normalize it into project contracts."""

    def __init__(
        self,
        client: BaoStockClient,
        *,
        evidence_sink: ProviderEvidenceSink | None = None,
    ) -> None:
        self._client = client
        self._evidence_sink = evidence_sink or NullEvidenceSink()

    @classmethod
    def from_installed(cls, *, evidence_sink: ProviderEvidenceSink | None = None) -> Self:
        """Create the anonymous real client from the optional BaoStock dependency."""

        try:
            import baostock as bs
        except ImportError as exc:
            raise BaoStockSourceError(
                "BAOSTOCK_DEPENDENCY_MISSING",
                "Install the optional 'baostock' dependency group.",
            ) from exc
        return cls(bs, evidence_sink=evidence_sink)

    def load_slice(
        self,
        *,
        codes: tuple[str, ...],
        start_date: date,
        end_date: date,
        data_version: str,
        system_available_at: datetime,
    ) -> BaoStockDataSlice:
        """Load one complete slice or fail without returning partially normalized data."""

        normalized_codes = self._validate_request(
            codes=codes,
            start_date=start_date,
            end_date=end_date,
        )
        fetched_at = _as_utc(system_available_at)
        self._login()
        failed = False
        try:
            instruments = self._load_instruments(
                codes=normalized_codes,
                data_version=data_version,
                fetched_at=fetched_at,
            )
            calendar = self._load_calendar(
                exchanges=frozenset(instruments["exchange"]),
                start_date=start_date,
                end_date=end_date,
                data_version=data_version,
                fetched_at=fetched_at,
            )
            bars, status = self._load_history(
                codes=normalized_codes,
                instruments=instruments,
                calendar=calendar,
                start_date=start_date,
                end_date=end_date,
                data_version=data_version,
                fetched_at=fetched_at,
            )
            factors = self._load_adjustment_factors(
                codes=normalized_codes,
                instruments=instruments,
                end_date=end_date,
                data_version=data_version,
                fetched_at=fetched_at,
            )
            tables = {
                "instruments": instruments,
                "trading_calendar": calendar,
                "bars_daily": bars,
                "daily_status": status,
            }
            MarketDataBatchValidator().validate(tables)
            self._validate_factor_references(factors, instruments)
            return BaoStockDataSlice(
                instruments=instruments,
                trading_calendar=calendar,
                bars_daily=bars,
                daily_status=status,
                adjustment_factors=factors,
            )
        except BaseException:
            failed = True
            raise
        finally:
            self._logout(ignore_error=failed)

    def _load_instruments(
        self,
        *,
        codes: tuple[str, ...],
        data_version: str,
        fetched_at: datetime,
    ) -> pd.DataFrame:
        rows: list[dict[str, object]] = []
        for code in codes:
            raw = self._request(
                "query_stock_basic",
                required_columns={"code", "code_name", "ipoDate", "outDate", "type", "status"},
                required_nonempty=True,
                code=code,
            )
            if len(raw) != 1:
                raise BaoStockSourceError(
                    "AMBIGUOUS_INSTRUMENT",
                    f"Expected one stock_basic row for {code}, observed {len(raw)}.",
                    endpoint="query_stock_basic",
                )
            record = raw.iloc[0]
            returned_code = _normalize_code(record["code"])
            if returned_code != code:
                raise BaoStockSourceError(
                    "INSTRUMENT_CODE_MISMATCH",
                    f"Requested {code}, provider returned {returned_code}.",
                    endpoint="query_stock_basic",
                )
            if str(record["type"]).strip() != "1":
                raise BaoStockSourceError(
                    "UNSUPPORTED_ASSET_TYPE",
                    f"{code} is not a common stock in BaoStock stock_basic.",
                    endpoint="query_stock_basic",
                )
            exchange, ticker, symbol = _code_identity(code)
            list_date = _parse_date(record["ipoDate"], "query_stock_basic", "ipoDate")
            delist_date = _parse_date(
                record["outDate"],
                "query_stock_basic",
                "outDate",
                nullable=True,
            )
            rows.append(
                {
                    "listing_id": f"{exchange}:{ticker}:{list_date:%Y%m%d}",
                    "symbol": symbol,
                    "ticker": ticker,
                    "exchange": exchange,
                    "asset_type": "COMMON_STOCK",
                    "name": str(record["code_name"]).strip(),
                    "list_date": list_date,
                    "delist_date": delist_date,
                    "board": None,
                    "lot_size": 100,
                    "price_tick": "0.01",
                    "currency": "CNY",
                    "source": SOURCE,
                    "source_symbol": code,
                    "market_available_at": fetched_at,
                    "system_available_at": fetched_at,
                    "data_version": data_version,
                }
            )
        frame = _frame("instruments", rows).sort_values("listing_id").reset_index(drop=True)
        return get_schema("instruments").validate(frame)

    def _load_calendar(
        self,
        *,
        exchanges: frozenset[str],
        start_date: date,
        end_date: date,
        data_version: str,
        fetched_at: datetime,
    ) -> pd.DataFrame:
        raw = self._request(
            "query_trade_dates",
            required_columns={"calendar_date", "is_trading_day"},
            required_nonempty=True,
            start_date=start_date.isoformat(),
            end_date=end_date.isoformat(),
        )
        self._reject_duplicates(raw, "query_trade_dates", ["calendar_date"])
        rows: list[dict[str, object]] = []
        for record in raw.to_dict("records"):
            calendar_date = _parse_date(
                record["calendar_date"], "query_trade_dates", "calendar_date"
            )
            is_open = _provider_bool(record["is_trading_day"], "query_trade_dates")
            for exchange in sorted(exchanges):
                rows.append(
                    {
                        "exchange": exchange,
                        "calendar_date": calendar_date,
                        "is_open": is_open,
                        "session_open": time(9, 30) if is_open else None,
                        "session_close": time(15, 0) if is_open else None,
                        "market_available_at": fetched_at,
                        "system_available_at": fetched_at,
                        "data_version": data_version,
                    }
                )
        frame = _frame("trading_calendar", rows)
        frame = frame.sort_values(["calendar_date", "exchange"]).reset_index(drop=True)
        return get_schema("trading_calendar").validate(frame)

    def _load_history(
        self,
        *,
        codes: tuple[str, ...],
        instruments: pd.DataFrame,
        calendar: pd.DataFrame,
        start_date: date,
        end_date: date,
        data_version: str,
        fetched_at: datetime,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        listing_by_code = instruments.set_index("source_symbol")["listing_id"].to_dict()
        bars_rows: list[dict[str, object]] = []
        status_rows: list[dict[str, object]] = []
        observed_status: set[tuple[str, date]] = set()
        for code in codes:
            raw = self._request(
                "query_history_k_data_plus",
                code,
                required_columns=set(_HISTORY_FIELDS.split(",")),
                required_nonempty=False,
                fields=_HISTORY_FIELDS,
                start_date=start_date.isoformat(),
                end_date=end_date.isoformat(),
                frequency="d",
                adjustflag="3",
            )
            self._reject_duplicates(raw, "query_history_k_data_plus", ["date", "code"])
            for record in raw.to_dict("records"):
                returned_code = _normalize_code(record["code"])
                if returned_code != code:
                    raise BaoStockSourceError(
                        "HISTORY_CODE_MISMATCH",
                        f"Requested {code}, provider returned {returned_code}.",
                        endpoint="query_history_k_data_plus",
                    )
                if str(record["adjustflag"]).strip() != "3":
                    raise BaoStockSourceError(
                        "ADJUSTMENT_MODE_MISMATCH",
                        "Daily bars must be requested without price adjustment.",
                        endpoint="query_history_k_data_plus",
                    )
                trading_date = _parse_date(record["date"], "query_history_k_data_plus", "date")
                if trading_date < start_date or trading_date > end_date:
                    raise BaoStockSourceError(
                        "HISTORY_DATE_OUT_OF_RANGE",
                        f"Provider returned {trading_date} outside the requested range.",
                        endpoint="query_history_k_data_plus",
                    )
                market_time = _market_time(trading_date, time(16, 0))
                if fetched_at < market_time:
                    raise BaoStockSourceError(
                        "SOURCE_NOT_YET_AVAILABLE",
                        f"Final daily data for {trading_date} is not conservatively available.",
                        endpoint="query_history_k_data_plus",
                    )
                is_open_for_stock = _provider_bool(
                    record["tradestatus"], "query_history_k_data_plus"
                )
                is_st = _provider_bool(record["isST"], "query_history_k_data_plus")
                listing_id = listing_by_code[code]
                reasons = []
                if not is_open_for_stock:
                    reasons.append("SUSPENDED")
                if is_st:
                    reasons.append("ST")
                status_rows.append(
                    {
                        "listing_id": listing_id,
                        "trading_date": trading_date,
                        "is_suspended": not is_open_for_stock,
                        "is_st": is_st,
                        "status_reason": ";".join(reasons) or None,
                        "market_available_at": market_time,
                        "system_available_at": fetched_at,
                        "source": SOURCE,
                        "data_version": data_version,
                    }
                )
                observed_status.add((listing_id, trading_date))
                if not is_open_for_stock:
                    continue
                bars_rows.append(
                    {
                        "listing_id": listing_id,
                        "trading_date": trading_date,
                        "open": _number(record["open"], "query_history_k_data_plus", "open"),
                        "high": _number(record["high"], "query_history_k_data_plus", "high"),
                        "low": _number(record["low"], "query_history_k_data_plus", "low"),
                        "close": _number(record["close"], "query_history_k_data_plus", "close"),
                        "prev_close": _nullable_number(
                            record["preclose"], "query_history_k_data_plus", "preclose"
                        ),
                        "volume": _number(record["volume"], "query_history_k_data_plus", "volume"),
                        "amount": _nullable_number(
                            record["amount"], "query_history_k_data_plus", "amount"
                        ),
                        "limit_up": None,
                        "limit_down": None,
                        "market_available_at": market_time,
                        "system_available_at": fetched_at,
                        "source": SOURCE,
                        "source_row_id": f"{SOURCE}:daily:{trading_date}:{code}",
                        "data_version": data_version,
                    }
                )
        self._require_complete_status(
            observed=observed_status,
            instruments=instruments,
            calendar=calendar,
            start_date=start_date,
            end_date=end_date,
        )
        bars = _frame("bars_daily", bars_rows)
        status = _frame("daily_status", status_rows)
        bars = bars.sort_values(["trading_date", "listing_id"]).reset_index(drop=True)
        status = status.sort_values(["trading_date", "listing_id"]).reset_index(drop=True)
        return get_schema("bars_daily").validate(bars), get_schema("daily_status").validate(status)

    def _load_adjustment_factors(
        self,
        *,
        codes: tuple[str, ...],
        instruments: pd.DataFrame,
        end_date: date,
        data_version: str,
        fetched_at: datetime,
    ) -> pd.DataFrame:
        instrument_by_code = instruments.set_index("source_symbol").to_dict("index")
        rows: list[dict[str, object]] = []
        for code in codes:
            instrument = instrument_by_code[code]
            list_date = instrument["list_date"]
            raw = self._request(
                "query_adjust_factor",
                required_columns={
                    "code",
                    "dividOperateDate",
                    "foreAdjustFactor",
                    "backAdjustFactor",
                    "adjustFactor",
                },
                required_nonempty=True,
                code=code,
                start_date=list_date.isoformat(),
                end_date=end_date.isoformat(),
            )
            self._reject_duplicates(raw, "query_adjust_factor", ["code", "dividOperateDate"])
            for record in raw.to_dict("records"):
                returned_code = _normalize_code(record["code"])
                if returned_code != code:
                    raise BaoStockSourceError(
                        "ADJUSTMENT_CODE_MISMATCH",
                        f"Requested {code}, provider returned {returned_code}.",
                        endpoint="query_adjust_factor",
                    )
                effective_date = _parse_date(
                    record["dividOperateDate"], "query_adjust_factor", "dividOperateDate"
                )
                if effective_date < list_date or effective_date > end_date:
                    raise BaoStockSourceError(
                        "ADJUSTMENT_DATE_OUT_OF_RANGE",
                        f"Provider returned adjustment date {effective_date} "
                        "outside the listing slice.",
                        endpoint="query_adjust_factor",
                    )
                # BaoStock does not publish a precise availability timestamp. V1 only exposes
                # the factor after that effective trading day's close.
                market_time = _market_time(effective_date, time(16, 0))
                rows.append(
                    {
                        "listing_id": instrument["listing_id"],
                        "effective_date": effective_date,
                        "adj_factor": _number(
                            record["backAdjustFactor"],
                            "query_adjust_factor",
                            "backAdjustFactor",
                        ),
                        "market_available_at": market_time,
                        "system_available_at": fetched_at,
                        "source": SOURCE,
                        "data_version": data_version,
                    }
                )
        frame = _frame("adjustment_factors", rows)
        frame = frame.sort_values(["effective_date", "listing_id"]).reset_index(drop=True)
        return get_schema("adjustment_factors").validate(frame)

    def _request(
        self,
        method_name: str,
        *args: object,
        required_columns: set[str],
        required_nonempty: bool,
        **kwargs: object,
    ) -> pd.DataFrame:
        started_at = datetime.now(UTC)
        try:
            result = getattr(self._client, method_name)(*args, **kwargs)
        except Exception as exc:
            self._record_evidence(
                endpoint=method_name,
                args=args,
                kwargs=kwargs,
                started_at=started_at,
                status=EvidenceStatus.EXCEPTION,
                error_message=str(exc),
            )
            raise BaoStockSourceError(
                "PROVIDER_REQUEST_FAILED",
                str(exc),
                endpoint=method_name,
            ) from exc
        if str(result.error_code) != "0":
            self._record_evidence(
                endpoint=method_name,
                args=args,
                kwargs=kwargs,
                started_at=started_at,
                status=EvidenceStatus.PROVIDER_ERROR,
                error_code=str(result.error_code),
                error_message=str(result.error_msg),
            )
            raise BaoStockSourceError(
                "PROVIDER_ERROR",
                f"{result.error_code}: {result.error_msg}",
                endpoint=method_name,
            )
        fields = [str(field) for field in result.fields]
        rows: list[list[str]] = []
        try:
            while result.next():
                rows.append([str(value) for value in result.get_row_data()])
        except Exception as exc:
            self._record_evidence(
                endpoint=method_name,
                args=args,
                kwargs=kwargs,
                started_at=started_at,
                status=EvidenceStatus.EXCEPTION,
                error_message=str(exc),
                fields=fields,
                rows=rows,
            )
            raise BaoStockSourceError(
                "PROVIDER_ITERATION_FAILED",
                str(exc),
                endpoint=method_name,
            ) from exc
        self._record_evidence(
            endpoint=method_name,
            args=args,
            kwargs=kwargs,
            started_at=started_at,
            status=EvidenceStatus.SUCCESS,
            fields=fields,
            rows=rows,
        )
        missing = sorted(required_columns - set(fields))
        if missing:
            raise BaoStockSourceError(
                "MISSING_PROVIDER_COLUMNS",
                f"Required fields are missing: {', '.join(missing)}",
                endpoint=method_name,
            )
        invalid_width = next((len(row) for row in rows if len(row) != len(fields)), None)
        if invalid_width is not None:
            raise BaoStockSourceError(
                "PROVIDER_ROW_WIDTH_MISMATCH",
                f"Expected {len(fields)} values, observed {invalid_width}.",
                endpoint=method_name,
            )
        frame = pd.DataFrame(rows, columns=fields)
        if required_nonempty and frame.empty:
            raise BaoStockSourceError(
                "EMPTY_PROVIDER_RESPONSE",
                "A required provider response was empty.",
                endpoint=method_name,
            )
        return frame

    def _record_evidence(
        self,
        *,
        endpoint: str,
        args: tuple[object, ...],
        kwargs: dict[str, object],
        started_at: datetime,
        status: EvidenceStatus,
        error_code: str | None = None,
        error_message: str | None = None,
        fields: list[str] | None = None,
        rows: list[list[str]] | None = None,
    ) -> None:
        self._evidence_sink.record(
            ProviderRequestEvidence(
                endpoint=endpoint,
                request_args=args,
                request_kwargs=kwargs,
                started_at=started_at,
                finished_at=datetime.now(UTC),
                status=status,
                provider_error_code=error_code,
                provider_error_message=error_message,
                fields=tuple(fields or ()),
                rows=tuple(tuple(row) for row in (rows or ())),
            )
        )

    def _login(self) -> None:
        try:
            result = self._client.login()
        except Exception as exc:
            raise BaoStockSourceError("LOGIN_FAILED", str(exc), endpoint="login") from exc
        if str(result.error_code) != "0":
            raise BaoStockSourceError(
                "LOGIN_FAILED",
                f"{result.error_code}: {result.error_msg}",
                endpoint="login",
            )

    def _logout(self, *, ignore_error: bool) -> None:
        try:
            result = self._client.logout()
        except Exception as exc:
            if not ignore_error:
                raise BaoStockSourceError("LOGOUT_FAILED", str(exc), endpoint="logout") from exc
            return
        if str(result.error_code) != "0" and not ignore_error:
            raise BaoStockSourceError(
                "LOGOUT_FAILED",
                f"{result.error_code}: {result.error_msg}",
                endpoint="logout",
            )

    @staticmethod
    def _validate_request(
        *, codes: tuple[str, ...], start_date: date, end_date: date
    ) -> tuple[str, ...]:
        if end_date < start_date:
            raise BaoStockSourceError("INVALID_DATE_RANGE", "end_date cannot precede start_date.")
        if not codes:
            raise BaoStockSourceError("EMPTY_UNIVERSE", "At least one stock code is required.")
        normalized = tuple(_normalize_code(code) for code in codes)
        if len(normalized) != len(set(normalized)):
            raise BaoStockSourceError("DUPLICATE_UNIVERSE_CODE", "Stock codes must be unique.")
        return normalized

    @staticmethod
    def _reject_duplicates(frame: pd.DataFrame, endpoint: str, columns: list[str]) -> None:
        duplicated = frame.duplicated(subset=columns, keep=False)
        if duplicated.any():
            raise BaoStockSourceError(
                "DUPLICATE_PROVIDER_KEY",
                f"Provider keys must be unique: {', '.join(columns)}.",
                endpoint=endpoint,
            )

    @staticmethod
    def _require_complete_status(
        *,
        observed: set[tuple[str, date]],
        instruments: pd.DataFrame,
        calendar: pd.DataFrame,
        start_date: date,
        end_date: date,
    ) -> None:
        open_by_exchange = {
            exchange: set(group.loc[group["is_open"], "calendar_date"])
            for exchange, group in calendar.groupby("exchange")
        }
        expected: set[tuple[str, date]] = set()
        for record in instruments.to_dict("records"):
            active_start = max(start_date, record["list_date"])
            active_end = min(end_date, record["delist_date"] or end_date)
            for trading_date in open_by_exchange[record["exchange"]]:
                if active_start <= trading_date <= active_end:
                    expected.add((record["listing_id"], trading_date))
        missing = sorted(expected - observed, key=lambda item: (item[1], item[0]))
        if missing:
            sample = ", ".join(f"{listing_id}@{day}" for listing_id, day in missing[:20])
            raise BaoStockSourceError(
                "MISSING_DAILY_STATUS",
                f"BaoStock omitted active stock-day rows: {sample}",
                endpoint="query_history_k_data_plus",
            )

    @staticmethod
    def _validate_factor_references(factors: pd.DataFrame, instruments: pd.DataFrame) -> None:
        known = set(instruments["listing_id"])
        unknown = sorted(set(factors["listing_id"]) - known)
        if unknown:
            raise BaoStockSourceError(
                "UNKNOWN_FACTOR_LISTING",
                f"Adjustment factors reference unknown listings: {', '.join(unknown[:20])}",
                endpoint="query_adjust_factor",
            )


def _normalize_code(value: object) -> str:
    code = str(value).strip().lower()
    parts = code.split(".")
    if len(parts) != 2 or parts[0] not in _SUPPORTED_PREFIXES:
        raise BaoStockSourceError(
            "INVALID_BAOSTOCK_CODE",
            f"Expected sh.600000 or sz.000001 format, observed {value!r}.",
        )
    prefix, ticker = parts
    if len(ticker) != 6 or not ticker.isdigit():
        raise BaoStockSourceError(
            "INVALID_BAOSTOCK_CODE",
            f"Expected a six-digit ticker, observed {value!r}.",
        )
    return f"{prefix}.{ticker}"


def _code_identity(code: str) -> tuple[str, str, str]:
    prefix, ticker = code.split(".")
    exchange = _SUPPORTED_PREFIXES[prefix]
    suffix = "SH" if exchange == "SSE" else "SZ"
    return exchange, ticker, f"{ticker}.{suffix}"


def _parse_date(
    value: object,
    endpoint: str,
    column: str,
    *,
    nullable: bool = False,
) -> date | None:
    text = str(value).strip() if value is not None else ""
    if not text and nullable:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise BaoStockSourceError(
            "INVALID_PROVIDER_DATE",
            f"Invalid {column}: {value!r}",
            endpoint=endpoint,
        ) from exc


def _provider_bool(value: object, endpoint: str) -> bool:
    text = str(value).strip()
    if text == "1":
        return True
    if text == "0":
        return False
    raise BaoStockSourceError(
        "INVALID_PROVIDER_BOOLEAN",
        f"Expected 0 or 1, observed {value!r}.",
        endpoint=endpoint,
    )


def _number(value: object, endpoint: str, column: str) -> float:
    text = str(value).strip() if value is not None else ""
    try:
        number = float(text)
    except ValueError as exc:
        raise BaoStockSourceError(
            "INVALID_PROVIDER_NUMBER",
            f"Invalid {column}: {value!r}",
            endpoint=endpoint,
        ) from exc
    if not math.isfinite(number):
        raise BaoStockSourceError(
            "INVALID_PROVIDER_NUMBER",
            f"Invalid {column}: {value!r}",
            endpoint=endpoint,
        )
    return number


def _nullable_number(value: object, endpoint: str, column: str) -> float | None:
    text = str(value).strip() if value is not None else ""
    if not text:
        return None
    return _number(value, endpoint, column)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise BaoStockSourceError(
            "NAIVE_SYSTEM_TIMESTAMP",
            "system_available_at must include a timezone.",
        )
    return value.astimezone(UTC)


def _market_time(trading_date: date, local_time: time) -> datetime:
    return datetime.combine(trading_date, local_time, tzinfo=SHANGHAI).astimezone(UTC)


def _frame(table_name: str, rows: list[dict[str, object]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=get_schema(table_name).column_names)
