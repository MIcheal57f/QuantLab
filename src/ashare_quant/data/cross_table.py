"""Cross-table consistency rules for one core A-share market-data version."""

from __future__ import annotations

from collections.abc import Mapping

import pandas as pd

from ashare_quant.data.errors import DataValidationError, ValidationIssue
from ashare_quant.data.schema import get_schema

CORE_MARKET_TABLES = frozenset({"instruments", "trading_calendar", "bars_daily", "daily_status"})


class MarketDataBatchValidator:
    """Validate relationships that cannot be proven inside a single table."""

    name = "core_market_data_batch"

    def validate(self, tables: Mapping[str, pd.DataFrame]) -> Mapping[str, pd.DataFrame]:
        missing = sorted(CORE_MARKET_TABLES - tables.keys())
        if missing:
            raise DataValidationError(
                self.name,
                [
                    ValidationIssue(
                        code="MISSING_BATCH_TABLES",
                        message=f"Required batch tables are missing: {', '.join(missing)}",
                    )
                ],
            )

        for table_name, frame in tables.items():
            get_schema(table_name).validate(frame)

        instruments = tables["instruments"]
        calendar = tables["trading_calendar"]
        bars = tables["bars_daily"]
        status = tables["daily_status"]
        issues: list[ValidationIssue] = []

        instrument_ids = frozenset(instruments["listing_id"])
        issues.extend(
            self._unknown_listing_issues(
                frame=bars,
                table_name="bars_daily",
                instrument_ids=instrument_ids,
            )
        )
        issues.extend(
            self._unknown_listing_issues(
                frame=status,
                table_name="daily_status",
                instrument_ids=instrument_ids,
            )
        )

        instrument_index = instruments.set_index("listing_id", drop=False)
        open_sessions = frozenset(
            zip(
                calendar.loc[calendar["is_open"], "exchange"],
                calendar.loc[calendar["is_open"], "calendar_date"],
                strict=True,
            )
        )
        issues.extend(
            self._listing_period_and_calendar_issues(
                frame=bars,
                table_name="bars_daily",
                date_column="trading_date",
                instrument_index=instrument_index,
                open_sessions=open_sessions,
            )
        )
        issues.extend(
            self._listing_period_and_calendar_issues(
                frame=status,
                table_name="daily_status",
                date_column="trading_date",
                instrument_index=instrument_index,
                open_sessions=open_sessions,
            )
        )

        bar_keys = set(zip(bars["listing_id"], bars["trading_date"], strict=True))
        status_keys = set(zip(status["listing_id"], status["trading_date"], strict=True))
        missing_status = sorted(bar_keys - status_keys, key=lambda item: (item[1], item[0]))
        if missing_status:
            issues.append(
                ValidationIssue(
                    code="MISSING_DAILY_STATUS",
                    message="Every daily bar requires a matching daily_status row.",
                    row_labels=tuple(
                        f"{listing_id}@{trading_date}"
                        for listing_id, trading_date in missing_status[:20]
                    ),
                )
            )

        if issues:
            raise DataValidationError(self.name, issues)
        return tables

    @staticmethod
    def _unknown_listing_issues(
        *, frame: pd.DataFrame, table_name: str, instrument_ids: frozenset[str]
    ) -> list[ValidationIssue]:
        unknown = ~frame["listing_id"].isin(instrument_ids)
        if not unknown.any():
            return []
        return [
            ValidationIssue(
                code="UNKNOWN_LISTING_ID",
                message=f"{table_name} references listing_id values absent from instruments.",
                column="listing_id",
                row_labels=_labels(table_name, frame, unknown),
            )
        ]

    @staticmethod
    def _listing_period_and_calendar_issues(
        *,
        frame: pd.DataFrame,
        table_name: str,
        date_column: str,
        instrument_index: pd.DataFrame,
        open_sessions: frozenset[tuple[object, object]],
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        known = frame["listing_id"].isin(instrument_index.index)
        exchanges = frame["listing_id"].map(instrument_index["exchange"])
        list_dates = frame["listing_id"].map(instrument_index["list_date"])
        delist_dates = frame["listing_id"].map(instrument_index["delist_date"])
        dates = frame[date_column]

        outside_period = pd.Series(False, index=frame.index)
        outside_period.loc[known] = (dates.loc[known] < list_dates.loc[known]) | (
            delist_dates.loc[known].notna() & (dates.loc[known] > delist_dates.loc[known])
        )
        if outside_period.any():
            issues.append(
                ValidationIssue(
                    code="OUTSIDE_LISTING_PERIOD",
                    message=f"{table_name} date falls outside the listing period.",
                    column=date_column,
                    row_labels=_labels(table_name, frame, outside_period),
                )
            )

        is_open = pd.Series(
            [
                (exchange, trading_date) in open_sessions
                for exchange, trading_date in zip(exchanges, dates, strict=True)
            ],
            index=frame.index,
        )
        non_trading_date = known & ~is_open
        if non_trading_date.any():
            issues.append(
                ValidationIssue(
                    code="NON_TRADING_DATE",
                    message=f"{table_name} date is not open in the listing exchange calendar.",
                    column=date_column,
                    row_labels=_labels(table_name, frame, non_trading_date),
                )
            )
        return issues


def _labels(
    table_name: str, frame: pd.DataFrame, mask: pd.Series, limit: int = 20
) -> tuple[str, ...]:
    return tuple(f"{table_name}:{label}" for label in frame.index[mask][:limit])
