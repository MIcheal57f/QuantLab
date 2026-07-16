from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.data.csv_adapter import ContractCsvAdapter
from ashare_quant.data.errors import DataValidationError
from ashare_quant.data.evidence import (
    EvidenceAttemptStatus,
    JsonlEvidenceRecorder,
)
from ashare_quant.data.manifest import read_manifest
from ashare_quant.data.publisher import (
    FrameBatchPublicationRequest,
    FrameBatchPublisher,
    FrameDatasetInput,
)
from ashare_quant.data.schema import get_schema

FIXTURE_DIR = Path(__file__).parents[2] / "fixtures" / "data" / "contract_csv_v1"
VERSION = "v20240103-frame"
SOURCE = "fixture_contract_csv"
CREATED_AT = datetime(2024, 1, 3, 8, tzinfo=UTC)
REQUEST_HASH = "a" * 64


def frames() -> dict[str, pd.DataFrame]:
    adapter = ContractCsvAdapter()
    result = {
        table_name: adapter.read(
            table_name=table_name,
            source=FIXTURE_DIR / f"{table_name}.csv",
        )
        for table_name in ("instruments", "trading_calendar", "bars_daily", "daily_status")
    }
    for frame in result.values():
        frame.loc[:, "data_version"] = VERSION
    result["adjustment_factors"] = pd.DataFrame(
        [
            {
                "listing_id": "SSE:600000:19991110",
                "effective_date": date(1999, 11, 10),
                "adj_factor": 1.0,
                "market_available_at": datetime(1999, 11, 10, 8, tzinfo=UTC),
                "system_available_at": CREATED_AT,
                "source": SOURCE,
                "data_version": VERSION,
            },
            {
                "listing_id": "SZSE:000001:19910403",
                "effective_date": date(1991, 4, 3),
                "adj_factor": 1.0,
                "market_available_at": datetime(1991, 4, 3, 8, tzinfo=UTC),
                "system_available_at": CREATED_AT,
                "source": SOURCE,
                "data_version": VERSION,
            },
        ],
        columns=get_schema("adjustment_factors").column_names,
    )
    return result


def evidence_file(data_root: Path):
    recorder = JsonlEvidenceRecorder(
        data_root=data_root,
        source=SOURCE,
        run_id="frame-publish-test",
        attempt=1,
        started_at=CREATED_AT,
    )
    return recorder.finalize(
        status=EvidenceAttemptStatus.SUCCEEDED,
        finished_at=CREATED_AT,
    ).manifest_file


def request(data_root: Path, *, selected: tuple[str, ...] | None = None):
    source_frames = frames()
    names = selected or tuple(source_frames)
    return FrameBatchPublicationRequest(
        datasets=tuple(FrameDatasetInput(name, source_frames[name]) for name in names),
        data_version=VERSION,
        source=SOURCE,
        source_request_hash=REQUEST_HASH,
        source_evidence_manifest=evidence_file(data_root),
        code_commit="c" * 40,
        created_at=CREATED_AT,
    )


def test_five_frames_publish_with_raw_evidence_in_one_manifest(tmp_path: Path) -> None:
    data_root = tmp_path / "data"

    result = FrameBatchPublisher(data_root=data_root).publish(request(data_root))

    manifest = read_manifest(result.manifest_path)
    assert manifest.manifest_schema_version == "2"
    assert manifest.row_counts == {
        "adjustment_factors": 2,
        "bars_daily": 4,
        "daily_status": 4,
        "instruments": 2,
        "trading_calendar": 6,
    }
    assert manifest.source_evidence_manifest is not None
    assert (data_root / manifest.source_evidence_manifest.relative_path).is_file()
    assert len(result.parquet_files) == 5
    assert all(path.is_file() for path in result.parquet_files)
    assert not (data_root / "publication_journals" / f"{VERSION}.json").exists()


def test_source_evidence_tampering_blocks_publication(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    publication_request = request(data_root)
    evidence_path = data_root / publication_request.source_evidence_manifest.relative_path
    evidence_path.write_text("tampered\n", encoding="utf-8")

    with pytest.raises(ValueError, match="changed after acquisition"):
        FrameBatchPublisher(data_root=data_root).publish(publication_request)

    assert not (data_root / "manifests" / f"{VERSION}.json").exists()


def test_exact_five_table_set_is_required(tmp_path: Path) -> None:
    data_root = tmp_path / "data"

    with pytest.raises(DataValidationError, match="INVALID_PUBLISHED_TABLE_SET"):
        FrameBatchPublisher(data_root=data_root).publish(
            request(
                data_root,
                selected=("instruments", "trading_calendar", "bars_daily", "daily_status"),
            )
        )


def test_owned_partial_move_is_removed_and_republished_on_retry(tmp_path: Path) -> None:
    class FailAfterFirstMove(FrameBatchPublisher):
        moved = 0

        def _after_dataset_moved(self, table_name: str) -> None:
            del table_name
            self.moved += 1
            if self.moved == 1:
                raise RuntimeError("simulated process interruption")

    data_root = tmp_path / "data"
    publication_request = request(data_root)
    with pytest.raises(RuntimeError, match="simulated process interruption"):
        FailAfterFirstMove(data_root=data_root).publish(publication_request)

    journal = data_root / "publication_journals" / f"{VERSION}.json"
    assert journal.is_file()
    assert any(
        (data_root / "normalized" / name / f"version={VERSION}").exists() for name in frames()
    )

    result = FrameBatchPublisher(data_root=data_root).publish(publication_request)

    assert result.manifest_path.is_file()
    assert not journal.exists()
    assert len(result.parquet_files) == 5


def test_unowned_existing_destination_is_never_deleted(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    destination = data_root / "normalized" / "bars_daily" / f"version={VERSION}"
    destination.mkdir(parents=True)
    marker = destination / "user-file.txt"
    marker.write_text("keep", encoding="utf-8")

    with pytest.raises(FileExistsError, match="Unowned"):
        FrameBatchPublisher(data_root=data_root).publish(request(data_root))

    assert marker.read_text(encoding="utf-8") == "keep"


def test_published_version_remains_create_only(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    publication_request = request(data_root)
    publisher = FrameBatchPublisher(data_root=data_root)
    publisher.publish(publication_request)

    with pytest.raises(FileExistsError, match="already exists"):
        publisher.publish(publication_request)
