"""Strict contract-CSV parsing before normalized-table validation."""

from __future__ import annotations

import csv
import math
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import pandas as pd
from pandas.errors import EmptyDataError, ParserError

from ashare_quant.data.errors import DataValidationError, ValidationIssue
from ashare_quant.data.schema import ColumnKind, ColumnSpec, get_schema


class ContractCsvAdapter:
    """Convert the versioned contract CSV format into validated normalized data."""

    format_version = "contract_csv_v1"

    def read(self, *, table_name: str, source: Path) -> pd.DataFrame:
        """Read, parse, and validate one UTF-8 CSV file without guessing types."""

        schema = get_schema(table_name)
        self._validate_header(source=source, table_name=table_name)
        try:
            frame = pd.read_csv(
                source,
                dtype=str,
                encoding="utf-8-sig",
                keep_default_na=False,
                na_filter=False,
            )
        except EmptyDataError as exc:
            raise DataValidationError(
                table_name,
                [ValidationIssue(code="EMPTY_CSV", message="CSV file has no header or rows.")],
            ) from exc
        except (ParserError, UnicodeDecodeError) as exc:
            raise DataValidationError(
                table_name,
                [
                    ValidationIssue(
                        code="MALFORMED_CSV",
                        message="CSV rows do not match the declared UTF-8 header structure.",
                    )
                ],
            ) from exc

        parsed = frame.copy()
        issues: list[ValidationIssue] = []
        specs = {column.name: column for column in schema.columns}
        for column_name in parsed.columns:
            spec = specs.get(column_name)
            if spec is None:
                continue
            values: list[Any] = []
            for row_index, raw_value in parsed[column_name].items():
                try:
                    values.append(self._parse_value(raw_value, spec))
                except (TypeError, ValueError, OverflowError) as exc:
                    values.append(None)
                    issues.append(
                        ValidationIssue(
                            code="CSV_VALUE_PARSE_ERROR",
                            message=f"Cannot parse {raw_value!r} as {spec.kind.value}: {exc}",
                            column=column_name,
                            row_labels=(f"csv_line={row_index + 2}",),
                        )
                    )
            parsed[column_name] = values

        if issues:
            raise DataValidationError(table_name, issues)
        return schema.validate(parsed)

    @staticmethod
    def _validate_header(*, source: Path, table_name: str) -> None:
        try:
            with source.open("r", encoding="utf-8-sig", newline="") as file_handle:
                header = next(csv.reader(file_handle), None)
        except UnicodeDecodeError as exc:
            raise DataValidationError(
                table_name,
                [ValidationIssue(code="CSV_NOT_UTF8", message="CSV must be UTF-8 encoded.")],
            ) from exc

        if not header:
            raise DataValidationError(
                table_name,
                [ValidationIssue(code="EMPTY_CSV", message="CSV file has no header.")],
            )
        if any(not name.strip() for name in header):
            raise DataValidationError(
                table_name,
                [ValidationIssue(code="BLANK_CSV_HEADER", message="CSV headers cannot be blank.")],
            )
        duplicates = sorted({name for name in header if header.count(name) > 1})
        if duplicates:
            raise DataValidationError(
                table_name,
                [
                    ValidationIssue(
                        code="DUPLICATE_CSV_HEADER",
                        message=f"Duplicate CSV headers: {', '.join(duplicates)}",
                    )
                ],
            )

    @staticmethod
    def _parse_value(raw_value: str, spec: ColumnSpec) -> object:
        value = raw_value.strip()
        if not value:
            return None
        if spec.kind is ColumnKind.STRING:
            return value
        if spec.kind is ColumnKind.DATE:
            return date.fromisoformat(value)
        if spec.kind is ColumnKind.TIMESTAMP:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("timestamp requires an explicit UTC offset")
            return parsed.astimezone(UTC)
        if spec.kind is ColumnKind.TIME:
            parsed_time = time.fromisoformat(value)
            if parsed_time.tzinfo is not None:
                raise ValueError("session time must not contain a timezone")
            return parsed_time
        if spec.kind is ColumnKind.INTEGER:
            return int(value)
        if spec.kind is ColumnKind.NUMBER:
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("number must be finite")
            return number
        if spec.kind is ColumnKind.BOOLEAN:
            normalized = value.lower()
            if normalized == "true":
                return True
            if normalized == "false":
                return False
            raise ValueError("boolean must be true or false")
        raise AssertionError(f"Unhandled column kind: {spec.kind}")
