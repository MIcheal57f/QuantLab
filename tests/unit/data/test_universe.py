from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest

from ashare_quant.data.errors import DataValidationError
from ashare_quant.data.schema import get_schema
from ashare_quant.data.universe import (
    UniverseBatchValidator,
    UniverseQueryError,
    UniverseRepository,
)

VERSION = "v202401-universe"
SOURCE = "fixture"
AVAILABLE_AT = datetime(2024, 1, 1, tzinfo=UTC)


def universe_tables() -> dict[str, pd.DataFrame]:
    instruments = pd.DataFrame(
        [
            _instrument("SSE:600000:19991110", "600000.SH", date(1999, 11, 10)),
            _instrument("SZSE:000001:19910403", "000001.SZ", date(1991, 4, 3)),
            _instrument("SSE:600001:20000101", "600001.SH", date(2000, 1, 1)),
        ],
        columns=get_schema("instruments").column_names,
    )
    universes = pd.DataFrame(
        [
            {
                "universe_id": "TEST2",
                "name": "Test Two",
                "universe_type": "INDEX_CONSTITUENTS",
                "benchmark_symbol": "000300.SH",
                "expected_member_count": 2,
                "coverage_start": date(2024, 1, 1),
                "coverage_end": date(2024, 1, 31),
                "source": SOURCE,
                "source_identifier": "fixture_members",
                "market_available_at": AVAILABLE_AT,
                "system_available_at": AVAILABLE_AT,
                "data_version": VERSION,
            }
        ],
        columns=get_schema("universes").column_names,
    )
    memberships = pd.DataFrame(
        [
            _membership("SSE:600000:19991110", date(2024, 1, 1), date(2024, 1, 31)),
            _membership("SZSE:000001:19910403", date(2024, 1, 1), date(2024, 1, 15)),
            _membership("SSE:600001:20000101", date(2024, 1, 16), date(2024, 1, 31)),
        ],
        columns=get_schema("universe_memberships").column_names,
    )
    return {
        "instruments": instruments,
        "universes": universes,
        "universe_memberships": memberships,
    }


def _instrument(listing_id: str, symbol: str, list_date: date) -> dict[str, object]:
    ticker, suffix = symbol.split(".")
    return {
        "listing_id": listing_id,
        "symbol": symbol,
        "ticker": ticker,
        "exchange": "SSE" if suffix == "SH" else "SZSE",
        "asset_type": "COMMON_STOCK",
        "name": symbol,
        "list_date": list_date,
        "delist_date": None,
        "board": None,
        "lot_size": 100,
        "price_tick": "0.01",
        "currency": "CNY",
        "source": SOURCE,
        "source_symbol": ("sh." if suffix == "SH" else "sz.") + ticker,
        "market_available_at": AVAILABLE_AT,
        "system_available_at": AVAILABLE_AT,
        "data_version": VERSION,
    }


def _membership(
    listing_id: str,
    effective_from: date,
    effective_to: date,
) -> dict[str, object]:
    return {
        "universe_id": "TEST2",
        "listing_id": listing_id,
        "effective_from": effective_from,
        "effective_to": effective_to,
        "market_available_at": datetime.combine(
            effective_from,
            datetime.min.time(),
            tzinfo=UTC,
        ),
        "system_available_at": datetime(2024, 2, 1, tzinfo=UTC),
        "source": SOURCE,
        "data_version": VERSION,
    }


def issue_codes(error: DataValidationError) -> set[str]:
    return {issue.code for issue in error.issues}


def test_valid_historical_universe_batch_passes() -> None:
    tables = universe_tables()

    result = UniverseBatchValidator().validate(tables)

    assert result is tables


def test_unknown_references_and_outside_ranges_are_blocked() -> None:
    tables = universe_tables()
    memberships = tables["universe_memberships"].copy()
    memberships.loc[0, "universe_id"] = "UNKNOWN"
    memberships.loc[1, "listing_id"] = "SSE:999999:20250101"
    memberships.loc[2, "effective_to"] = date(2024, 2, 1)
    tables["universe_memberships"] = memberships

    with pytest.raises(DataValidationError) as captured:
        UniverseBatchValidator().validate(tables)

    assert {
        "UNKNOWN_UNIVERSE_ID",
        "UNKNOWN_UNIVERSE_LISTING",
        "MEMBERSHIP_OUTSIDE_UNIVERSE_COVERAGE",
    }.issubset(issue_codes(captured.value))


def test_membership_cannot_precede_listing_or_overlap() -> None:
    tables = universe_tables()
    instruments = tables["instruments"].copy()
    instruments.loc[instruments["symbol"] == "600000.SH", "list_date"] = date(2024, 1, 10)
    memberships = tables["universe_memberships"].copy()
    overlap = memberships.iloc[[0]].copy()
    overlap.loc[:, "effective_from"] = date(2024, 1, 20)
    memberships = pd.concat([memberships, overlap], ignore_index=True)
    tables["instruments"] = instruments
    tables["universe_memberships"] = memberships

    with pytest.raises(DataValidationError) as captured:
        UniverseBatchValidator().validate(tables)

    assert {
        "MEMBERSHIP_OUTSIDE_LISTING_PERIOD",
        "OVERLAPPING_MEMBERSHIP_INTERVAL",
    }.issubset(issue_codes(captured.value))


def test_missing_member_period_is_detected() -> None:
    tables = universe_tables()
    memberships = tables["universe_memberships"]
    tables["universe_memberships"] = memberships.loc[
        memberships["listing_id"] != "SSE:600000:19991110"
    ].reset_index(drop=True)

    with pytest.raises(DataValidationError) as captured:
        UniverseBatchValidator().validate(tables)

    assert "UNEXPECTED_UNIVERSE_MEMBER_COUNT" in issue_codes(captured.value)


def test_large_index_can_represent_one_percent_temporary_vacancy() -> None:
    symbols = tuple(f"{610000 + index:06d}.SH" for index in range(101))
    instruments = pd.DataFrame(
        [
            _instrument(
                f"SSE:{symbol[:6]}:20000101",
                symbol,
                date(2000, 1, 1),
            )
            for symbol in symbols
        ],
        columns=get_schema("instruments").column_names,
    )
    universes = universe_tables()["universes"].copy()
    universes.loc[:, "expected_member_count"] = 100
    memberships = pd.DataFrame(
        [
            *(
                _membership(
                    f"SSE:{symbol[:6]}:20000101",
                    date(2024, 1, 1),
                    date(2024, 1, 31),
                )
                for symbol in symbols[:99]
            ),
            _membership(
                f"SSE:{symbols[99][:6]}:20000101",
                date(2024, 1, 1),
                date(2024, 1, 15),
            ),
            _membership(
                f"SSE:{symbols[100][:6]}:20000101",
                date(2024, 1, 17),
                date(2024, 1, 31),
            ),
        ],
        columns=get_schema("universe_memberships").column_names,
    )
    tables = {
        "instruments": instruments,
        "universes": universes,
        "universe_memberships": memberships,
    }

    UniverseBatchValidator().validate(tables)
    members = UniverseRepository(
        instruments=instruments,
        universes=universes,
        memberships=memberships,
    ).members(
        universe_id="TEST2",
        on_date=date(2024, 1, 16),
        data_version=VERSION,
        as_of=datetime(2024, 1, 16, 8, tzinfo=UTC),
    )

    assert len(members) == 99


def test_repository_returns_members_that_were_active_on_each_date() -> None:
    tables = universe_tables()
    repository = UniverseRepository(
        instruments=tables["instruments"],
        universes=tables["universes"],
        memberships=tables["universe_memberships"],
    )

    early = repository.members(
        universe_id="TEST2",
        on_date=date(2024, 1, 10),
        data_version=VERSION,
        as_of=datetime(2024, 1, 10, 8, tzinfo=UTC),
    )
    late = repository.members(
        universe_id="TEST2",
        on_date=date(2024, 1, 20),
        data_version=VERSION,
        as_of=datetime(2024, 1, 20, 8, tzinfo=UTC),
    )

    assert set(early["symbol"]) == {"600000.SH", "000001.SZ"}
    assert set(late["symbol"]) == {"600000.SH", "600001.SH"}


def test_repository_rejects_out_of_coverage_or_too_early_as_of() -> None:
    tables = universe_tables()
    repository = UniverseRepository(
        instruments=tables["instruments"],
        universes=tables["universes"],
        memberships=tables["universe_memberships"],
    )

    with pytest.raises(UniverseQueryError) as outside:
        repository.members(
            universe_id="TEST2",
            on_date=date(2024, 2, 1),
            data_version=VERSION,
            as_of=datetime(2024, 2, 1, tzinfo=UTC),
        )
    assert outside.value.code == "DATE_OUTSIDE_UNIVERSE_COVERAGE"

    with pytest.raises(UniverseQueryError) as unavailable:
        repository.members(
            universe_id="TEST2",
            on_date=date(2024, 1, 20),
            data_version=VERSION,
            as_of=datetime(2024, 1, 16, tzinfo=UTC) - timedelta(seconds=1),
        )
    assert unavailable.value.code == "UNIVERSE_NOT_AVAILABLE_AS_OF"
