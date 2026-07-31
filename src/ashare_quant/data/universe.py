"""Historical stock-universe validation and point-in-time membership queries."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import date, datetime, timedelta

import pandas as pd

from ashare_quant.data.errors import DataValidationError, ValidationIssue
from ashare_quant.data.schema import get_schema

UNIVERSE_TABLES = frozenset({"instruments", "universes", "universe_memberships"})


def minimum_index_member_count(expected_member_count: int) -> int:
    """Allow at most a one-percent temporary vacancy in a named index."""

    if expected_member_count <= 0:
        raise ValueError("expected_member_count must be positive.")
    return expected_member_count - expected_member_count // 100


def _minimum_member_count(universe_type: str, expected_member_count: int) -> int:
    if universe_type == "INDEX_CONSTITUENTS":
        return minimum_index_member_count(expected_member_count)
    return expected_member_count


class UniverseBatchValidator:
    """Validate historical membership intervals against universe and listing identities."""

    name = "universe_batch"

    def validate(self, tables: Mapping[str, pd.DataFrame]) -> Mapping[str, pd.DataFrame]:
        missing = sorted(UNIVERSE_TABLES - tables.keys())
        if missing:
            raise DataValidationError(
                self.name,
                [
                    ValidationIssue(
                        code="MISSING_UNIVERSE_TABLES",
                        message=f"Required universe tables are missing: {', '.join(missing)}",
                    )
                ],
            )

        for table_name in UNIVERSE_TABLES:
            get_schema(table_name).validate(tables[table_name])

        instruments = tables["instruments"]
        universes = tables["universes"]
        memberships = tables["universe_memberships"]
        issues: list[ValidationIssue] = []

        issues.extend(self._version_and_source_issues(instruments, universes, memberships))
        issues.extend(self._reference_issues(instruments, universes, memberships))
        issues.extend(self._interval_issues(instruments, universes, memberships))
        issues.extend(self._overlap_issues(memberships))
        issues.extend(self._member_count_issues(universes, memberships))

        if issues:
            raise DataValidationError(self.name, issues)
        return tables

    @staticmethod
    def _version_and_source_issues(
        instruments: pd.DataFrame,
        universes: pd.DataFrame,
        memberships: pd.DataFrame,
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        versions = {
            value
            for frame in (instruments, universes, memberships)
            for value in frame["data_version"].unique()
        }
        if len(versions) != 1:
            issues.append(
                ValidationIssue(
                    code="UNIVERSE_DATA_VERSION_MISMATCH",
                    message="Universe batch tables must use exactly one shared data_version.",
                )
            )

        sources = {
            value
            for frame in (instruments, universes, memberships)
            for value in frame["source"].unique()
        }
        if len(sources) != 1:
            issues.append(
                ValidationIssue(
                    code="UNIVERSE_SOURCE_MISMATCH",
                    message="Universe batch tables must use exactly one shared source.",
                )
            )
        return issues

    @staticmethod
    def _reference_issues(
        instruments: pd.DataFrame,
        universes: pd.DataFrame,
        memberships: pd.DataFrame,
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        unknown_universe = ~memberships["universe_id"].isin(universes["universe_id"])
        if unknown_universe.any():
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_UNIVERSE_ID",
                    message="Membership references a universe absent from universes.",
                    column="universe_id",
                    row_labels=_labels(memberships, unknown_universe),
                )
            )

        unknown_listing = ~memberships["listing_id"].isin(instruments["listing_id"])
        if unknown_listing.any():
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_UNIVERSE_LISTING",
                    message="Membership references a listing absent from instruments.",
                    column="listing_id",
                    row_labels=_labels(memberships, unknown_listing),
                )
            )
        return issues

    @staticmethod
    def _interval_issues(
        instruments: pd.DataFrame,
        universes: pd.DataFrame,
        memberships: pd.DataFrame,
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        universe_index = universes.set_index("universe_id")
        instrument_index = instruments.set_index("listing_id")
        known_universe = memberships["universe_id"].isin(universe_index.index)
        known_listing = memberships["listing_id"].isin(instrument_index.index)

        coverage_start = memberships["universe_id"].map(universe_index["coverage_start"])
        coverage_end = memberships["universe_id"].map(universe_index["coverage_end"])
        outside_coverage = known_universe & (
            (memberships["effective_from"] < coverage_start)
            | (memberships["effective_to"] > coverage_end)
        )
        if outside_coverage.any():
            issues.append(
                ValidationIssue(
                    code="MEMBERSHIP_OUTSIDE_UNIVERSE_COVERAGE",
                    message="Membership interval must stay inside universe coverage.",
                    row_labels=_labels(memberships, outside_coverage),
                )
            )

        list_date = memberships["listing_id"].map(instrument_index["list_date"])
        delist_date = memberships["listing_id"].map(instrument_index["delist_date"])
        outside_listing = known_listing & (
            (memberships["effective_from"] < list_date)
            | (delist_date.notna() & (memberships["effective_to"] > delist_date))
        )
        if outside_listing.any():
            issues.append(
                ValidationIssue(
                    code="MEMBERSHIP_OUTSIDE_LISTING_PERIOD",
                    message="Membership interval must stay inside the listing period.",
                    row_labels=_labels(memberships, outside_listing),
                )
            )
        return issues

    @staticmethod
    def _overlap_issues(memberships: pd.DataFrame) -> list[ValidationIssue]:
        overlaps: list[str] = []
        grouped = memberships.sort_values(
            ["universe_id", "listing_id", "effective_from", "effective_to"],
            kind="stable",
        ).groupby(["universe_id", "listing_id"], sort=False)
        for (universe_id, listing_id), group in grouped:
            previous_end: date | None = None
            for row in group.itertuples(index=False):
                if previous_end is not None and row.effective_from <= previous_end:
                    overlaps.append(f"{universe_id}:{listing_id}@{row.effective_from.isoformat()}")
                previous_end = (
                    row.effective_to
                    if previous_end is None
                    else max(previous_end, row.effective_to)
                )
        if not overlaps:
            return []
        return [
            ValidationIssue(
                code="OVERLAPPING_MEMBERSHIP_INTERVAL",
                message="One listing cannot have overlapping intervals in the same universe.",
                row_labels=tuple(overlaps[:20]),
            )
        ]

    @staticmethod
    def _member_count_issues(
        universes: pd.DataFrame,
        memberships: pd.DataFrame,
    ) -> list[ValidationIssue]:
        invalid_segments: list[str] = []
        for universe in universes.itertuples(index=False):
            selected = memberships.loc[memberships["universe_id"] == universe.universe_id]
            expected_count = int(universe.expected_member_count)
            minimum_count = _minimum_member_count(
                str(universe.universe_type),
                expected_count,
            )
            events: dict[date, int] = defaultdict(int)
            events[universe.coverage_start] += 0
            for membership in selected.itertuples(index=False):
                events[membership.effective_from] += 1
                if membership.effective_to < universe.coverage_end:
                    events[membership.effective_to + timedelta(days=1)] -= 1

            active_count = 0
            for boundary in sorted(events):
                active_count += events[boundary]
                if not minimum_count <= active_count <= expected_count:
                    invalid_segments.append(
                        f"{universe.universe_id}@{boundary.isoformat()}:"
                        f"{active_count} not in {minimum_count}..{expected_count}"
                    )
        if not invalid_segments:
            return []
        return [
            ValidationIssue(
                code="UNEXPECTED_UNIVERSE_MEMBER_COUNT",
                message=(
                    "Active membership count must equal the configured size for static "
                    "universes or remain within the one-percent vacancy bound for indexes."
                ),
                row_labels=tuple(invalid_segments[:20]),
            )
        ]


class UniverseQueryError(ValueError):
    """Stable point-in-time query failure for research and simulation callers."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class UniverseRepository:
    """Resolve the exact listings that belonged to a universe on one historical date."""

    def __init__(
        self,
        *,
        instruments: pd.DataFrame,
        universes: pd.DataFrame,
        memberships: pd.DataFrame,
    ) -> None:
        tables = {
            "instruments": instruments,
            "universes": universes,
            "universe_memberships": memberships,
        }
        UniverseBatchValidator().validate(tables)
        self._instruments = instruments.copy()
        self._universes = universes.copy()
        self._memberships = memberships.copy()

    def members(
        self,
        *,
        universe_id: str,
        on_date: date,
        data_version: str,
        as_of: datetime,
    ) -> pd.DataFrame:
        """Return instrument rows active in the universe and visible at as_of."""

        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise UniverseQueryError("NAIVE_AS_OF", "as_of must include a timezone.")

        definitions = self._universes.loc[
            (self._universes["universe_id"] == universe_id)
            & (self._universes["data_version"] == data_version)
        ]
        if definitions.empty:
            raise UniverseQueryError(
                "UNIVERSE_NOT_FOUND",
                f"{universe_id} is absent from data version {data_version}.",
            )
        definition = definitions.iloc[0]
        if not definition["coverage_start"] <= on_date <= definition["coverage_end"]:
            raise UniverseQueryError(
                "DATE_OUTSIDE_UNIVERSE_COVERAGE",
                f"{on_date} is outside {definition['coverage_start']}.."
                f"{definition['coverage_end']}.",
            )

        active = self._memberships.loc[
            (self._memberships["universe_id"] == universe_id)
            & (self._memberships["data_version"] == data_version)
            & (self._memberships["effective_from"] <= on_date)
            & (self._memberships["effective_to"] >= on_date)
        ]
        visible = active.loc[active["market_available_at"] <= as_of]
        expected_count = int(definition["expected_member_count"])
        minimum_count = _minimum_member_count(
            str(definition["universe_type"]),
            expected_count,
        )
        active_count = len(active)
        if not minimum_count <= active_count <= expected_count:
            raise UniverseQueryError(
                "UNIVERSE_MEMBER_COUNT_INVALID",
                f"Expected {minimum_count}..{expected_count} active members, "
                f"observed {active_count}.",
            )
        if len(visible) != active_count:
            raise UniverseQueryError(
                "UNIVERSE_NOT_AVAILABLE_AS_OF",
                f"Expected all {active_count} active members to be visible, "
                f"observed {len(visible)}.",
            )

        listing_ids = set(visible["listing_id"])
        result = self._instruments.loc[
            (self._instruments["data_version"] == data_version)
            & self._instruments["listing_id"].isin(listing_ids)
        ]
        if len(result) != active_count:
            raise UniverseQueryError(
                "UNIVERSE_INSTRUMENT_MISMATCH",
                f"Expected {active_count} instrument rows, observed {len(result)}.",
            )
        return result.sort_values("listing_id", kind="stable").reset_index(drop=True)


def _labels(frame: pd.DataFrame, mask: pd.Series, limit: int = 20) -> tuple[str, ...]:
    return tuple(str(label) for label in frame.index[mask][:limit])
