"""Immutable data-version manifests and deterministic file hashing."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, field_validator, model_validator


class ValidationStatus(StrEnum):
    """Publication gate recorded for a data version."""

    PENDING = "PENDING"
    PASSED = "PASSED"
    FAILED = "FAILED"


def _validate_relative_path(value: str) -> str:
    if not value:
        raise ValueError("Path cannot be empty.")
    if "\\" in value:
        raise ValueError("Manifest paths must use forward slashes.")
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise ValueError("Manifest paths must be relative.")
    if any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError("Manifest paths cannot contain empty, current, or parent segments.")
    return value


class FileManifest(BaseModel):
    """Content identity and table statistics for one published data file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relative_path: str
    size_bytes: NonNegativeInt
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    row_count: NonNegativeInt
    min_date: date | None = None
    max_date: date | None = None
    schema_version: str = Field(min_length=1, max_length=32)

    @field_validator("relative_path")
    @classmethod
    def validate_relative_path(cls, value: str) -> str:
        return _validate_relative_path(value)

    @model_validator(mode="after")
    def validate_date_range(self) -> Self:
        if (
            self.min_date is not None
            and self.max_date is not None
            and self.max_date < self.min_date
        ):
            raise ValueError("max_date cannot precede min_date.")
        return self


class DatasetManifest(BaseModel):
    """All immutable files that compose one normalized dataset."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    partition_columns: tuple[str, ...] = ()
    files: tuple[FileManifest, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_files(self) -> Self:
        paths = [file.relative_path for file in self.files]
        if len(paths) != len(set(paths)):
            raise ValueError("A dataset manifest cannot contain duplicate file paths.")
        return self

    @property
    def row_count(self) -> int:
        return sum(file.row_count for file in self.files)


class DataVersionManifest(BaseModel):
    """Frozen, reproducible description of one publishable data version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest_schema_version: str = "1"
    data_version: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$")
    created_at: datetime
    source: str = Field(min_length=1, max_length=128)
    source_request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_evidence_manifest: FileManifest | None = None
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")
    validation_status: ValidationStatus
    validation_report_path: str
    datasets: tuple[DatasetManifest, ...] = Field(min_length=1)

    @field_validator("validation_report_path")
    @classmethod
    def validate_report_path(cls, value: str) -> str:
        return _validate_relative_path(value)

    @field_validator("created_at")
    @classmethod
    def validate_utc_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware UTC.")
        if value.utcoffset() != timedelta(0):
            raise ValueError("created_at must use UTC.")
        return value

    @model_validator(mode="after")
    def validate_unique_datasets(self) -> Self:
        names = [dataset.name for dataset in self.datasets]
        if len(names) != len(set(names)):
            raise ValueError("A version manifest cannot contain duplicate dataset names.")
        return self

    @property
    def row_counts(self) -> dict[str, int]:
        return {dataset.name: dataset.row_count for dataset in self.datasets}

    def canonical_json(self) -> str:
        """Serialize deterministically so the same manifest has the same identity."""

        payload = self.model_dump(mode="json", exclude_none=True)
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def content_hash(self) -> str:
        """Return the SHA-256 identity used by the future data-version registry."""

        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_handle:
        while chunk := file_handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def build_file_manifest(
    *,
    root: Path,
    file_path: Path,
    row_count: int,
    schema_version: str,
    min_date: date | None = None,
    max_date: date | None = None,
) -> FileManifest:
    """Hash a file below root and create its immutable manifest entry."""

    resolved_root = root.resolve(strict=True)
    resolved_file = file_path.resolve(strict=True)
    if not resolved_file.is_file():
        raise ValueError(f"Manifest target is not a file: {resolved_file}")
    try:
        relative_path = resolved_file.relative_to(resolved_root).as_posix()
    except ValueError as exc:
        raise ValueError("Manifest file must be located below root.") from exc

    return FileManifest(
        relative_path=relative_path,
        size_bytes=resolved_file.stat().st_size,
        sha256=_sha256_file(resolved_file),
        row_count=row_count,
        min_date=min_date,
        max_date=max_date,
        schema_version=schema_version,
    )


def write_manifest(destination: Path, manifest: DataVersionManifest) -> str:
    """Create a manifest once; existing files are never overwritten."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8", newline="\n") as file_handle:
        file_handle.write(manifest.canonical_json())
        file_handle.write("\n")
    return manifest.content_hash()


def read_manifest(source: Path) -> DataVersionManifest:
    """Load and validate a manifest without relaxing unknown-field checks."""

    return DataVersionManifest.model_validate_json(source.read_text(encoding="utf-8"))
