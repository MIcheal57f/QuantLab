from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

from ashare_quant.data.evidence import EvidenceAttemptStatus, JsonlEvidenceRecorder
from ashare_quant.data.publisher import (
    PUBLISHED_MARKET_TABLES,
    PUBLISHED_UNIVERSE_TABLES,
    FrameBatchPublicationRequest,
    FrameBatchPublisher,
    FrameDatasetInput,
)
from ashare_quant.data.research_sample import (
    ResearchSampleBuilder,
    ResearchSampleError,
    ResearchSampleRequest,
    read_research_sample_manifest,
)
from ashare_quant.data.schema import get_schema
from ashare_quant.data.universe import UniverseBatchValidator

CREATED_AT = datetime(2024, 2, 1, tzinfo=UTC)
COMMIT = "c" * 40
UNIVERSE_VERSION = "v202401-universe-sample"
MARKET_VERSION = "v202401-market-sample"
OPEN_DATES = tuple(date(2024, 1, day) for day in (2, 3, 4, 5, 8, 9, 10, 11, 12))


def request(**overrides: object) -> ResearchSampleRequest:
    values: dict[str, object] = {
        "sample_id": "m1j-fixture-sample",
        "universe_id": "TEST3",
        "universe_data_version": UNIVERSE_VERSION,
        "market_data_version": MARKET_VERSION,
        "selection_date": date(2024, 1, 8),
        "warmup_start": date(2024, 1, 2),
        "analysis_end": date(2024, 1, 12),
        "sample_size": 2,
        "selection_seed": "fixture-seed",
        "minimum_open_days": 9,
        "minimum_history_bars": 5,
        "minimum_future_bars": 4,
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return ResearchSampleRequest.model_validate(values)


def test_request_rejects_invalid_time_ranges() -> None:
    with pytest.raises(ValidationError, match="selection_date cannot precede"):
        request(warmup_start=date(2024, 1, 9))

    with pytest.raises(ValidationError, match="analysis_end must follow"):
        request(analysis_end=date(2024, 1, 8))


def test_selection_is_deterministic_and_seeded(tmp_path: Path) -> None:
    universe_root = tmp_path / "universe"
    publish_universe(universe_root)
    builder = ResearchSampleBuilder(
        universe_data_root=universe_root,
        market_data_root=tmp_path / "market",
        output_root=tmp_path / "output",
    )

    first = builder.select(request())
    second = builder.select(request())
    changed_seed = builder.select(request(selection_seed="another-seed"))

    assert first.to_dict("records") == second.to_dict("records")
    assert list(first["selection_hash"]) != list(changed_seed["selection_hash"])
    assert list(first["selection_rank"]) == [1, 2]


def test_sample_binds_parent_versions_and_reuses_identical_result(tmp_path: Path) -> None:
    universe_root = tmp_path / "universe"
    market_root = tmp_path / "market"
    publish_universe(universe_root)
    builder = ResearchSampleBuilder(
        universe_data_root=universe_root,
        market_data_root=market_root,
        output_root=market_root,
        clock=lambda: CREATED_AT,
    )
    selected = builder.select(request())
    publish_market(market_root, selected)

    first = builder.build(request())
    second = builder.build(request())
    restored = read_research_sample_manifest(first.manifest_path)

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert restored.content_hash() == first.manifest.content_hash()
    assert restored.metrics.selected_instruments == 2
    assert restored.metrics.open_trading_days == 9
    assert restored.metrics.minimum_observed_history_bars == 5
    assert restored.metrics.minimum_observed_future_bars == 4
    assert first.selected_instruments_path.is_file()
    assert first.validation_report_path.is_file()


def test_changed_parent_file_is_blocked_before_use(tmp_path: Path) -> None:
    universe_root = tmp_path / "universe"
    market_root = tmp_path / "market"
    publish_universe(universe_root)
    builder = ResearchSampleBuilder(
        universe_data_root=universe_root,
        market_data_root=market_root,
        output_root=market_root,
    )
    selected = builder.select(request())
    market_manifest = publish_market(market_root, selected)
    bars_entry = next(
        dataset.files[0] for dataset in market_manifest.datasets if dataset.name == "bars_daily"
    )
    with (market_root / bars_entry.relative_path).open("ab") as handle:
        handle.write(b"tampered")

    with pytest.raises(ResearchSampleError) as captured:
        builder.build(request())

    assert captured.value.code == "PARENT_FILE_CHANGED"


def test_market_version_must_contain_exact_selected_sample(tmp_path: Path) -> None:
    universe_root = tmp_path / "universe"
    market_root = tmp_path / "market"
    publish_universe(universe_root)
    builder = ResearchSampleBuilder(
        universe_data_root=universe_root,
        market_data_root=market_root,
        output_root=market_root,
    )
    selected = builder.select(request())
    extra = (
        universe_frames()["instruments"]
        .loc[lambda frame: ~frame["listing_id"].isin(selected["listing_id"])]
        .iloc[[0]]
    )
    publish_market(market_root, pd.concat([selected, extra], ignore_index=True))

    with pytest.raises(ResearchSampleError) as captured:
        builder.build(request())

    assert captured.value.code == "MARKET_SAMPLE_MISMATCH"


def test_minimum_open_day_gate_is_enforced(tmp_path: Path) -> None:
    universe_root = tmp_path / "universe"
    market_root = tmp_path / "market"
    publish_universe(universe_root)
    builder = ResearchSampleBuilder(
        universe_data_root=universe_root,
        market_data_root=market_root,
        output_root=market_root,
    )
    selected = builder.select(request())
    publish_market(market_root, selected)

    with pytest.raises(ResearchSampleError) as captured:
        builder.build(request(minimum_open_days=10))

    assert captured.value.code == "INSUFFICIENT_OPEN_DAYS"


def publish_universe(data_root: Path):
    frames = universe_frames()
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
                data_version=UNIVERSE_VERSION,
                source="fixture",
                source_request_hash="a" * 64,
                source_evidence_manifest=evidence_file(data_root, "universe-evidence"),
                code_commit=COMMIT,
                created_at=CREATED_AT,
            )
        )
        .manifest
    )


def publish_market(data_root: Path, selected: pd.DataFrame):
    frames = market_frames(selected)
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
                data_version=MARKET_VERSION,
                source="fixture",
                source_request_hash="b" * 64,
                source_evidence_manifest=evidence_file(data_root, "market-evidence"),
                code_commit=COMMIT,
                created_at=CREATED_AT,
            )
        )
        .manifest
    )


def evidence_file(data_root: Path, run_id: str):
    return (
        JsonlEvidenceRecorder(
            data_root=data_root,
            source="fixture",
            run_id=run_id,
            attempt=1,
            started_at=CREATED_AT,
        )
        .finalize(
            status=EvidenceAttemptStatus.SUCCEEDED,
            finished_at=CREATED_AT,
        )
        .manifest_file
    )


def universe_frames() -> dict[str, pd.DataFrame]:
    instruments = pd.DataFrame(
        [
            instrument("SSE:600000:19991110", "600000.SH", date(1999, 11, 10)),
            instrument("SZSE:000001:19910403", "000001.SZ", date(1991, 4, 3)),
            instrument("SSE:600001:20000101", "600001.SH", date(2000, 1, 1)),
        ],
        columns=get_schema("instruments").column_names,
    )
    universes = pd.DataFrame(
        [
            {
                "universe_id": "TEST3",
                "name": "Fixture Three",
                "universe_type": "INDEX_CONSTITUENTS",
                "benchmark_symbol": "000300.SH",
                "expected_member_count": 3,
                "coverage_start": date(2024, 1, 1),
                "coverage_end": date(2024, 1, 31),
                "source": "fixture",
                "source_identifier": "fixture_members",
                "market_available_at": datetime(2024, 1, 1, tzinfo=UTC),
                "system_available_at": CREATED_AT,
                "data_version": UNIVERSE_VERSION,
            }
        ],
        columns=get_schema("universes").column_names,
    )
    memberships = pd.DataFrame(
        [
            {
                "universe_id": "TEST3",
                "listing_id": row["listing_id"],
                "effective_from": date(2024, 1, 1),
                "effective_to": date(2024, 1, 31),
                "market_available_at": datetime(2024, 1, 1, tzinfo=UTC),
                "system_available_at": CREATED_AT,
                "source": "fixture",
                "data_version": UNIVERSE_VERSION,
            }
            for row in instruments.to_dict("records")
        ],
        columns=get_schema("universe_memberships").column_names,
    )
    return {
        "instruments": instruments,
        "universes": universes,
        "universe_memberships": memberships,
    }


def market_frames(selected: pd.DataFrame) -> dict[str, pd.DataFrame]:
    source_instruments = universe_frames()["instruments"]
    selected_ids = set(selected["listing_id"])
    instruments = source_instruments.loc[source_instruments["listing_id"].isin(selected_ids)].copy()
    instruments.loc[:, "data_version"] = MARKET_VERSION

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
                    tzinfo=UTC,
                ),
                "system_available_at": CREATED_AT,
                "data_version": MARKET_VERSION,
            }
            for exchange in exchanges
            for trading_date in OPEN_DATES
        ],
        columns=get_schema("trading_calendar").column_names,
    )
    bars = pd.DataFrame(
        [
            bar(row["listing_id"], trading_date, offset)
            for row in instruments.to_dict("records")
            for offset, trading_date in enumerate(OPEN_DATES)
        ],
        columns=get_schema("bars_daily").column_names,
    )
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
                    tzinfo=UTC,
                ),
                "system_available_at": CREATED_AT,
                "source": "fixture",
                "data_version": MARKET_VERSION,
            }
            for row in instruments.to_dict("records")
            for trading_date in OPEN_DATES
        ],
        columns=get_schema("daily_status").column_names,
    )
    factors = pd.DataFrame(
        [
            {
                "listing_id": row["listing_id"],
                "effective_date": row["list_date"],
                "adj_factor": 1.0,
                "market_available_at": datetime.combine(
                    row["list_date"],
                    time(7),
                    tzinfo=UTC,
                ),
                "system_available_at": CREATED_AT,
                "source": "fixture",
                "data_version": MARKET_VERSION,
            }
            for row in instruments.to_dict("records")
        ],
        columns=get_schema("adjustment_factors").column_names,
    )
    return {
        "adjustment_factors": factors,
        "bars_daily": bars,
        "daily_status": status,
        "instruments": instruments,
        "trading_calendar": calendar,
    }


def instrument(listing_id: str, symbol: str, list_date: date) -> dict[str, object]:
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
        "source": "fixture",
        "source_symbol": ("sh." if suffix == "SH" else "sz.") + ticker,
        "market_available_at": datetime(2024, 1, 1, tzinfo=UTC),
        "system_available_at": CREATED_AT,
        "data_version": UNIVERSE_VERSION,
    }


def bar(listing_id: str, trading_date: date, offset: int) -> dict[str, object]:
    close = 10.0 + offset
    return {
        "listing_id": listing_id,
        "trading_date": trading_date,
        "open": close - 0.2,
        "high": close + 0.3,
        "low": close - 0.4,
        "close": close,
        "prev_close": close - 1 if offset else close - 0.5,
        "volume": 1000.0 + offset,
        "amount": 10000.0 + offset,
        "limit_up": None,
        "limit_down": None,
        "market_available_at": datetime.combine(trading_date, time(7), tzinfo=UTC),
        "system_available_at": CREATED_AT + timedelta(seconds=offset),
        "source": "fixture",
        "source_row_id": f"{listing_id}:{trading_date}",
        "data_version": MARKET_VERSION,
    }
