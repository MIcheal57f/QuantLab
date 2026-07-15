import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.data.errors import DataValidationError
from ashare_quant.data.manifest import read_manifest
from ashare_quant.data.publisher import (
    CsvDatasetPublisher,
    CsvPublicationRequest,
)

FIXTURE = Path(__file__).parents[2] / "fixtures" / "data" / "contract_csv_v1" / "bars_daily.csv"
VERSION = "v20240103-fixture"
SOURCE = "fixture_contract_csv"
COMMIT = "c" * 40


def request(
    csv_path: Path = FIXTURE,
    data_version: str = VERSION,
    source: str = SOURCE,
) -> CsvPublicationRequest:
    return CsvPublicationRequest(
        table_name="bars_daily",
        csv_path=csv_path,
        data_version=data_version,
        source=source,
        code_commit=COMMIT,
        created_at=datetime(2024, 1, 3, 8, tzinfo=UTC),
    )


def test_valid_csv_is_published_as_verified_parquet_and_manifest(tmp_path: Path) -> None:
    data_root = tmp_path / "data"

    result = CsvDatasetPublisher(data_root=data_root).publish(request())

    assert result.manifest_path.is_file()
    assert result.validation_report_path.is_file()
    assert len(result.parquet_files) == 1
    assert result.parquet_files[0].is_file()

    restored = pd.read_parquet(result.parquet_files[0], engine="pyarrow")
    assert len(restored) == 4
    assert restored["trading_date"].min().isoformat() == "2024-01-02"

    manifest = read_manifest(result.manifest_path)
    file_entry = manifest.datasets[0].files[0]
    observed_hash = hashlib.sha256(result.parquet_files[0].read_bytes()).hexdigest()
    assert manifest.row_counts == {"bars_daily": 4}
    assert file_entry.relative_path.endswith("year=2024/part-00000.parquet")
    assert file_entry.sha256 == observed_hash
    assert result.manifest_hash == manifest.content_hash()


def test_same_data_version_cannot_be_published_twice(tmp_path: Path) -> None:
    publisher = CsvDatasetPublisher(data_root=tmp_path / "data")
    publisher.publish(request())

    with pytest.raises(FileExistsError, match="already exists"):
        publisher.publish(request())


def test_request_version_must_match_rows_and_produces_no_output(tmp_path: Path) -> None:
    data_root = tmp_path / "data"

    with pytest.raises(DataValidationError, match="DATA_VERSION_MISMATCH"):
        CsvDatasetPublisher(data_root=data_root).publish(request(data_version="v20240103-other"))

    assert not data_root.exists()


def test_invalid_market_data_never_gets_a_manifest(tmp_path: Path) -> None:
    invalid_csv = tmp_path / "invalid-bars.csv"
    content = FIXTURE.read_text(encoding="utf-8").replace(",10.50,9.80,", ",9.00,9.80,", 1)
    invalid_csv.write_text(content, encoding="utf-8")
    data_root = tmp_path / "data"

    with pytest.raises(DataValidationError, match="INVALID_HIGH"):
        CsvDatasetPublisher(data_root=data_root).publish(request(csv_path=invalid_csv))

    assert not (data_root / "manifests" / f"{VERSION}.json").exists()


def test_manifest_source_cannot_disagree_with_rows(tmp_path: Path) -> None:
    data_root = tmp_path / "data"

    with pytest.raises(DataValidationError, match="SOURCE_MISMATCH"):
        CsvDatasetPublisher(data_root=data_root).publish(request(source="another_source"))

    assert not data_root.exists()


def test_unsafe_version_is_rejected_before_output_paths_are_created(tmp_path: Path) -> None:
    data_root = tmp_path / "data"

    with pytest.raises(ValueError, match="unsafe"):
        CsvDatasetPublisher(data_root=data_root).publish(request(data_version="../escape"))

    assert not data_root.exists()
