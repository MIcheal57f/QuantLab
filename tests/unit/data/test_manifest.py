import hashlib
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from ashare_quant.data.manifest import (
    DatasetManifest,
    DataVersionManifest,
    FileManifest,
    ValidationStatus,
    build_file_manifest,
    read_manifest,
    write_manifest,
)


def file_manifest(**overrides: object) -> FileManifest:
    values: dict[str, object] = {
        "relative_path": "normalized/bars_daily/version=v1/year=2024/part-0.parquet",
        "size_bytes": 128,
        "sha256": "a" * 64,
        "row_count": 2,
        "min_date": date(2024, 1, 2),
        "max_date": date(2024, 1, 3),
        "schema_version": "1",
    }
    values.update(overrides)
    return FileManifest.model_validate(values)


def version_manifest(**overrides: object) -> DataVersionManifest:
    values: dict[str, object] = {
        "data_version": "v20240103-test",
        "created_at": datetime(2024, 1, 3, 8, tzinfo=UTC),
        "source": "fixture",
        "source_request_hash": "b" * 64,
        "code_commit": "c" * 40,
        "validation_status": ValidationStatus.PASSED,
        "validation_report_path": "reports/v20240103-test.json",
        "datasets": (
            DatasetManifest(
                name="bars_daily",
                partition_columns=("year",),
                files=(file_manifest(),),
            ),
        ),
    }
    values.update(overrides)
    return DataVersionManifest.model_validate(values)


def test_canonical_manifest_hash_is_deterministic() -> None:
    first = version_manifest()
    second = DataVersionManifest.model_validate_json(first.model_dump_json())

    assert first.canonical_json() == second.canonical_json()
    assert first.content_hash() == second.content_hash()
    assert first.row_counts == {"bars_daily": 2}


def test_source_evidence_manifest_is_optional_and_hash_participates_in_identity() -> None:
    without_evidence = version_manifest()
    with_evidence = version_manifest(
        manifest_schema_version="2",
        source_evidence_manifest=file_manifest(
            relative_path="raw/baostock/run/attempt=0001/manifest.json",
            min_date=None,
            max_date=None,
        ),
    )

    assert without_evidence.source_evidence_manifest is None
    assert with_evidence.source_evidence_manifest is not None
    assert without_evidence.content_hash() != with_evidence.content_hash()


def test_manifest_models_are_frozen() -> None:
    manifest = version_manifest()

    with pytest.raises(ValidationError):
        manifest.source = "changed"


@pytest.mark.parametrize(
    "path",
    ["../escape.parquet", "/absolute.parquet", "C:/absolute.parquet", "a\\b.parquet"],
)
def test_manifest_rejects_unsafe_paths(path: str) -> None:
    with pytest.raises(ValidationError):
        file_manifest(relative_path=path)


def test_file_manifest_rejects_reversed_date_range() -> None:
    with pytest.raises(ValidationError, match="max_date cannot precede"):
        file_manifest(min_date=date(2024, 1, 3), max_date=date(2024, 1, 2))


def test_dataset_manifest_rejects_duplicate_files() -> None:
    entry = file_manifest()

    with pytest.raises(ValidationError, match="duplicate file paths"):
        DatasetManifest(name="bars_daily", files=(entry, entry))


def test_version_manifest_rejects_duplicate_dataset_names() -> None:
    dataset = DatasetManifest(name="bars_daily", files=(file_manifest(),))

    with pytest.raises(ValidationError, match="duplicate dataset names"):
        version_manifest(datasets=(dataset, dataset))


def test_created_at_must_be_timezone_aware_utc() -> None:
    with pytest.raises(ValidationError, match="timezone-aware UTC"):
        version_manifest(created_at=datetime(2024, 1, 3, 8))

    with pytest.raises(ValidationError, match="must use UTC"):
        version_manifest(created_at=datetime(2024, 1, 3, 16, tzinfo=timezone(timedelta(hours=8))))


def test_build_file_manifest_hashes_bytes_and_uses_relative_path(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    file_path = data_root / "normalized" / "bars.csv"
    file_path.parent.mkdir(parents=True)
    file_path.write_bytes(b"date,close\n2024-01-02,10.5\n")

    entry = build_file_manifest(
        root=data_root,
        file_path=file_path,
        row_count=1,
        schema_version="1",
        min_date=date(2024, 1, 2),
        max_date=date(2024, 1, 2),
    )

    assert entry.relative_path == "normalized/bars.csv"
    assert entry.sha256 == hashlib.sha256(file_path.read_bytes()).hexdigest()
    assert entry.size_bytes == file_path.stat().st_size


def test_build_file_manifest_rejects_files_outside_root(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    outside = tmp_path / "outside.csv"
    outside.write_text("outside", encoding="utf-8")

    with pytest.raises(ValueError, match="below root"):
        build_file_manifest(
            root=data_root,
            file_path=outside,
            row_count=1,
            schema_version="1",
        )


def test_manifest_write_is_create_only_and_round_trips(tmp_path: Path) -> None:
    manifest = version_manifest()
    destination = tmp_path / "manifests" / "v20240103-test.json"

    written_hash = write_manifest(destination, manifest)
    restored = read_manifest(destination)

    assert written_hash == manifest.content_hash()
    assert restored == manifest
    with pytest.raises(FileExistsError):
        write_manifest(destination, manifest)
