"""Tushare Pro adapter that normalizes provider responses into project contracts."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any, Protocol, Self
from zoneinfo import ZoneInfo

import pandas as pd

from ashare_quant.data.schema import get_schema

SOURCE = "tushare_pro"
TOKEN_ENV_VAR = "TUSHARE_TOKEN"
SUPPORTED_EXCHANGES = frozenset({"SSE", "SZSE"})
EARLIEST_ST_DATE = date(2016, 1, 1)
SHANGHAI = ZoneInfo("Asia/Shanghai")

_STOCK_FIELDS = "ts_code,symbol,name,market,exchange,list_date,delist_date"
_CALENDAR_FIELDS = "exchange,cal_date,is_open"
_DAILY_FIELDS = "ts_code,trade_date,open,high,low,close,pre_close,vol,amount"
_LIMIT_FIELDS = "ts_code,trade_date,up_limit,down_limit"
_ADJUSTMENT_FIELDS = "ts_code,trade_date,adj_factor"
_SUSPENSION_FIELDS = "ts_code,trade_date,suspend_type,suspend_timing"
_ST_FIELDS = "ts_code,trade_date,name,type"

_RESPONSE_LIMITS = {
    "stock_basic": 6000,
    "daily": 6000,
    "stk_limit": 5800,
    "stock_st": 1000,
}

_BOARD_NAMES = {
    "主板": "MAIN",
    "中小板": "SME",
    "创业板": "CHINEXT",
    "科创板": "STAR",
}


class TushareProClient(Protocol):
    """Small provider boundary used by the adapter and replaceable in tests."""

    def stock_basic(self, **kwargs: Any) -> pd.DataFrame: ...

    def trade_cal(self, **kwargs: Any) -> pd.DataFrame: ...

    def daily(self, **kwargs: Any) -> pd.DataFrame: ...

    def stk_limit(self, **kwargs: Any) -> pd.DataFrame: ...

    def adj_factor(self, **kwargs: Any) -> pd.DataFrame: ...

    def suspend_d(self, **kwargs: Any) -> pd.DataFrame: ...

    def stock_st(self, **kwargs: Any) -> pd.DataFrame: ...


class TushareSourceError(RuntimeError):
    """Machine-readable failure raised before incomplete provider data can be published."""

    def __init__(self, code: str, message: str, *, endpoint: str | None = None) -> None:
        self.code = code
        self.endpoint = endpoint
        location = f" endpoint={endpoint}" if endpoint else ""
        super().__init__(f"{code}:{location} {message}".strip())


@dataclass(frozen=True, slots=True)
class TushareMarketDay:
    """Normalized tables fetched atomically for one trading date."""

    bars_daily: pd.DataFrame
    daily_status: pd.DataFrame
    adjustment_factors: pd.DataFrame


class TushareDataSource:
    """Fetch Tushare data and expose only the project's stable table contracts."""

    def __init__(self, client: TushareProClient) -> None:
        self._client = client

    @classmethod
    def from_environment(cls, env_var: str = TOKEN_ENV_VAR) -> Self:
        """Build a real client without accepting or logging a token in application code."""

        token = os.environ.get(env_var, "").strip()
        if not token:
            raise TushareSourceError(
                "MISSING_TUSHARE_TOKEN",
                f"Set the {env_var} environment variable before using the real client.",
            )
        try:
            import tushare as ts
        except ImportError as exc:
            raise TushareSourceError(
                "TUSHARE_DEPENDENCY_MISSING",
                "Install the optional 'tushare' dependency group.",
            ) from exc
        return cls(ts.pro_api(token))

    def load_instruments(
        self,
        *,
        data_version: str,
        system_available_at: datetime,
    ) -> pd.DataFrame:
        """Load listed, paused-listing, and delisted Shanghai/Shenzhen stocks."""

        fetched_at = _as_utc(system_available_at)
        responses = [
            self._request(
                "stock_basic",
                required_columns={
                    "ts_code",
                    "symbol",
                    "name",
                    "market",
                    "exchange",
                    "list_date",
                    "delist_date",
                },
                required_nonempty=status == "L",
                exchange="",
                list_status=status,
                fields=_STOCK_FIELDS,
            )
            for status in ("L", "P", "D")
        ]
        raw = pd.concat(responses, ignore_index=True)
        raw = raw.loc[raw["exchange"].isin(SUPPORTED_EXCHANGES)].copy()
        if raw.empty:
            raise TushareSourceError(
                "EMPTY_SUPPORTED_UNIVERSE",
                "No SSE or SZSE instruments were returned.",
                endpoint="stock_basic",
            )
        self._reject_duplicate_keys(raw, "stock_basic", ["ts_code", "list_date"])

        rows: list[dict[str, object]] = []
        for record in raw.to_dict("records"):
            list_date = _parse_yyyymmdd(
                record["list_date"], endpoint="stock_basic", column="list_date"
            )
            delist_date = _parse_yyyymmdd(
                record["delist_date"],
                endpoint="stock_basic",
                column="delist_date",
                nullable=True,
            )
            exchange = str(record["exchange"])
            ticker = str(record["symbol"]).zfill(6)
            source_symbol = str(record["ts_code"])
            market = str(record["market"]).strip()
            rows.append(
                {
                    "listing_id": f"{exchange}:{ticker}:{list_date:%Y%m%d}",
                    "symbol": source_symbol,
                    "ticker": ticker,
                    "exchange": exchange,
                    "asset_type": "COMMON_STOCK",
                    "name": str(record["name"]),
                    "list_date": list_date,
                    "delist_date": delist_date,
                    "board": _BOARD_NAMES.get(market, market or None),
                    "lot_size": 100,
                    "price_tick": "0.01",
                    "currency": "CNY",
                    "source": SOURCE,
                    "source_symbol": source_symbol,
                    "market_available_at": fetched_at,
                    "system_available_at": fetched_at,
                    "data_version": data_version,
                }
            )

        frame = _frame("instruments", rows).sort_values("listing_id").reset_index(drop=True)
        return get_schema("instruments").validate(frame)

    def load_calendar(
        self,
        *,
        start_date: date,
        end_date: date,
        data_version: str,
        system_available_at: datetime,
    ) -> pd.DataFrame:
        """Load independent SSE and SZSE calendars, including closed natural dates."""

        if end_date < start_date:
            raise TushareSourceError("INVALID_DATE_RANGE", "end_date cannot precede start_date.")
        fetched_at = _as_utc(system_available_at)
        responses = [
            self._request(
                "trade_cal",
                required_columns={"exchange", "cal_date", "is_open"},
                required_nonempty=True,
                exchange=exchange,
                start_date=start_date.strftime("%Y%m%d"),
                end_date=end_date.strftime("%Y%m%d"),
                fields=_CALENDAR_FIELDS,
            )
            for exchange in sorted(SUPPORTED_EXCHANGES)
        ]
        raw = pd.concat(responses, ignore_index=True)
        self._reject_duplicate_keys(raw, "trade_cal", ["exchange", "cal_date"])

        rows: list[dict[str, object]] = []
        for record in raw.to_dict("records"):
            exchange = str(record["exchange"])
            if exchange not in SUPPORTED_EXCHANGES:
                raise TushareSourceError(
                    "UNSUPPORTED_EXCHANGE",
                    f"Unexpected calendar exchange: {exchange}",
                    endpoint="trade_cal",
                )
            is_open = _parse_provider_bool(record["is_open"], endpoint="trade_cal")
            rows.append(
                {
                    "exchange": exchange,
                    "calendar_date": _parse_yyyymmdd(
                        record["cal_date"], endpoint="trade_cal", column="cal_date"
                    ),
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

    def load_market_day(
        self,
        *,
        trading_date: date,
        instruments: pd.DataFrame,
        data_version: str,
        system_available_at: datetime,
    ) -> TushareMarketDay:
        """Load all provider pieces for one date or fail without returning a partial batch."""

        if trading_date < EARLIEST_ST_DATE:
            raise TushareSourceError(
                "UNSUPPORTED_ST_HISTORY",
                "V1 daily ST coverage starts on 2016-01-01.",
                endpoint="stock_st",
            )
        fetched_at = _as_utc(system_available_at)
        get_schema("instruments").validate(instruments)
        active = self._active_supported_instruments(instruments, trading_date)
        required = not active.empty
        trade_date = trading_date.strftime("%Y%m%d")

        daily = self._supported_rows(
            self._request(
                "daily",
                required_columns={
                    "ts_code",
                    "trade_date",
                    "open",
                    "high",
                    "low",
                    "close",
                    "pre_close",
                    "vol",
                    "amount",
                },
                required_nonempty=required,
                trade_date=trade_date,
                fields=_DAILY_FIELDS,
            )
        )
        limits = self._supported_rows(
            self._request(
                "stk_limit",
                required_columns={"ts_code", "trade_date", "up_limit", "down_limit"},
                required_nonempty=required,
                trade_date=trade_date,
                fields=_LIMIT_FIELDS,
            )
        )
        factors = self._supported_rows(
            self._request(
                "adj_factor",
                required_columns={"ts_code", "trade_date", "adj_factor"},
                required_nonempty=required,
                trade_date=trade_date,
                fields=_ADJUSTMENT_FIELDS,
            )
        )
        suspensions = self._supported_rows(
            self._request(
                "suspend_d",
                required_columns={"ts_code", "trade_date"},
                required_nonempty=False,
                trade_date=trade_date,
                suspend_type="S",
                fields=_SUSPENSION_FIELDS,
            )
        )
        st_rows = self._supported_rows(
            self._request(
                "stock_st",
                required_columns={"ts_code", "trade_date"},
                required_nonempty=False,
                trade_date=trade_date,
                fields=_ST_FIELDS,
            )
        )

        for endpoint, frame in (
            ("daily", daily),
            ("stk_limit", limits),
            ("adj_factor", factors),
            ("suspend_d", suspensions),
            ("stock_st", st_rows),
        ):
            self._reject_duplicate_keys(frame, endpoint, ["ts_code"])
            self._reject_unknown_symbols(frame, endpoint, active)

        active_symbols = set(active["source_symbol"])
        daily_symbols = set(daily["ts_code"])
        suspended_symbols = set(suspensions["ts_code"])
        missing_bars = sorted(active_symbols - daily_symbols - suspended_symbols)
        if missing_bars:
            missing_summary = ", ".join(missing_bars[:20])
            raise TushareSourceError(
                "UNEXPLAINED_MISSING_BAR",
                f"Active, non-suspended instruments have no daily bar: {missing_summary}",
                endpoint="daily",
            )
        self._require_related_rows(daily_symbols, limits, "stk_limit", "daily limit")
        self._require_related_rows(daily_symbols, factors, "adj_factor", "adjustment factor")

        listing_by_symbol = active.set_index("source_symbol")["listing_id"].to_dict()
        bars_time = _market_time(trading_date, time(16, 0))
        factors_time = _market_time(trading_date, time(9, 20))
        if required and fetched_at < bars_time:
            raise TushareSourceError(
                "SOURCE_NOT_YET_AVAILABLE",
                "The acquisition time precedes the conservative daily publication time.",
                endpoint="daily",
            )

        limit_by_symbol = limits.set_index("ts_code").to_dict("index")
        bars_rows: list[dict[str, object]] = []
        for record in daily.to_dict("records"):
            symbol = str(record["ts_code"])
            limit = limit_by_symbol[symbol]
            bars_rows.append(
                {
                    "listing_id": listing_by_symbol[symbol],
                    "trading_date": trading_date,
                    "open": _number(record["open"], "daily", "open"),
                    "high": _number(record["high"], "daily", "high"),
                    "low": _number(record["low"], "daily", "low"),
                    "close": _number(record["close"], "daily", "close"),
                    "prev_close": _nullable_number(record["pre_close"], "daily", "pre_close"),
                    "volume": _number(record["vol"], "daily", "vol") * 100.0,
                    "amount": _nullable_number(record["amount"], "daily", "amount", scale=1000),
                    "limit_up": _nullable_number(limit["up_limit"], "stk_limit", "up_limit"),
                    "limit_down": _nullable_number(limit["down_limit"], "stk_limit", "down_limit"),
                    "market_available_at": bars_time,
                    "system_available_at": fetched_at,
                    "source": SOURCE,
                    "source_row_id": f"{SOURCE}:daily:{trade_date}:{symbol}",
                    "data_version": data_version,
                }
            )

        suspended_by_symbol = suspensions.set_index("ts_code").to_dict("index")
        st_by_symbol = st_rows.set_index("ts_code").to_dict("index")
        status_rows: list[dict[str, object]] = []
        for record in active.to_dict("records"):
            symbol = str(record["source_symbol"])
            suspended = symbol in suspended_by_symbol
            is_st = symbol in st_by_symbol
            reasons: list[str] = []
            if suspended:
                detail = suspended_by_symbol[symbol].get("suspend_timing")
                reasons.append(f"SUSPENDED{f':{detail}' if _has_value(detail) else ''}")
            if is_st:
                detail = st_by_symbol[symbol].get("type")
                reasons.append(f"ST{f':{detail}' if _has_value(detail) else ''}")
            status_rows.append(
                {
                    "listing_id": record["listing_id"],
                    "trading_date": trading_date,
                    "is_suspended": suspended,
                    "is_st": is_st,
                    "status_reason": ";".join(reasons) or None,
                    "market_available_at": fetched_at,
                    "system_available_at": fetched_at,
                    "source": SOURCE,
                    "data_version": data_version,
                }
            )

        factor_by_symbol = factors.set_index("ts_code").to_dict("index")
        factor_rows = [
            {
                "listing_id": listing_by_symbol[symbol],
                "effective_date": trading_date,
                "adj_factor": _number(
                    factor_by_symbol[symbol]["adj_factor"], "adj_factor", "adj_factor"
                ),
                "market_available_at": factors_time,
                "system_available_at": fetched_at,
                "source": SOURCE,
                "data_version": data_version,
            }
            for symbol in sorted(daily_symbols)
        ]

        bars_frame = (
            _frame("bars_daily", bars_rows).sort_values("listing_id").reset_index(drop=True)
        )
        status_frame = (
            _frame("daily_status", status_rows).sort_values("listing_id").reset_index(drop=True)
        )
        factor_frame = (
            _frame("adjustment_factors", factor_rows)
            .sort_values("listing_id")
            .reset_index(drop=True)
        )
        get_schema("bars_daily").validate(bars_frame)
        get_schema("daily_status").validate(status_frame)
        get_schema("adjustment_factors").validate(factor_frame)
        return TushareMarketDay(bars_frame, status_frame, factor_frame)

    def _request(
        self,
        endpoint: str,
        *,
        required_columns: set[str],
        required_nonempty: bool,
        **parameters: object,
    ) -> pd.DataFrame:
        try:
            method = getattr(self._client, endpoint)
            response = method(**parameters)
        except Exception as exc:
            raise TushareSourceError(
                "PROVIDER_REQUEST_FAILED", str(exc), endpoint=endpoint
            ) from exc
        if not isinstance(response, pd.DataFrame):
            raise TushareSourceError(
                "INVALID_PROVIDER_RESPONSE",
                "Expected a pandas DataFrame.",
                endpoint=endpoint,
            )
        missing = sorted(required_columns - set(response.columns))
        if missing:
            raise TushareSourceError(
                "MISSING_PROVIDER_COLUMNS",
                f"Missing columns: {', '.join(missing)}",
                endpoint=endpoint,
            )
        if required_nonempty and response.empty:
            raise TushareSourceError(
                "EMPTY_PROVIDER_RESPONSE",
                "A required endpoint returned no rows.",
                endpoint=endpoint,
            )
        limit = _RESPONSE_LIMITS.get(endpoint)
        if limit is not None and len(response) >= limit:
            raise TushareSourceError(
                "PROVIDER_RESPONSE_LIMIT_REACHED",
                f"Returned {len(response)} rows, reaching the documented limit {limit}.",
                endpoint=endpoint,
            )
        return response.copy()

    @staticmethod
    def _active_supported_instruments(
        instruments: pd.DataFrame, trading_date: date
    ) -> pd.DataFrame:
        supported = instruments["exchange"].isin(SUPPORTED_EXCHANGES)
        active = (instruments["list_date"] <= trading_date) & (
            instruments["delist_date"].isna() | (instruments["delist_date"] >= trading_date)
        )
        result = instruments.loc[supported & active].copy()
        duplicated = result["source_symbol"].duplicated(keep=False)
        if duplicated.any():
            symbols = sorted(set(result.loc[duplicated, "source_symbol"]))
            symbol_summary = ", ".join(symbols[:20])
            raise TushareSourceError(
                "DUPLICATE_SOURCE_SYMBOL",
                f"Active instruments map one source symbol more than once: {symbol_summary}",
            )
        return result

    @staticmethod
    def _supported_rows(frame: pd.DataFrame) -> pd.DataFrame:
        symbols = frame["ts_code"].astype(str)
        supported = symbols.str.endswith((".SH", ".SZ"))
        return frame.loc[supported].copy()

    @staticmethod
    def _reject_duplicate_keys(frame: pd.DataFrame, endpoint: str, keys: list[str]) -> None:
        duplicated = frame.duplicated(subset=keys, keep=False)
        if duplicated.any():
            raise TushareSourceError(
                "DUPLICATE_PROVIDER_KEY",
                f"Duplicate key for {', '.join(keys)}.",
                endpoint=endpoint,
            )

    @staticmethod
    def _reject_unknown_symbols(frame: pd.DataFrame, endpoint: str, active: pd.DataFrame) -> None:
        known = set(active["source_symbol"])
        unknown = sorted(set(frame["ts_code"]) - known)
        if unknown:
            raise TushareSourceError(
                "UNKNOWN_SOURCE_SYMBOL",
                f"Symbols are absent from the active instrument master: {', '.join(unknown[:20])}",
                endpoint=endpoint,
            )

    @staticmethod
    def _require_related_rows(
        daily_symbols: set[object], related: pd.DataFrame, endpoint: str, description: str
    ) -> None:
        missing = sorted(daily_symbols - set(related["ts_code"]))
        if missing:
            raise TushareSourceError(
                "MISSING_RELATED_PROVIDER_ROW",
                f"Missing {description} rows for: {', '.join(str(item) for item in missing[:20])}",
                endpoint=endpoint,
            )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise TushareSourceError(
            "NAIVE_SYSTEM_TIMESTAMP", "system_available_at must include a timezone."
        )
    return value.astimezone(UTC)


def _market_time(trading_date: date, local_time: time) -> datetime:
    return datetime.combine(trading_date, local_time, tzinfo=SHANGHAI).astimezone(UTC)


def _parse_yyyymmdd(
    value: object,
    *,
    endpoint: str,
    column: str,
    nullable: bool = False,
) -> date | None:
    if not _has_value(value):
        if nullable:
            return None
        raise TushareSourceError("INVALID_PROVIDER_DATE", f"{column} is empty.", endpoint=endpoint)
    try:
        return datetime.strptime(str(value), "%Y%m%d").date()
    except ValueError as exc:
        raise TushareSourceError(
            "INVALID_PROVIDER_DATE",
            f"{column} must use YYYYMMDD: {value!r}",
            endpoint=endpoint,
        ) from exc


def _parse_provider_bool(value: object, *, endpoint: str) -> bool:
    if value in (1, "1", True):
        return True
    if value in (0, "0", False):
        return False
    raise TushareSourceError(
        "INVALID_PROVIDER_BOOLEAN", f"Expected 0 or 1, got {value!r}.", endpoint=endpoint
    )


def _number(value: object, endpoint: str, column: str) -> float:
    if not _has_value(value):
        raise TushareSourceError(
            "INVALID_PROVIDER_NUMBER", f"{column} is empty.", endpoint=endpoint
        )
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise TushareSourceError(
            "INVALID_PROVIDER_NUMBER",
            f"{column} is not numeric: {value!r}",
            endpoint=endpoint,
        ) from exc


def _nullable_number(
    value: object, endpoint: str, column: str, *, scale: float = 1.0
) -> float | None:
    if not _has_value(value):
        return None
    return _number(value, endpoint, column) * scale


def _has_value(value: object) -> bool:
    return value is not None and not bool(pd.isna(value)) and str(value).strip() != ""


def _frame(table_name: str, rows: list[dict[str, object]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=get_schema(table_name).column_names)
