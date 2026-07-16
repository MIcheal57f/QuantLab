from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.data.errors import DataValidationError
from ashare_quant.data.evidence import EvidenceAttemptStatus, JsonlEvidenceRecorder
from ashare_quant.data.manifest import read_manifest
from ashare_quant.data.publisher import (
    PUBLISHED_UNIVERSE_TABLES,
    FrameBatchPublicationRequest,
    FrameBatchPublisher,
    FrameDatasetInput,
)
from ashare_quant.data.schema import get_schema
from ashare_quant.data.universe import UniverseBatchValidator

VERSION = "v202401-universe-publish"
SOURCE = "fixture"
CREATED_AT = datetime(2024, 2, 1, tzinfo=UTC)


def frames() -> dict[str, pd.DataFrame]:
    instruments = pd.DataFrame(
        [
            _instrument("SSE:600000:19991110", "600000.SH", "sh.600000"),
            _instrument("SZSE:000001:19910403", "000001.SZ", "sz.000001"),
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
                "market_available_at": datetime(2024, 1, 1, tzinfo=UTC),
                "system_available_at": CREATED_AT,
                "data_version": VERSION,
            }
        ],
        columns=get_schema("universes").column_names,
    )
    memberships = pd.DataFrame(
        [
            _membership("SSE:600000:19991110"),
            _membership("SZSE:000001:19910403"),
        ],
        columns=get_schema("universe_memberships").column_names,
    )
    return {
        "instruments": instruments,
        "universes": universes,
        "universe_memberships": memberships,
    }


def _instrument(listing_id: str, symbol: str, source_symbol: str) -> dict[str, object]:
    ticker, suffix = symbol.split(".")
    return {
        "listing_id": listing_id,
        "symbol": symbol,
        "ticker": ticker,
        "exchange": "SSE" if suffix == "SH" else "SZSE",
        "asset_type": "COMMON_STOCK",
        "name": symbol,
        "list_date": date(1990, 1, 1),
        "delist_date": None,
        "board": None,
        "lot_size": 100,
        "price_tick": "0.01",
        "currency": "CNY",
        "source": SOURCE,
        "source_symbol": source_symbol,
        "market_available_at": CREATED_AT,
        "system_available_at": CREATED_AT,
        "data_version": VERSION,
    }


def _membership(listing_id: str) -> dict[str, object]:
    return {
        "universe_id": "TEST2",
        "listing_id": listing_id,
        "effective_from": date(2024, 1, 1),
        "effective_to": date(2024, 1, 31),
        "market_available_at": datetime(2024, 1, 1, tzinfo=UTC),
        "system_available_at": CREATED_AT,
        "source": SOURCE,
        "data_version": VERSION,
    }


def evidence_file(data_root: Path):
    recorder = JsonlEvidenceRecorder(
        data_root=data_root,
        source=SOURCE,
        run_id="universe-publish-test",
        attempt=1,
        started_at=CREATED_AT,
    )
    return recorder.finalize(
        status=EvidenceAttemptStatus.SUCCEEDED,
        finished_at=CREATED_AT,
    ).manifest_file


def request(
    data_root: Path,
    *,
    selected: tuple[str, ...] | None = None,
) -> FrameBatchPublicationRequest:
    source_frames = frames()
    names = selected or tuple(source_frames)
    return FrameBatchPublicationRequest(
        datasets=tuple(FrameDatasetInput(name, source_frames[name]) for name in names),
        data_version=VERSION,
        source=SOURCE,
        source_request_hash="d" * 64,
        source_evidence_manifest=evidence_file(data_root),
        code_commit="c" * 40,
        created_at=CREATED_AT,
    )


def publisher(data_root: Path) -> FrameBatchPublisher:
    return FrameBatchPublisher(
        data_root=data_root,
        required_tables=PUBLISHED_UNIVERSE_TABLES,
        batch_validator=UniverseBatchValidator(),
    )


def test_three_universe_frames_publish_under_one_manifest(tmp_path: Path) -> None:
    data_root = tmp_path / "data"

    result = publisher(data_root).publish(request(data_root))

    manifest = read_manifest(result.manifest_path)
    assert manifest.row_counts == {
        "instruments": 2,
        "universe_memberships": 2,
        "universes": 1,
    }
    assert len(result.parquet_files) == 3
    assert all(path.is_file() for path in result.parquet_files)
    report = result.validation_report_path.read_text(encoding="utf-8")
    assert '"name": "universe_batch"' in report


def test_universe_publisher_requires_the_exact_three_table_set(tmp_path: Path) -> None:
    data_root = tmp_path / "data"

    with pytest.raises(DataValidationError, match="INVALID_PUBLISHED_TABLE_SET"):
        publisher(data_root).publish(
            request(
                data_root,
                selected=("instruments", "universes"),
            )
        )
