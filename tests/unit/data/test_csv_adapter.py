import csv
from datetime import UTC, date
from pathlib import Path

import pytest

from ashare_quant.data.csv_adapter import ContractCsvAdapter
from ashare_quant.data.errors import DataValidationError

FIXTURE = Path(__file__).parents[2] / "fixtures" / "data" / "contract_csv_v1" / "bars_daily.csv"


def issue_codes(error: DataValidationError) -> set[str]:
    return {issue.code for issue in error.issues}


def test_contract_csv_is_parsed_without_type_guessing() -> None:
    frame = ContractCsvAdapter().read(table_name="bars_daily", source=FIXTURE)

    assert len(frame) == 4
    assert isinstance(frame.loc[0, "trading_date"], date)
    assert frame.loc[0, "market_available_at"].tzinfo is UTC
    assert frame.loc[0, "market_available_at"].hour == 7
    assert frame.loc[0, "volume"] == 1_000_000.0


def test_csv_timestamp_requires_an_explicit_offset(tmp_path: Path) -> None:
    source = tmp_path / "naive-time.csv"
    content = FIXTURE.read_text(encoding="utf-8").replace(
        "2024-01-02T07:06:00Z", "2024-01-02T07:06:00", 1
    )
    source.write_text(content, encoding="utf-8")

    with pytest.raises(DataValidationError) as captured:
        ContractCsvAdapter().read(table_name="bars_daily", source=source)

    assert issue_codes(captured.value) == {"CSV_VALUE_PARSE_ERROR"}
    assert captured.value.issues[0].row_labels == ("csv_line=2",)


def test_duplicate_csv_headers_are_rejected_before_pandas_changes_them(tmp_path: Path) -> None:
    source = tmp_path / "duplicate-header.csv"
    content = FIXTURE.read_text(encoding="utf-8").replace(
        "listing_id,trading_date", "listing_id,listing_id", 1
    )
    source.write_text(content, encoding="utf-8")

    with pytest.raises(DataValidationError) as captured:
        ContractCsvAdapter().read(table_name="bars_daily", source=source)

    assert issue_codes(captured.value) == {"DUPLICATE_CSV_HEADER"}


def test_missing_contract_column_is_reported_by_table_schema(tmp_path: Path) -> None:
    source = tmp_path / "missing-column.csv"
    with FIXTURE.open("r", encoding="utf-8", newline="") as file_handle:
        reader = csv.DictReader(file_handle)
        rows = list(reader)
        fieldnames = [name for name in reader.fieldnames or [] if name != "source_row_id"]
    with source.open("w", encoding="utf-8", newline="") as file_handle:
        writer = csv.DictWriter(file_handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    with pytest.raises(DataValidationError) as captured:
        ContractCsvAdapter().read(table_name="bars_daily", source=source)

    assert "MISSING_COLUMNS" in issue_codes(captured.value)


def test_non_finite_number_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "infinite.csv"
    content = FIXTURE.read_text(encoding="utf-8").replace(",1000000,", ",inf,", 1)
    source.write_text(content, encoding="utf-8")

    with pytest.raises(DataValidationError) as captured:
        ContractCsvAdapter().read(table_name="bars_daily", source=source)

    assert issue_codes(captured.value) == {"CSV_VALUE_PARSE_ERROR"}


def test_malformed_csv_is_reported_as_structured_data_error(tmp_path: Path) -> None:
    source = tmp_path / "malformed.csv"
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    source.write_text("\n".join([lines[0], lines[1], '"unclosed']) + "\n", encoding="utf-8")

    with pytest.raises(DataValidationError) as captured:
        ContractCsvAdapter().read(table_name="bars_daily", source=source)

    assert issue_codes(captured.value) == {"MALFORMED_CSV"}
