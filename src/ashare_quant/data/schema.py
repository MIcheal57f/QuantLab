"""Declarative schemas and blocking validation rules for normalized market data."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from numbers import Integral, Real
from types import MappingProxyType

import pandas as pd

from ashare_quant.data.errors import DataValidationError, ValidationIssue


class ColumnKind(StrEnum):
    """Semantic types used before values are written to Parquet."""

    STRING = "string"
    DATE = "date"
    TIMESTAMP = "timestamp"
    TIME = "time"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"


@dataclass(frozen=True, slots=True)
class ColumnSpec:
    """Column name, semantic type, nullability, and optional enum values."""

    name: str
    kind: ColumnKind
    nullable: bool = False
    allowed_values: frozenset[str] | None = None


FrameCheck = Callable[[pd.DataFrame], list[ValidationIssue]]


@dataclass(frozen=True, slots=True)
class TableSchema:
    """Exact normalized-table contract with vectorized business checks."""

    name: str
    columns: tuple[ColumnSpec, ...]
    primary_key: tuple[str, ...]
    checks: tuple[FrameCheck, ...] = ()
    allow_extra_columns: bool = False

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)

    def collect_issues(self, frame: pd.DataFrame) -> tuple[ValidationIssue, ...]:
        """Return every blocking issue without mutating or coercing the input frame."""

        if not isinstance(frame, pd.DataFrame):
            raise TypeError("frame must be a pandas DataFrame")

        issues: list[ValidationIssue] = []
        missing = [name for name in self.column_names if name not in frame.columns]
        if missing:
            issues.append(
                ValidationIssue(
                    code="MISSING_COLUMNS",
                    message=f"Required columns are missing: {', '.join(missing)}",
                )
            )

        if not self.allow_extra_columns:
            extras = [name for name in frame.columns if name not in self.column_names]
            if extras:
                issues.append(
                    ValidationIssue(
                        code="EXTRA_COLUMNS",
                        message=f"Unexpected columns are present: {', '.join(extras)}",
                    )
                )

        for spec in self.columns:
            if spec.name not in frame.columns:
                continue
            series = frame[spec.name]
            if not spec.nullable:
                null_mask = series.isna()
                if null_mask.any():
                    issues.append(
                        _issue_from_mask(
                            frame,
                            null_mask,
                            code="NULL_NOT_ALLOWED",
                            message="Null values are not allowed.",
                            column=spec.name,
                        )
                    )

            invalid_type = _invalid_type_mask(series, spec.kind)
            if invalid_type.any():
                issues.append(
                    _issue_from_mask(
                        frame,
                        invalid_type,
                        code="INVALID_TYPE",
                        message=f"Expected semantic type {spec.kind.value}.",
                        column=spec.name,
                    )
                )

            if spec.allowed_values is not None:
                invalid_enum = series.notna() & ~series.isin(spec.allowed_values)
                if invalid_enum.any():
                    allowed = ", ".join(sorted(spec.allowed_values))
                    issues.append(
                        _issue_from_mask(
                            frame,
                            invalid_enum,
                            code="INVALID_ENUM",
                            message=f"Allowed values: {allowed}.",
                            column=spec.name,
                        )
                    )

        if all(column in frame.columns for column in self.primary_key):
            duplicate_mask = frame.duplicated(subset=list(self.primary_key), keep=False)
            if duplicate_mask.any():
                issues.append(
                    _issue_from_mask(
                        frame,
                        duplicate_mask,
                        code="DUPLICATE_PRIMARY_KEY",
                        message=f"Primary key must be unique: {', '.join(self.primary_key)}.",
                    )
                )

        if not missing:
            for check in self.checks:
                issues.extend(check(frame))

        return tuple(issues)

    def validate(self, frame: pd.DataFrame) -> pd.DataFrame:
        """Return the original frame when valid; otherwise raise all collected issues."""

        issues = self.collect_issues(frame)
        if issues:
            raise DataValidationError(self.name, issues)
        return frame


def _is_value_of_kind(value: object, kind: ColumnKind) -> bool:
    if kind is ColumnKind.STRING:
        return isinstance(value, str)
    if kind is ColumnKind.DATE:
        return isinstance(value, date) and not isinstance(value, datetime)
    if kind is ColumnKind.TIMESTAMP:
        return (
            isinstance(value, datetime)
            and value.tzinfo is not None
            and value.utcoffset() is not None
        )
    if kind is ColumnKind.TIME:
        return isinstance(value, time)
    if kind is ColumnKind.INTEGER:
        return isinstance(value, Integral) and not isinstance(value, bool)
    if kind is ColumnKind.NUMBER:
        return isinstance(value, Real) and not isinstance(value, bool)
    if kind is ColumnKind.BOOLEAN:
        return isinstance(value, bool)
    raise AssertionError(f"Unhandled column kind: {kind}")


def _invalid_type_mask(series: pd.Series, kind: ColumnKind) -> pd.Series:
    return series.notna() & ~series.map(lambda value: _is_value_of_kind(value, kind))


def _row_labels(frame: pd.DataFrame, mask: pd.Series, limit: int = 20) -> tuple[str, ...]:
    return tuple(str(label) for label in frame.index[mask][:limit])


def _issue_from_mask(
    frame: pd.DataFrame,
    mask: pd.Series,
    *,
    code: str,
    message: str,
    column: str | None = None,
) -> ValidationIssue:
    return ValidationIssue(
        code=code,
        message=message,
        column=column,
        row_labels=_row_labels(frame, mask),
    )


def _numeric(frame: pd.DataFrame, column: str) -> pd.Series:
    return pd.to_numeric(frame[column], errors="coerce")


def _timestamp_order_check(frame: pd.DataFrame) -> list[ValidationIssue]:
    market = pd.to_datetime(frame["market_available_at"], errors="coerce", utc=True)
    system = pd.to_datetime(frame["system_available_at"], errors="coerce", utc=True)
    invalid = market.notna() & system.notna() & (system < market)
    if not invalid.any():
        return []
    return [
        _issue_from_mask(
            frame,
            invalid,
            code="SYSTEM_TIME_BEFORE_MARKET_TIME",
            message="system_available_at cannot precede market_available_at.",
        )
    ]


def _instrument_checks(frame: pd.DataFrame) -> list[ValidationIssue]:
    issues = _timestamp_order_check(frame)

    natural_key = ["data_version", "exchange", "ticker", "list_date"]
    duplicate_identity = frame.duplicated(subset=natural_key, keep=False)
    if duplicate_identity.any():
        issues.append(
            _issue_from_mask(
                frame,
                duplicate_identity,
                code="DUPLICATE_LISTING_IDENTITY",
                message="Exchange, ticker, and list_date must identify one listing_id.",
            )
        )

    list_dates = pd.to_datetime(frame["list_date"], errors="coerce")
    delist_dates = pd.to_datetime(frame["delist_date"], errors="coerce")
    invalid_dates = delist_dates.notna() & list_dates.notna() & (delist_dates < list_dates)
    if invalid_dates.any():
        issues.append(
            _issue_from_mask(
                frame,
                invalid_dates,
                code="DELIST_BEFORE_LIST",
                message="delist_date cannot precede list_date.",
                column="delist_date",
            )
        )

    invalid_lot = _numeric(frame, "lot_size").notna() & (_numeric(frame, "lot_size") <= 0)
    if invalid_lot.any():
        issues.append(
            _issue_from_mask(
                frame,
                invalid_lot,
                code="NON_POSITIVE_LOT_SIZE",
                message="lot_size must be greater than zero.",
                column="lot_size",
            )
        )

    def invalid_price_tick(value: object) -> bool:
        if pd.isna(value) or not isinstance(value, str):
            return False
        try:
            return Decimal(value) <= 0
        except InvalidOperation:
            return True

    invalid_tick = frame["price_tick"].map(invalid_price_tick)
    if invalid_tick.any():
        issues.append(
            _issue_from_mask(
                frame,
                invalid_tick,
                code="INVALID_PRICE_TICK",
                message="price_tick must be a positive decimal string.",
                column="price_tick",
            )
        )
    return issues


def _calendar_checks(frame: pd.DataFrame) -> list[ValidationIssue]:
    issues = _timestamp_order_check(frame)
    open_days = frame["is_open"] == True  # noqa: E712
    missing_session = open_days & (frame["session_open"].isna() | frame["session_close"].isna())
    if missing_session.any():
        issues.append(
            _issue_from_mask(
                frame,
                missing_session,
                code="OPEN_DAY_WITHOUT_SESSION",
                message="Open trading days require session_open and session_close.",
            )
        )
    return issues


def _bars_checks(frame: pd.DataFrame) -> list[ValidationIssue]:
    issues = _timestamp_order_check(frame)
    open_price = _numeric(frame, "open")
    high = _numeric(frame, "high")
    low = _numeric(frame, "low")
    close = _numeric(frame, "close")

    non_positive_price = (
        (open_price.notna() & (open_price <= 0))
        | (high.notna() & (high <= 0))
        | (low.notna() & (low <= 0))
        | (close.notna() & (close <= 0))
    )
    if non_positive_price.any():
        issues.append(
            _issue_from_mask(
                frame,
                non_positive_price,
                code="NON_POSITIVE_PRICE",
                message="OHLC prices must be greater than zero.",
            )
        )

    invalid_high = (
        high.notna()
        & open_price.notna()
        & close.notna()
        & (high < pd.concat([open_price, close], axis=1).max(axis=1))
    )
    if invalid_high.any():
        issues.append(
            _issue_from_mask(
                frame,
                invalid_high,
                code="INVALID_HIGH",
                message="high must be at least max(open, close).",
                column="high",
            )
        )

    invalid_low = (
        low.notna()
        & open_price.notna()
        & close.notna()
        & (low > pd.concat([open_price, close], axis=1).min(axis=1))
    )
    if invalid_low.any():
        issues.append(
            _issue_from_mask(
                frame,
                invalid_low,
                code="INVALID_LOW",
                message="low must be at most min(open, close).",
                column="low",
            )
        )

    invalid_range = high.notna() & low.notna() & (high < low)
    if invalid_range.any():
        issues.append(
            _issue_from_mask(
                frame,
                invalid_range,
                code="HIGH_BELOW_LOW",
                message="high cannot be below low.",
            )
        )

    volume = _numeric(frame, "volume")
    amount = _numeric(frame, "amount")
    negative_activity = (volume.notna() & (volume < 0)) | (amount.notna() & (amount < 0))
    if negative_activity.any():
        issues.append(
            _issue_from_mask(
                frame,
                negative_activity,
                code="NEGATIVE_ACTIVITY",
                message="volume and amount cannot be negative.",
            )
        )

    for column in ("limit_up", "limit_down"):
        values = _numeric(frame, column)
        invalid_limit = values.notna() & (values <= 0)
        if invalid_limit.any():
            issues.append(
                _issue_from_mask(
                    frame,
                    invalid_limit,
                    code="NON_POSITIVE_LIMIT_PRICE",
                    message="Limit prices must be greater than zero when present.",
                    column=column,
                )
            )
    return issues


def _adjustment_checks(frame: pd.DataFrame) -> list[ValidationIssue]:
    issues = _timestamp_order_check(frame)
    factors = _numeric(frame, "adj_factor")
    invalid = factors.notna() & (factors <= 0)
    if invalid.any():
        issues.append(
            _issue_from_mask(
                frame,
                invalid,
                code="NON_POSITIVE_ADJUSTMENT_FACTOR",
                message="adj_factor must be greater than zero.",
                column="adj_factor",
            )
        )
    return issues


def _universe_checks(frame: pd.DataFrame) -> list[ValidationIssue]:
    issues = _timestamp_order_check(frame)
    coverage_start = pd.to_datetime(frame["coverage_start"], errors="coerce")
    coverage_end = pd.to_datetime(frame["coverage_end"], errors="coerce")
    invalid_range = coverage_start.notna() & coverage_end.notna() & (coverage_end < coverage_start)
    if invalid_range.any():
        issues.append(
            _issue_from_mask(
                frame,
                invalid_range,
                code="UNIVERSE_COVERAGE_REVERSED",
                message="coverage_end cannot precede coverage_start.",
            )
        )

    member_count = _numeric(frame, "expected_member_count")
    invalid_count = member_count.notna() & (member_count <= 0)
    if invalid_count.any():
        issues.append(
            _issue_from_mask(
                frame,
                invalid_count,
                code="NON_POSITIVE_UNIVERSE_SIZE",
                message="expected_member_count must be greater than zero.",
                column="expected_member_count",
            )
        )
    return issues


def _universe_membership_checks(frame: pd.DataFrame) -> list[ValidationIssue]:
    issues = _timestamp_order_check(frame)
    effective_from = pd.to_datetime(frame["effective_from"], errors="coerce")
    effective_to = pd.to_datetime(frame["effective_to"], errors="coerce")
    invalid_range = effective_from.notna() & effective_to.notna() & (effective_to < effective_from)
    if invalid_range.any():
        issues.append(
            _issue_from_mask(
                frame,
                invalid_range,
                code="MEMBERSHIP_RANGE_REVERSED",
                message="effective_to cannot precede effective_from.",
            )
        )
    return issues


def _column(
    name: str,
    kind: ColumnKind,
    *,
    nullable: bool = False,
    allowed: set[str] | None = None,
) -> ColumnSpec:
    return ColumnSpec(
        name=name,
        kind=kind,
        nullable=nullable,
        allowed_values=frozenset(allowed) if allowed is not None else None,
    )


INSTRUMENTS_SCHEMA = TableSchema(
    name="instruments",
    columns=(
        _column("listing_id", ColumnKind.STRING),
        _column("symbol", ColumnKind.STRING),
        _column("ticker", ColumnKind.STRING),
        _column("exchange", ColumnKind.STRING, allowed={"SSE", "SZSE", "BSE"}),
        _column("asset_type", ColumnKind.STRING, allowed={"COMMON_STOCK", "INDEX"}),
        _column("name", ColumnKind.STRING),
        _column("list_date", ColumnKind.DATE),
        _column("delist_date", ColumnKind.DATE, nullable=True),
        _column("board", ColumnKind.STRING, nullable=True),
        _column("lot_size", ColumnKind.INTEGER),
        _column("price_tick", ColumnKind.STRING),
        _column("currency", ColumnKind.STRING, allowed={"CNY"}),
        _column("source", ColumnKind.STRING),
        _column("source_symbol", ColumnKind.STRING),
        _column("market_available_at", ColumnKind.TIMESTAMP),
        _column("system_available_at", ColumnKind.TIMESTAMP),
        _column("data_version", ColumnKind.STRING),
    ),
    primary_key=("data_version", "listing_id"),
    checks=(_instrument_checks,),
)

TRADING_CALENDAR_SCHEMA = TableSchema(
    name="trading_calendar",
    columns=(
        _column("exchange", ColumnKind.STRING, allowed={"SSE", "SZSE", "BSE"}),
        _column("calendar_date", ColumnKind.DATE),
        _column("is_open", ColumnKind.BOOLEAN),
        _column("session_open", ColumnKind.TIME, nullable=True),
        _column("session_close", ColumnKind.TIME, nullable=True),
        _column("market_available_at", ColumnKind.TIMESTAMP),
        _column("system_available_at", ColumnKind.TIMESTAMP),
        _column("data_version", ColumnKind.STRING),
    ),
    primary_key=("data_version", "exchange", "calendar_date"),
    checks=(_calendar_checks,),
)

BARS_DAILY_SCHEMA = TableSchema(
    name="bars_daily",
    columns=(
        _column("listing_id", ColumnKind.STRING),
        _column("trading_date", ColumnKind.DATE),
        _column("open", ColumnKind.NUMBER),
        _column("high", ColumnKind.NUMBER),
        _column("low", ColumnKind.NUMBER),
        _column("close", ColumnKind.NUMBER),
        _column("prev_close", ColumnKind.NUMBER, nullable=True),
        _column("volume", ColumnKind.NUMBER),
        _column("amount", ColumnKind.NUMBER, nullable=True),
        _column("limit_up", ColumnKind.NUMBER, nullable=True),
        _column("limit_down", ColumnKind.NUMBER, nullable=True),
        _column("market_available_at", ColumnKind.TIMESTAMP),
        _column("system_available_at", ColumnKind.TIMESTAMP),
        _column("source", ColumnKind.STRING),
        _column("source_row_id", ColumnKind.STRING, nullable=True),
        _column("data_version", ColumnKind.STRING),
    ),
    primary_key=("data_version", "listing_id", "trading_date"),
    checks=(_bars_checks,),
)

DAILY_STATUS_SCHEMA = TableSchema(
    name="daily_status",
    columns=(
        _column("listing_id", ColumnKind.STRING),
        _column("trading_date", ColumnKind.DATE),
        _column("is_suspended", ColumnKind.BOOLEAN),
        _column("is_st", ColumnKind.BOOLEAN),
        _column("status_reason", ColumnKind.STRING, nullable=True),
        _column("market_available_at", ColumnKind.TIMESTAMP),
        _column("system_available_at", ColumnKind.TIMESTAMP),
        _column("source", ColumnKind.STRING),
        _column("data_version", ColumnKind.STRING),
    ),
    primary_key=("data_version", "listing_id", "trading_date"),
    checks=(_timestamp_order_check,),
)

ADJUSTMENT_FACTORS_SCHEMA = TableSchema(
    name="adjustment_factors",
    columns=(
        _column("listing_id", ColumnKind.STRING),
        _column("effective_date", ColumnKind.DATE),
        _column("adj_factor", ColumnKind.NUMBER),
        _column("market_available_at", ColumnKind.TIMESTAMP),
        _column("system_available_at", ColumnKind.TIMESTAMP),
        _column("source", ColumnKind.STRING),
        _column("data_version", ColumnKind.STRING),
    ),
    primary_key=("data_version", "listing_id", "effective_date"),
    checks=(_adjustment_checks,),
)

UNIVERSES_SCHEMA = TableSchema(
    name="universes",
    columns=(
        _column("universe_id", ColumnKind.STRING),
        _column("name", ColumnKind.STRING),
        _column(
            "universe_type",
            ColumnKind.STRING,
            allowed={"INDEX_CONSTITUENTS", "STATIC_RESEARCH"},
        ),
        _column("benchmark_symbol", ColumnKind.STRING, nullable=True),
        _column("expected_member_count", ColumnKind.INTEGER),
        _column("coverage_start", ColumnKind.DATE),
        _column("coverage_end", ColumnKind.DATE),
        _column("source", ColumnKind.STRING),
        _column("source_identifier", ColumnKind.STRING),
        _column("market_available_at", ColumnKind.TIMESTAMP),
        _column("system_available_at", ColumnKind.TIMESTAMP),
        _column("data_version", ColumnKind.STRING),
    ),
    primary_key=("data_version", "universe_id"),
    checks=(_universe_checks,),
)

UNIVERSE_MEMBERSHIPS_SCHEMA = TableSchema(
    name="universe_memberships",
    columns=(
        _column("universe_id", ColumnKind.STRING),
        _column("listing_id", ColumnKind.STRING),
        _column("effective_from", ColumnKind.DATE),
        _column("effective_to", ColumnKind.DATE),
        _column("market_available_at", ColumnKind.TIMESTAMP),
        _column("system_available_at", ColumnKind.TIMESTAMP),
        _column("source", ColumnKind.STRING),
        _column("data_version", ColumnKind.STRING),
    ),
    primary_key=("data_version", "universe_id", "listing_id", "effective_from"),
    checks=(_universe_membership_checks,),
)

SCHEMAS: Mapping[str, TableSchema] = MappingProxyType(
    {
        schema.name: schema
        for schema in (
            INSTRUMENTS_SCHEMA,
            TRADING_CALENDAR_SCHEMA,
            BARS_DAILY_SCHEMA,
            DAILY_STATUS_SCHEMA,
            ADJUSTMENT_FACTORS_SCHEMA,
            UNIVERSES_SCHEMA,
            UNIVERSE_MEMBERSHIPS_SCHEMA,
        )
    }
)


def get_schema(table_name: str) -> TableSchema:
    """Return a normalized-table schema or fail explicitly for an unknown table."""

    try:
        return SCHEMAS[table_name]
    except KeyError as exc:
        raise KeyError(f"Unknown normalized table: {table_name}") from exc
