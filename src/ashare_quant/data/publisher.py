"""Validated CSV-to-Parquet publication with Manifest as the commit marker."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

import pandas as pd

from ashare_quant.data.cross_table import CORE_MARKET_TABLES, MarketDataBatchValidator
from ashare_quant.data.csv_adapter import ContractCsvAdapter
from ashare_quant.data.errors import DataValidationError, ValidationIssue
from ashare_quant.data.manifest import (
    DatasetManifest,
    DataVersionManifest,
    FileManifest,
    ValidationStatus,
    build_file_manifest,
    write_manifest,
)
from ashare_quant.data.schema import get_schema
from ashare_quant.data.universe import UNIVERSE_TABLES

_DATA_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$")
_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{7,64}$")
_DATE_COLUMNS = {
    "instruments": "list_date",
    "trading_calendar": "calendar_date",
    "bars_daily": "trading_date",
    "daily_status": "trading_date",
    "adjustment_factors": "effective_date",
    "universes": "coverage_start",
    "universe_memberships": "effective_from",
}
PUBLISHED_MARKET_TABLES = CORE_MARKET_TABLES | {"adjustment_factors"}
PUBLISHED_UNIVERSE_TABLES = UNIVERSE_TABLES


class BatchFrameValidator(Protocol):
    """Cross-table validator selected for one explicit publication table set."""

    name: str

    def validate(self, tables: Mapping[str, pd.DataFrame]) -> Mapping[str, pd.DataFrame]: ...


@dataclass(frozen=True, slots=True)
class CsvPublicationRequest:
    """Explicit inputs required to publish one normalized CSV dataset."""

    table_name: str
    csv_path: Path
    data_version: str
    source: str
    code_commit: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CsvPublicationResult:
    """Paths and content identity returned only after Manifest publication."""

    manifest: DataVersionManifest
    manifest_hash: str
    manifest_path: Path
    validation_report_path: Path
    parquet_files: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class CsvDatasetInput:
    """One named contract CSV included in a batch publication."""

    table_name: str
    csv_path: Path


@dataclass(frozen=True, slots=True)
class CsvBatchPublicationRequest:
    """Four-table market-data batch published under one immutable version."""

    datasets: tuple[CsvDatasetInput, ...]
    data_version: str
    source: str
    code_commit: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CsvBatchPublicationResult:
    """One Manifest and all files committed by a successful batch."""

    manifest: DataVersionManifest
    manifest_hash: str
    manifest_path: Path
    validation_report_path: Path
    parquet_files: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class FrameDatasetInput:
    """One already-normalized DataFrame included in a trusted-source publication."""

    table_name: str
    frame: pd.DataFrame


@dataclass(frozen=True, slots=True)
class FrameBatchPublicationRequest:
    """One exact normalized table set plus its raw source evidence."""

    datasets: tuple[FrameDatasetInput, ...]
    data_version: str
    source: str
    source_request_hash: str
    source_evidence_manifest: FileManifest
    code_commit: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class FrameBatchPublicationResult:
    """Published identity returned only after the final Manifest is durable."""

    manifest: DataVersionManifest
    manifest_hash: str
    manifest_path: Path
    validation_report_path: Path
    parquet_files: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class _ParquetArtifact:
    staged_path: Path
    final_relative_path: Path
    row_count: int
    min_date: object
    max_date: object


class CsvDatasetPublisher:
    """Publish one validated contract CSV as an immutable Parquet data version."""

    def __init__(self, *, data_root: Path, adapter: ContractCsvAdapter | None = None) -> None:
        self.data_root = data_root
        self.adapter = adapter or ContractCsvAdapter()

    def publish(self, request: CsvPublicationRequest) -> CsvPublicationResult:
        """Validate, stage, round-trip check, and publish with Manifest written last."""

        self._validate_request(request)
        frame = self.adapter.read(table_name=request.table_name, source=request.csv_path)
        self._validate_publication_values(frame=frame, request=request)

        data_root = self.data_root.resolve()
        data_root.mkdir(parents=True, exist_ok=True)
        version_dir = (
            data_root / "normalized" / request.table_name / f"version={request.data_version}"
        )
        manifest_path = data_root / "manifests" / f"{request.data_version}.json"
        report_path = data_root / "reports" / f"{request.data_version}.json"
        for destination in (version_dir, manifest_path, report_path):
            if destination.exists():
                raise FileExistsError(f"Published destination already exists: {destination}")

        staging_parent = data_root / ".staging"
        staging_parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="publish-", dir=staging_parent) as temporary:
            temporary_root = Path(temporary)
            staged_version_dir = (
                temporary_root / request.table_name / f"version={request.data_version}"
            )
            artifacts = self._write_parquet(
                frame=frame,
                table_name=request.table_name,
                staged_version_dir=staged_version_dir,
            )
            self._validate_parquet_round_trip(
                artifacts=artifacts,
                table_name=request.table_name,
                expected_rows=len(frame),
            )

            file_manifests = tuple(
                self._build_final_file_manifest(
                    artifact=artifact,
                    temporary_root=temporary_root,
                )
                for artifact in artifacts
            )
            source_hash = _sha256_file(request.csv_path)
            source_request_hash = _source_request_hash(
                request=request,
                source_hash=source_hash,
                adapter_version=self.adapter.format_version,
            )
            manifest = DataVersionManifest(
                data_version=request.data_version,
                created_at=request.created_at,
                source=request.source,
                source_request_hash=source_request_hash,
                code_commit=request.code_commit,
                validation_status=ValidationStatus.PASSED,
                validation_report_path=report_path.relative_to(data_root).as_posix(),
                datasets=(
                    DatasetManifest(
                        name=request.table_name,
                        partition_columns=("year",) if request.table_name == "bars_daily" else (),
                        files=file_manifests,
                    ),
                ),
            )
            report = {
                "adapter_version": self.adapter.format_version,
                "column_count": len(frame.columns),
                "created_at": request.created_at.isoformat(),
                "data_version": request.data_version,
                "row_count": len(frame),
                "source": request.source,
                "source_csv_sha256": source_hash,
                "table_name": request.table_name,
                "validation_status": ValidationStatus.PASSED.value,
            }

            version_dir.parent.mkdir(parents=True, exist_ok=True)
            staged_version_dir.rename(version_dir)
            _write_json_create_only(report_path, report)
            manifest_hash = write_manifest(manifest_path, manifest)

        return CsvPublicationResult(
            manifest=manifest,
            manifest_hash=manifest_hash,
            manifest_path=manifest_path,
            validation_report_path=report_path,
            parquet_files=tuple(data_root / file.relative_path for file in file_manifests),
        )

    @staticmethod
    def _validate_request(request: CsvPublicationRequest) -> None:
        get_schema(request.table_name)
        if not request.csv_path.is_file():
            raise FileNotFoundError(f"CSV source does not exist: {request.csv_path}")
        if not _DATA_VERSION_PATTERN.fullmatch(request.data_version):
            raise ValueError("data_version contains unsafe or unsupported characters.")
        if not request.source.strip():
            raise ValueError("source cannot be blank.")
        if not _COMMIT_PATTERN.fullmatch(request.code_commit):
            raise ValueError("code_commit must be a hexadecimal Git commit.")
        if request.created_at.tzinfo is None or request.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware UTC.")
        if request.created_at.utcoffset() != timedelta(0):
            raise ValueError("created_at must use UTC.")

    @staticmethod
    def _validate_publication_values(
        *, frame: pd.DataFrame, request: CsvPublicationRequest
    ) -> None:
        issues: list[ValidationIssue] = []
        if frame.empty:
            issues.append(ValidationIssue(code="EMPTY_DATASET", message="Dataset has no rows."))
        if "data_version" in frame.columns:
            mismatched = frame["data_version"] != request.data_version
            if mismatched.any():
                issues.append(
                    ValidationIssue(
                        code="DATA_VERSION_MISMATCH",
                        message="CSV data_version must match the publication request.",
                        column="data_version",
                        row_labels=tuple(str(index) for index in frame.index[mismatched][:20]),
                    )
                )
        if "source" in frame.columns:
            mismatched = frame["source"] != request.source
            if mismatched.any():
                issues.append(
                    ValidationIssue(
                        code="SOURCE_MISMATCH",
                        message="CSV source must match the publication request.",
                        column="source",
                        row_labels=tuple(str(index) for index in frame.index[mismatched][:20]),
                    )
                )
        if issues:
            raise DataValidationError(request.table_name, issues)

    @staticmethod
    def _write_parquet(
        *, frame: pd.DataFrame, table_name: str, staged_version_dir: Path
    ) -> tuple[_ParquetArtifact, ...]:
        schema = get_schema(table_name)
        ordered = frame.sort_values(list(schema.primary_key), kind="stable").reset_index(drop=True)
        date_column = _DATE_COLUMNS[table_name]
        partitions: list[tuple[Path, pd.DataFrame]] = []
        if table_name == "bars_daily":
            years = ordered[date_column].map(lambda value: value.year)
            for year, partition in ordered.groupby(years, sort=True):
                partitions.append((Path(f"year={year}") / "part-00000.parquet", partition))
        else:
            partitions.append((Path("part-00000.parquet"), ordered))

        artifacts: list[_ParquetArtifact] = []
        for relative_path, partition in partitions:
            staged_path = staged_version_dir / relative_path
            staged_path.parent.mkdir(parents=True, exist_ok=True)
            partition.to_parquet(staged_path, engine="pyarrow", index=False)
            dates = partition[date_column]
            final_relative = (
                Path("normalized") / table_name / staged_version_dir.name / relative_path
            )
            artifacts.append(
                _ParquetArtifact(
                    staged_path=staged_path,
                    final_relative_path=final_relative,
                    row_count=len(partition),
                    min_date=dates.min(),
                    max_date=dates.max(),
                )
            )
        return tuple(artifacts)

    @staticmethod
    def _validate_parquet_round_trip(
        *, artifacts: tuple[_ParquetArtifact, ...], table_name: str, expected_rows: int
    ) -> pd.DataFrame:
        schema = get_schema(table_name)
        observed_rows = 0
        restored_parts: list[pd.DataFrame] = []
        for artifact in artifacts:
            restored = pd.read_parquet(artifact.staged_path, engine="pyarrow")
            schema.validate(restored)
            observed_rows += len(restored)
            restored_parts.append(restored)
        if observed_rows != expected_rows:
            raise RuntimeError(
                f"Parquet round-trip row count mismatch: expected={expected_rows}, "
                f"observed={observed_rows}"
            )
        return pd.concat(restored_parts, ignore_index=True)

    @staticmethod
    def _build_final_file_manifest(
        *, artifact: _ParquetArtifact, temporary_root: Path
    ) -> FileManifest:
        staged = build_file_manifest(
            root=temporary_root,
            file_path=artifact.staged_path,
            row_count=artifact.row_count,
            min_date=artifact.min_date,
            max_date=artifact.max_date,
            schema_version="1",
        )
        return FileManifest(
            relative_path=artifact.final_relative_path.as_posix(),
            size_bytes=staged.size_bytes,
            sha256=staged.sha256,
            row_count=staged.row_count,
            min_date=staged.min_date,
            max_date=staged.max_date,
            schema_version=staged.schema_version,
        )


class CsvBatchPublisher:
    """Publish the four related core market tables under one Manifest."""

    def __init__(self, *, data_root: Path, adapter: ContractCsvAdapter | None = None) -> None:
        self.data_root = data_root
        self.adapter = adapter or ContractCsvAdapter()
        self.cross_table_validator = MarketDataBatchValidator()

    def publish(self, request: CsvBatchPublicationRequest) -> CsvBatchPublicationResult:
        """Publish all core tables only when table and cross-table checks pass twice."""

        self._validate_batch_request(request)
        frames: dict[str, pd.DataFrame] = {}
        source_hashes: dict[str, str] = {}
        for dataset in request.datasets:
            single_request = _single_request(request=request, dataset=dataset)
            frame = self.adapter.read(table_name=dataset.table_name, source=dataset.csv_path)
            CsvDatasetPublisher._validate_publication_values(
                frame=frame,
                request=single_request,
            )
            frames[dataset.table_name] = frame
            source_hashes[dataset.table_name] = _sha256_file(dataset.csv_path)
        self.cross_table_validator.validate(frames)

        data_root = self.data_root.resolve()
        data_root.mkdir(parents=True, exist_ok=True)
        version_dirs = {
            table_name: data_root / "normalized" / table_name / f"version={request.data_version}"
            for table_name in frames
        }
        manifest_path = data_root / "manifests" / f"{request.data_version}.json"
        report_path = data_root / "reports" / f"{request.data_version}.json"
        for destination in (*version_dirs.values(), manifest_path, report_path):
            if destination.exists():
                raise FileExistsError(f"Published destination already exists: {destination}")

        staging_parent = data_root / ".staging"
        staging_parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="batch-publish-", dir=staging_parent) as temporary:
            temporary_root = Path(temporary)
            artifacts_by_table: dict[str, tuple[_ParquetArtifact, ...]] = {}
            restored_frames: dict[str, pd.DataFrame] = {}
            for table_name, frame in sorted(frames.items()):
                staged_version_dir = temporary_root / table_name / f"version={request.data_version}"
                artifacts = CsvDatasetPublisher._write_parquet(
                    frame=frame,
                    table_name=table_name,
                    staged_version_dir=staged_version_dir,
                )
                artifacts_by_table[table_name] = artifacts
                restored_frames[table_name] = CsvDatasetPublisher._validate_parquet_round_trip(
                    artifacts=artifacts,
                    table_name=table_name,
                    expected_rows=len(frame),
                )
            self.cross_table_validator.validate(restored_frames)

            dataset_manifests: list[DatasetManifest] = []
            for table_name, artifacts in sorted(artifacts_by_table.items()):
                files = tuple(
                    CsvDatasetPublisher._build_final_file_manifest(
                        artifact=artifact,
                        temporary_root=temporary_root,
                    )
                    for artifact in artifacts
                )
                dataset_manifests.append(
                    DatasetManifest(
                        name=table_name,
                        partition_columns=("year",) if table_name == "bars_daily" else (),
                        files=files,
                    )
                )

            manifest = DataVersionManifest(
                data_version=request.data_version,
                created_at=request.created_at,
                source=request.source,
                source_request_hash=_batch_source_request_hash(
                    request=request,
                    source_hashes=source_hashes,
                    adapter_version=self.adapter.format_version,
                ),
                code_commit=request.code_commit,
                validation_status=ValidationStatus.PASSED,
                validation_report_path=report_path.relative_to(data_root).as_posix(),
                datasets=tuple(dataset_manifests),
            )
            report = {
                "adapter_version": self.adapter.format_version,
                "cross_table_validation": "PASSED",
                "created_at": request.created_at.isoformat(),
                "data_version": request.data_version,
                "datasets": {
                    table_name: {
                        "row_count": len(frames[table_name]),
                        "source_csv_sha256": source_hashes[table_name],
                    }
                    for table_name in sorted(frames)
                },
                "source": request.source,
                "validation_status": ValidationStatus.PASSED.value,
            }

            for table_name, version_dir in sorted(version_dirs.items()):
                version_dir.parent.mkdir(parents=True, exist_ok=True)
                staged = temporary_root / table_name / f"version={request.data_version}"
                staged.rename(version_dir)
            _write_json_create_only(report_path, report)
            manifest_hash = write_manifest(manifest_path, manifest)

        all_files = tuple(
            data_root / file.relative_path
            for dataset in manifest.datasets
            for file in dataset.files
        )
        return CsvBatchPublicationResult(
            manifest=manifest,
            manifest_hash=manifest_hash,
            manifest_path=manifest_path,
            validation_report_path=report_path,
            parquet_files=all_files,
        )

    @staticmethod
    def _validate_batch_request(request: CsvBatchPublicationRequest) -> None:
        table_names = [dataset.table_name for dataset in request.datasets]
        if len(table_names) != len(set(table_names)):
            raise ValueError("Batch publication cannot contain duplicate table names.")
        missing = sorted(CORE_MARKET_TABLES - set(table_names))
        if missing:
            raise DataValidationError(
                "core_market_data_batch",
                [
                    ValidationIssue(
                        code="MISSING_BATCH_TABLES",
                        message=f"Required batch tables are missing: {', '.join(missing)}",
                    )
                ],
            )
        for dataset in request.datasets:
            CsvDatasetPublisher._validate_request(_single_request(request=request, dataset=dataset))


class FrameBatchPublisher:
    """Publish an exact normalized frame batch with raw evidence and safe ownership."""

    def __init__(
        self,
        *,
        data_root: Path,
        required_tables: frozenset[str] = PUBLISHED_MARKET_TABLES,
        batch_validator: BatchFrameValidator | None = None,
    ) -> None:
        self.data_root = data_root
        self.required_tables = required_tables
        self.batch_validator = batch_validator or MarketDataBatchValidator()

    def publish(self, request: FrameBatchPublicationRequest) -> FrameBatchPublicationResult:
        """Validate twice, recover owned orphan outputs, and write Manifest last."""

        frames = self._validate_request(request)
        data_root = self.data_root.resolve()
        data_root.mkdir(parents=True, exist_ok=True)
        self._verify_source_evidence(request, data_root)

        version_dirs = {
            table_name: data_root / "normalized" / table_name / f"version={request.data_version}"
            for table_name in frames
        }
        manifest_path = data_root / "manifests" / f"{request.data_version}.json"
        report_path = data_root / "reports" / f"{request.data_version}.json"
        journal_path = data_root / "publication_journals" / f"{request.data_version}.json"
        if manifest_path.exists():
            raise FileExistsError(f"Published destination already exists: {manifest_path}")
        self._recover_owned_outputs(
            journal_path=journal_path,
            expected_request_hash=request.source_request_hash,
            version_dirs=version_dirs,
            report_path=report_path,
            data_root=data_root,
        )
        for destination in (*version_dirs.values(), report_path):
            if destination.exists():
                raise FileExistsError(
                    f"Unowned published destination already exists: {destination}"
                )
        journal = {
            "data_version": request.data_version,
            "report_path": report_path.relative_to(data_root).as_posix(),
            "source_request_hash": request.source_request_hash,
            "version_directories": [
                path.relative_to(data_root).as_posix() for _, path in sorted(version_dirs.items())
            ],
        }
        _write_json_create_only(journal_path, journal)

        staging_parent = data_root / ".staging"
        staging_parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="frame-batch-publish-", dir=staging_parent) as temporary:
            temporary_root = Path(temporary)
            artifacts_by_table: dict[str, tuple[_ParquetArtifact, ...]] = {}
            restored_frames: dict[str, pd.DataFrame] = {}
            for table_name, frame in sorted(frames.items()):
                staged_version_dir = temporary_root / table_name / f"version={request.data_version}"
                artifacts = CsvDatasetPublisher._write_parquet(
                    frame=frame,
                    table_name=table_name,
                    staged_version_dir=staged_version_dir,
                )
                artifacts_by_table[table_name] = artifacts
                restored_frames[table_name] = CsvDatasetPublisher._validate_parquet_round_trip(
                    artifacts=artifacts,
                    table_name=table_name,
                    expected_rows=len(frame),
                )
            self.batch_validator.validate(restored_frames)

            dataset_manifests = tuple(
                DatasetManifest(
                    name=table_name,
                    partition_columns=("year",) if table_name == "bars_daily" else (),
                    files=tuple(
                        CsvDatasetPublisher._build_final_file_manifest(
                            artifact=artifact,
                            temporary_root=temporary_root,
                        )
                        for artifact in artifacts_by_table[table_name]
                    ),
                )
                for table_name in sorted(artifacts_by_table)
            )
            manifest = DataVersionManifest(
                manifest_schema_version="2",
                data_version=request.data_version,
                created_at=request.created_at,
                source=request.source,
                source_request_hash=request.source_request_hash,
                source_evidence_manifest=request.source_evidence_manifest,
                code_commit=request.code_commit,
                validation_status=ValidationStatus.PASSED,
                validation_report_path=report_path.relative_to(data_root).as_posix(),
                datasets=dataset_manifests,
            )
            report = {
                "batch_validation": {
                    "name": self.batch_validator.name,
                    "status": "PASSED",
                },
                "created_at": request.created_at.isoformat(),
                "data_version": request.data_version,
                "datasets": {
                    table_name: {"row_count": len(frames[table_name])}
                    for table_name in sorted(frames)
                },
                "source": request.source,
                "source_evidence_manifest": request.source_evidence_manifest.relative_path,
                "source_evidence_sha256": request.source_evidence_manifest.sha256,
                "source_request_hash": request.source_request_hash,
                "validation_status": ValidationStatus.PASSED.value,
            }

            for table_name, version_dir in sorted(version_dirs.items()):
                version_dir.parent.mkdir(parents=True, exist_ok=True)
                staged = temporary_root / table_name / f"version={request.data_version}"
                staged.rename(version_dir)
                self._after_dataset_moved(table_name)
            _write_json_create_only(report_path, report)
            manifest_hash = write_manifest(manifest_path, manifest)

        journal_path.unlink()
        all_files = tuple(
            data_root / file.relative_path
            for dataset in manifest.datasets
            for file in dataset.files
        )
        return FrameBatchPublicationResult(
            manifest=manifest,
            manifest_hash=manifest_hash,
            manifest_path=manifest_path,
            validation_report_path=report_path,
            parquet_files=all_files,
        )

    def _after_dataset_moved(self, table_name: str) -> None:
        """Test seam for simulating a process failure during final moves."""

        del table_name

    def _validate_request(self, request: FrameBatchPublicationRequest) -> dict[str, pd.DataFrame]:
        if not _DATA_VERSION_PATTERN.fullmatch(request.data_version):
            raise ValueError("data_version contains unsafe or unsupported characters.")
        if not request.source.strip():
            raise ValueError("source cannot be blank.")
        if not re.fullmatch(r"[0-9a-f]{64}", request.source_request_hash):
            raise ValueError("source_request_hash must be a lowercase SHA-256 hash.")
        if not _COMMIT_PATTERN.fullmatch(request.code_commit):
            raise ValueError("code_commit must be a hexadecimal Git commit.")
        if request.created_at.tzinfo is None or request.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware UTC.")
        if request.created_at.utcoffset() != timedelta(0):
            raise ValueError("created_at must use UTC.")
        names = [dataset.table_name for dataset in request.datasets]
        if len(names) != len(set(names)):
            raise ValueError("Frame batch cannot contain duplicate table names.")
        missing = sorted(self.required_tables - set(names))
        extra = sorted(set(names) - self.required_tables)
        if missing or extra:
            details = []
            if missing:
                details.append(f"missing={','.join(missing)}")
            if extra:
                details.append(f"extra={','.join(extra)}")
            raise DataValidationError(
                "published_frame_batch",
                [
                    ValidationIssue(
                        code="INVALID_PUBLISHED_TABLE_SET",
                        message="Publication requires the configured exact table set: "
                        + "; ".join(details),
                    )
                ],
            )
        frames = {dataset.table_name: dataset.frame for dataset in request.datasets}
        for table_name, frame in frames.items():
            get_schema(table_name).validate(frame)
            if frame.empty:
                raise DataValidationError(
                    table_name,
                    [ValidationIssue(code="EMPTY_DATASET", message="Dataset has no rows.")],
                )
            if (
                "data_version" in frame
                and not (frame["data_version"] == request.data_version).all()
            ):
                raise DataValidationError(
                    table_name,
                    [
                        ValidationIssue(
                            code="DATA_VERSION_MISMATCH",
                            message="Frame data_version must match the publication request.",
                        )
                    ],
                )
            if "source" in frame and not (frame["source"] == request.source).all():
                raise DataValidationError(
                    table_name,
                    [
                        ValidationIssue(
                            code="SOURCE_MISMATCH",
                            message="Frame source must match the publication request.",
                        )
                    ],
                )
        self.batch_validator.validate(frames)
        return frames

    @staticmethod
    def _verify_source_evidence(request: FrameBatchPublicationRequest, data_root: Path) -> None:
        evidence_path = data_root / request.source_evidence_manifest.relative_path
        actual = build_file_manifest(
            root=data_root,
            file_path=evidence_path,
            row_count=request.source_evidence_manifest.row_count,
            schema_version=request.source_evidence_manifest.schema_version,
            min_date=request.source_evidence_manifest.min_date,
            max_date=request.source_evidence_manifest.max_date,
        )
        if actual != request.source_evidence_manifest:
            raise ValueError("Source evidence manifest changed after acquisition.")

    @staticmethod
    def _recover_owned_outputs(
        *,
        journal_path: Path,
        expected_request_hash: str,
        version_dirs: dict[str, Path],
        report_path: Path,
        data_root: Path,
    ) -> None:
        if not journal_path.exists():
            return
        payload = json.loads(journal_path.read_text(encoding="utf-8"))
        if payload.get("source_request_hash") != expected_request_hash:
            raise RuntimeError("Publication journal belongs to a different source request.")
        expected_paths = {path.relative_to(data_root).as_posix() for path in version_dirs.values()}
        if set(payload.get("version_directories", [])) != expected_paths:
            raise RuntimeError("Publication journal destinations do not match this request.")
        for path in version_dirs.values():
            _remove_owned_directory(path=path, data_root=data_root)
        if report_path.exists():
            _require_below_root(report_path, data_root).unlink()
        journal_path.unlink()


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_handle:
        while chunk := file_handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _source_request_hash(
    *, request: CsvPublicationRequest, source_hash: str, adapter_version: str
) -> str:
    payload = {
        "adapter_version": adapter_version,
        "source": request.source,
        "source_csv_sha256": source_hash,
        "table_name": request.table_name,
    }
    encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _batch_source_request_hash(
    *,
    request: CsvBatchPublicationRequest,
    source_hashes: dict[str, str],
    adapter_version: str,
) -> str:
    payload = {
        "adapter_version": adapter_version,
        "datasets": source_hashes,
        "source": request.source,
    }
    encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _single_request(
    *, request: CsvBatchPublicationRequest, dataset: CsvDatasetInput
) -> CsvPublicationRequest:
    return CsvPublicationRequest(
        table_name=dataset.table_name,
        csv_path=dataset.csv_path,
        data_version=request.data_version,
        source=request.source,
        code_commit=request.code_commit,
        created_at=request.created_at,
    )


def _write_json_create_only(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as file_handle:
        json.dump(payload, file_handle, ensure_ascii=True, indent=2, sort_keys=True)
        file_handle.write("\n")


def _require_below_root(path: Path, root: Path) -> Path:
    resolved_root = root.resolve(strict=True)
    resolved_path = path.resolve(strict=True)
    try:
        resolved_path.relative_to(resolved_root)
    except ValueError as exc:
        raise RuntimeError("Refusing to operate outside the configured data root.") from exc
    return resolved_path


def _remove_owned_directory(*, path: Path, data_root: Path) -> None:
    if not path.exists():
        return
    resolved = _require_below_root(path, data_root)
    if not resolved.is_dir():
        raise RuntimeError(f"Expected an owned publication directory: {resolved}")
    shutil.rmtree(resolved)
