import csv
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.data.errors import DataValidationError
from ashare_quant.data.manifest import read_manifest
from ashare_quant.data.publisher import (
    CsvBatchPublicationRequest,
    CsvBatchPublisher,
    CsvDatasetInput,
)

FIXTURE_DIR = Path(__file__).parents[2] / "fixtures" / "data" / "contract_csv_v1"
TABLES = ("instruments", "trading_calendar", "bars_daily", "daily_status")
VERSION = "v20240103-fixture"
SOURCE = "fixture_contract_csv"


def request(
    *, overrides: dict[str, Path] | None = None, include_tables: tuple[str, ...] = TABLES
) -> CsvBatchPublicationRequest:
    paths = overrides or {}
    return CsvBatchPublicationRequest(
        datasets=tuple(
            CsvDatasetInput(
                table_name=table_name,
                csv_path=paths.get(table_name, FIXTURE_DIR / f"{table_name}.csv"),
            )
            for table_name in include_tables
        ),
        data_version=VERSION,
        source=SOURCE,
        code_commit="c" * 40,
        created_at=datetime(2024, 1, 3, 8, tzinfo=UTC),
    )


def test_four_tables_publish_under_one_manifest(tmp_path: Path) -> None:
    result = CsvBatchPublisher(data_root=tmp_path / "data").publish(request())

    manifest = read_manifest(result.manifest_path)
    assert manifest.row_counts == {
        "bars_daily": 4,
        "daily_status": 4,
        "instruments": 2,
        "trading_calendar": 6,
    }
    assert {dataset.name for dataset in manifest.datasets} == set(TABLES)
    assert len(result.parquet_files) == 4
    assert all(path.is_file() for path in result.parquet_files)
    assert all(len(pd.read_parquet(path, engine="pyarrow")) > 0 for path in result.parquet_files)


def test_batch_version_cannot_be_published_twice(tmp_path: Path) -> None:
    publisher = CsvBatchPublisher(data_root=tmp_path / "data")
    publisher.publish(request())

    with pytest.raises(FileExistsError, match="already exists"):
        publisher.publish(request())


def test_batch_requires_all_core_tables_before_creating_output(tmp_path: Path) -> None:
    data_root = tmp_path / "data"

    with pytest.raises(DataValidationError, match="MISSING_BATCH_TABLES"):
        CsvBatchPublisher(data_root=data_root).publish(
            request(include_tables=("instruments", "trading_calendar", "bars_daily"))
        )

    assert not data_root.exists()


def test_cross_table_failure_never_publishes_manifest(tmp_path: Path) -> None:
    invalid_status = tmp_path / "daily_status.csv"
    with (FIXTURE_DIR / "daily_status.csv").open(
        "r", encoding="utf-8", newline=""
    ) as source_handle:
        reader = csv.reader(source_handle)
        rows = list(reader)
    with invalid_status.open("w", encoding="utf-8", newline="") as target_handle:
        csv.writer(target_handle).writerows([rows[0], *rows[2:]])

    data_root = tmp_path / "data"
    with pytest.raises(DataValidationError, match="MISSING_DAILY_STATUS"):
        CsvBatchPublisher(data_root=data_root).publish(
            request(overrides={"daily_status": invalid_status})
        )

    assert not (data_root / "manifests" / f"{VERSION}.json").exists()


def test_duplicate_table_input_is_rejected(tmp_path: Path) -> None:
    duplicate = (
        *request().datasets,
        CsvDatasetInput(table_name="bars_daily", csv_path=FIXTURE_DIR / "bars_daily.csv"),
    )
    invalid = CsvBatchPublicationRequest(
        datasets=duplicate,
        data_version=VERSION,
        source=SOURCE,
        code_commit="c" * 40,
        created_at=datetime(2024, 1, 3, 8, tzinfo=UTC),
    )

    with pytest.raises(ValueError, match="duplicate table names"):
        CsvBatchPublisher(data_root=tmp_path / "data").publish(invalid)
