from __future__ import annotations

from datetime import date, datetime, time
from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.data.publisher import (
    PUBLISHED_MARKET_TABLES,
    PUBLISHED_UNIVERSE_TABLES,
    FrameBatchPublicationRequest,
    FrameBatchPublisher,
    FrameDatasetInput,
)
from ashare_quant.data.research_sample import (
    HistoricalResearchSampleBuilder,
    HistoricalResearchSampleManifest,
    HistoricalResearchSampleRequest,
    ResearchSampleError,
    load_bound_research_sample,
)
from ashare_quant.data.schema import get_schema
from ashare_quant.data.universe import UniverseBatchValidator
from ashare_quant.research.factor_dataset import (
    FactorDatasetBuilder,
    FactorDatasetRequest,
)
from ashare_quant.research.factor_definitions import FactorKind
from tests.integration.data.test_research_sample import (
    COMMIT,
    CREATED_AT,
    bar,
    evidence_file,
    instrument,
)

HISTORICAL_UNIVERSE_VERSION = "v202401-historical-universe"
HISTORICAL_MARKET_VERSION = "v202401-historical-market"
HISTORICAL_OPEN_DATES = tuple(date(2024, 1, day) for day in (2, 3, 4, 5, 8, 9, 10, 11, 12))


def historical_request(**overrides: object) -> HistoricalResearchSampleRequest:
    values: dict[str, object] = {
        "sample_id": "historical-fixture-sample",
        "universe_id": "TEST2",
        "universe_data_version": HISTORICAL_UNIVERSE_VERSION,
        "market_data_version": HISTORICAL_MARKET_VERSION,
        "membership_start": date(2024, 1, 5),
        "warmup_start": date(2024, 1, 2),
        "analysis_end": date(2024, 1, 12),
        "minimum_open_days": 9,
        "minimum_warmup_open_days": 3,
        "minimum_member_count": 2,
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return HistoricalResearchSampleRequest.model_validate(values)


def factor_request(**overrides: object) -> FactorDatasetRequest:
    values: dict[str, object] = {
        "dataset_id": "historical-momentum-fixture",
        "sample_id": "historical-fixture-sample",
        "analysis_start": date(2024, 1, 5),
        "analysis_end": date(2024, 1, 10),
        "factor": {"kind": FactorKind.MOMENTUM, "lookback_sessions": 2},
        "label_start_offset_sessions": 1,
        "label_end_offset_sessions": 2,
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return FactorDatasetRequest.model_validate(values)


def test_historical_sample_and_sparse_factor_panel_follow_listing_lifetimes(
    tmp_path: Path,
) -> None:
    sample_builder, selected = prepared_historical_sample(tmp_path)

    first = sample_builder.build(historical_request())
    second = sample_builder.build(historical_request())
    bound = load_bound_research_sample(
        sample_root=sample_builder.output_root,
        sample_id=historical_request().sample_id,
        universe_data_root=sample_builder.universe_data_root,
        market_data_root=sample_builder.market_data_root,
    )
    membership_starts = selected.set_index("symbol")["membership_start"].to_dict()

    assert isinstance(bound.manifest, HistoricalResearchSampleManifest)
    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert len(selected) == 3
    assert membership_starts["000002.SZ"] == date(2024, 1, 8)
    assert bound.manifest.metrics.expected_members_per_date == 2
    assert bound.manifest.metrics.minimum_members_per_date == 2
    assert bound.manifest.metrics.maximum_members_per_date == 2
    assert bound.manifest.metrics.underfilled_open_days == 0
    assert bound.manifest.metrics.selected_instruments == 3

    factor_builder = FactorDatasetBuilder(
        sample_root=sample_builder.output_root,
        universe_data_root=sample_builder.universe_data_root,
        market_data_root=sample_builder.market_data_root,
        output_root=tmp_path / "research",
        clock=lambda: CREATED_AT,
    )
    result = factor_builder.build(factor_request())
    factors = pd.read_parquet(result.factor_values_path)
    entering = factors.loc[factors["symbol"] == "000002.SZ"]
    exiting = factors.loc[factors["symbol"] == "600001.SH"]

    assert result.manifest.metrics.selected_instruments == 3
    assert result.manifest.metrics.factor_rows == 8
    assert min(entering["factor_date"]) == date(2024, 1, 8)
    assert max(exiting["factor_date"]) == date(2024, 1, 5)
    assert pd.isna(entering.iloc[0]["factor_value"])
    assert factors["universe_member"].all()


def test_historical_sample_blocks_changed_parent_file(tmp_path: Path) -> None:
    universe_root = tmp_path / "universe"
    market_root = tmp_path / "market"
    sample_root = tmp_path / "samples"
    publish_historical_universe(universe_root)
    builder = HistoricalResearchSampleBuilder(
        universe_data_root=universe_root,
        market_data_root=market_root,
        output_root=sample_root,
        clock=lambda: CREATED_AT,
    )
    selected = builder.select(historical_request())
    manifest = publish_historical_market(market_root, selected)
    bars_entry = next(
        dataset.files[0] for dataset in manifest.datasets if dataset.name == "bars_daily"
    )
    with (market_root / bars_entry.relative_path).open("ab") as handle:
        handle.write(b"tampered")

    with pytest.raises(ResearchSampleError) as captured:
        builder.build(historical_request())

    assert captured.value.code == "PARENT_FILE_CHANGED"


def prepared_historical_sample(
    tmp_path: Path,
) -> tuple[HistoricalResearchSampleBuilder, pd.DataFrame]:
    universe_root = tmp_path / "universe"
    market_root = tmp_path / "market"
    sample_root = tmp_path / "samples"
    publish_historical_universe(universe_root)
    builder = HistoricalResearchSampleBuilder(
        universe_data_root=universe_root,
        market_data_root=market_root,
        output_root=sample_root,
        clock=lambda: CREATED_AT,
    )
    selected = builder.select(historical_request())
    publish_historical_market(market_root, selected)
    return builder, selected


def publish_historical_universe(data_root: Path):
    frames = historical_universe_frames()
    return (
        FrameBatchPublisher(
            data_root=data_root,
            required_tables=PUBLISHED_UNIVERSE_TABLES,
            batch_validator=UniverseBatchValidator(),
        )
        .publish(
            FrameBatchPublicationRequest(
                datasets=tuple(
                    FrameDatasetInput(table_name=name, frame=frame)
                    for name, frame in sorted(frames.items())
                ),
                data_version=HISTORICAL_UNIVERSE_VERSION,
                source="fixture",
                source_request_hash="d" * 64,
                source_evidence_manifest=evidence_file(
                    data_root,
                    "historical-universe-evidence",
                ),
                code_commit=COMMIT,
                created_at=CREATED_AT,
            )
        )
        .manifest
    )


def publish_historical_market(data_root: Path, selected: pd.DataFrame):
    frames = historical_market_frames(selected)
    return (
        FrameBatchPublisher(
            data_root=data_root,
            required_tables=PUBLISHED_MARKET_TABLES,
        )
        .publish(
            FrameBatchPublicationRequest(
                datasets=tuple(
                    FrameDatasetInput(table_name=name, frame=frame)
                    for name, frame in sorted(frames.items())
                ),
                data_version=HISTORICAL_MARKET_VERSION,
                source="fixture",
                source_request_hash="e" * 64,
                source_evidence_manifest=evidence_file(
                    data_root,
                    "historical-market-evidence",
                ),
                code_commit=COMMIT,
                created_at=CREATED_AT,
            )
        )
        .manifest
    )


def historical_universe_frames() -> dict[str, pd.DataFrame]:
    instruments = pd.DataFrame(
        [
            instrument("SSE:600000:19991110", "600000.SH", date(1999, 11, 10)),
            instrument("SSE:600001:20000101", "600001.SH", date(2000, 1, 1)),
            instrument("SZSE:000002:20240108", "000002.SZ", date(2024, 1, 8)),
        ],
        columns=get_schema("instruments").column_names,
    )
    instruments.loc[instruments["symbol"] == "600001.SH", "delist_date"] = date(
        2024,
        1,
        7,
    )
    instruments.loc[:, "data_version"] = HISTORICAL_UNIVERSE_VERSION
    universes = pd.DataFrame(
        [
            {
                "universe_id": "TEST2",
                "name": "Historical Fixture Two",
                "universe_type": "INDEX_CONSTITUENTS",
                "benchmark_symbol": "000906.SH",
                "expected_member_count": 2,
                "coverage_start": date(2024, 1, 5),
                "coverage_end": date(2024, 1, 12),
                "source": "fixture",
                "source_identifier": "historical_fixture_members",
                "market_available_at": datetime(2024, 1, 5, tzinfo=CREATED_AT.tzinfo),
                "system_available_at": CREATED_AT,
                "data_version": HISTORICAL_UNIVERSE_VERSION,
            }
        ],
        columns=get_schema("universes").column_names,
    )
    listing_ids = instruments.set_index("symbol")["listing_id"].to_dict()
    memberships = pd.DataFrame(
        [
            membership(listing_ids["600000.SH"], date(2024, 1, 5), date(2024, 1, 12)),
            membership(listing_ids["600001.SH"], date(2024, 1, 5), date(2024, 1, 7)),
            membership(listing_ids["000002.SZ"], date(2024, 1, 8), date(2024, 1, 12)),
        ],
        columns=get_schema("universe_memberships").column_names,
    )
    return {
        "instruments": instruments,
        "universes": universes,
        "universe_memberships": memberships,
    }


def historical_market_frames(selected: pd.DataFrame) -> dict[str, pd.DataFrame]:
    instruments = (
        historical_universe_frames()["instruments"]
        .loc[lambda frame: frame["listing_id"].isin(selected["listing_id"])]
        .copy()
    )
    instruments.loc[:, "data_version"] = HISTORICAL_MARKET_VERSION
    exchanges = sorted(set(instruments["exchange"]))
    calendar = pd.DataFrame(
        [
            {
                "exchange": exchange,
                "calendar_date": trading_date,
                "is_open": True,
                "session_open": time(1, 30),
                "session_close": time(7),
                "market_available_at": datetime.combine(
                    trading_date,
                    time(7),
                    tzinfo=CREATED_AT.tzinfo,
                ),
                "system_available_at": CREATED_AT,
                "data_version": HISTORICAL_MARKET_VERSION,
            }
            for exchange in exchanges
            for trading_date in HISTORICAL_OPEN_DATES
        ],
        columns=get_schema("trading_calendar").column_names,
    )
    live_sessions = [
        (row, trading_date, offset)
        for row in instruments.to_dict("records")
        for offset, trading_date in enumerate(HISTORICAL_OPEN_DATES)
        if row["list_date"] <= trading_date
        and (pd.isna(row["delist_date"]) or trading_date <= row["delist_date"])
    ]
    bars = pd.DataFrame(
        [
            bar(row["listing_id"], trading_date, offset)
            for row, trading_date, offset in live_sessions
        ],
        columns=get_schema("bars_daily").column_names,
    )
    bars.loc[:, "data_version"] = HISTORICAL_MARKET_VERSION
    status = pd.DataFrame(
        [
            {
                "listing_id": row["listing_id"],
                "trading_date": trading_date,
                "is_suspended": False,
                "is_st": False,
                "status_reason": None,
                "market_available_at": datetime.combine(
                    trading_date,
                    time(7),
                    tzinfo=CREATED_AT.tzinfo,
                ),
                "system_available_at": CREATED_AT,
                "source": "fixture",
                "data_version": HISTORICAL_MARKET_VERSION,
            }
            for row, trading_date, _ in live_sessions
        ],
        columns=get_schema("daily_status").column_names,
    )
    adjustments = pd.DataFrame(
        [
            {
                "listing_id": row["listing_id"],
                "effective_date": row["list_date"],
                "adj_factor": 1.0,
                "market_available_at": datetime.combine(
                    row["list_date"],
                    time(7),
                    tzinfo=CREATED_AT.tzinfo,
                ),
                "system_available_at": CREATED_AT,
                "source": "fixture",
                "data_version": HISTORICAL_MARKET_VERSION,
            }
            for row in instruments.to_dict("records")
        ],
        columns=get_schema("adjustment_factors").column_names,
    )
    return {
        "adjustment_factors": adjustments,
        "bars_daily": bars,
        "daily_status": status,
        "instruments": instruments,
        "trading_calendar": calendar,
    }


def membership(listing_id: str, start: date, end: date) -> dict[str, object]:
    return {
        "universe_id": "TEST2",
        "listing_id": listing_id,
        "effective_from": start,
        "effective_to": end,
        "market_available_at": datetime.combine(
            start,
            time.min,
            tzinfo=CREATED_AT.tzinfo,
        ),
        "system_available_at": CREATED_AT,
        "source": "fixture",
        "data_version": HISTORICAL_UNIVERSE_VERSION,
    }
