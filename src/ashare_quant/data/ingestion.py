"""Recoverable BaoStock acquisition, checkpointing, and immutable publication."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol, Self

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ashare_quant.data.baostock_source import (
    SOURCE,
    BaoStockDataSlice,
    BaoStockDataSource,
)
from ashare_quant.data.cross_table import CORE_MARKET_TABLES, MarketDataBatchValidator
from ashare_quant.data.evidence import (
    EvidenceAttemptStatus,
    JsonlEvidenceRecorder,
    ProviderEvidenceSink,
    RawEvidencePublication,
)
from ashare_quant.data.manifest import (
    DataVersionManifest,
    FileManifest,
    build_file_manifest,
    read_manifest,
)
from ashare_quant.data.publisher import (
    PUBLISHED_MARKET_TABLES,
    FrameBatchPublicationRequest,
    FrameBatchPublicationResult,
    FrameBatchPublisher,
    FrameDatasetInput,
)
from ashare_quant.data.schema import get_schema

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_CODE_PATTERN = re.compile(r"^(sh|sz)\.\d{6}$")
_CHECKPOINT_DATE_COLUMNS = {
    "instruments": "list_date",
    "trading_calendar": "calendar_date",
    "bars_daily": "trading_date",
    "daily_status": "trading_date",
    "adjustment_factors": "effective_date",
}


class IngestionState(StrEnum):
    """Durable states for one recoverable ingestion run."""

    CREATED = "CREATED"
    FETCHING = "FETCHING"
    FETCHED = "FETCHED"
    VALIDATED = "VALIDATED"
    PUBLISHING = "PUBLISHING"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"


class BaoStockIngestionRequest(BaseModel):
    """Immutable identity of one requested real-data version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(pattern=_SAFE_ID)
    data_version: str = Field(pattern=_SAFE_ID)
    codes: tuple[str, ...] = Field(min_length=1)
    start_date: date
    end_date: date
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @field_validator("codes")
    @classmethod
    def normalize_codes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(sorted(code.strip().lower() for code in values))
        if len(normalized) != len(set(normalized)):
            raise ValueError("codes must be unique.")
        invalid = [code for code in normalized if not _CODE_PATTERN.fullmatch(code)]
        if invalid:
            raise ValueError(f"Invalid BaoStock codes: {', '.join(invalid)}")
        return normalized

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end_date < self.start_date:
            raise ValueError("end_date cannot precede start_date.")
        return self

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def source_request_hash(self) -> str:
        payload = {
            "adapter_contract": "baostock-v1",
            "codes": list(self.codes),
            "end_date": self.end_date.isoformat(),
            "source": SOURCE,
            "start_date": self.start_date.isoformat(),
        }
        encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class IngestionRunSnapshot(BaseModel):
    """Latest durable state; history remains append-only in a separate JSONL file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(pattern=_SAFE_ID)
    data_version: str = Field(pattern=_SAFE_ID)
    source_request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: IngestionState
    attempt: int = Field(ge=0)
    updated_at: datetime
    checkpoint_manifest_path: str | None = None
    published_manifest_path: str | None = None
    error_code: str | None = None
    error_message: str | None = None

    @field_validator("updated_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        _require_utc(value)
        return value


class CheckpointManifest(BaseModel):
    """Hash-linked normalized frames reusable after publication interruption."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    checkpoint_schema_version: str = "1"
    run_id: str = Field(pattern=_SAFE_ID)
    attempt: int = Field(ge=1)
    source_request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime
    evidence_manifest: FileManifest
    tables: tuple[FileManifest, ...] = Field(min_length=5, max_length=5)

    @field_validator("created_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        _require_utc(value)
        return value

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


class BaoStockSliceSource(Protocol):
    """Source boundary used by the runner and replaceable in tests."""

    def load_slice(
        self,
        *,
        codes: tuple[str, ...],
        start_date: date,
        end_date: date,
        data_version: str,
        system_available_at: datetime,
    ) -> BaoStockDataSlice: ...


SourceFactory = Callable[[ProviderEvidenceSink], BaoStockSliceSource]
Clock = Callable[[], datetime]


class IngestionRunError(RuntimeError):
    """Stable operational error raised before unsafe retry or overwrite."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class BaoStockIngestionResult:
    """Published result plus whether this call reused an existing version."""

    manifest: DataVersionManifest
    manifest_path: Path
    state_path: Path
    attempt: int
    idempotent_reuse: bool
    parquet_files: tuple[Path, ...]


class BaoStockIngestionRunner:
    """Fetch once, checkpoint normalized frames, and resume publication safely."""

    def __init__(
        self,
        *,
        data_root: Path,
        source_factory: SourceFactory | None = None,
        publisher: FrameBatchPublisher | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.data_root = data_root.resolve()
        self.source_factory = source_factory or _real_source_factory
        self.publisher = publisher or FrameBatchPublisher(data_root=self.data_root)
        self.clock = clock or (lambda: datetime.now(UTC))

    def run(self, request: BaoStockIngestionRequest) -> BaoStockIngestionResult:
        """Run or resume one request without overwriting evidence or published data."""

        self.data_root.mkdir(parents=True, exist_ok=True)
        now = self._now()
        request_hash = request.source_request_hash()
        run_root = self.data_root / "ingestion_runs" / request.run_id
        self._ensure_request_identity(run_root=run_root, request=request)
        manifest_path = self.data_root / "manifests" / f"{request.data_version}.json"
        if manifest_path.exists():
            return self._reuse_published(
                request=request,
                request_hash=request_hash,
                manifest_path=manifest_path,
                run_root=run_root,
                now=now,
            )

        checkpoint = self._find_latest_checkpoint(
            run_root=run_root,
            source_request_hash=request_hash,
        )
        if checkpoint is None:
            attempt = self._next_attempt(request.run_id, run_root)
            try:
                frames, evidence, checkpoint_path = self._fetch_and_checkpoint(
                    request=request,
                    request_hash=request_hash,
                    run_root=run_root,
                    attempt=attempt,
                )
            except BaseException as exc:
                if self._current_state(run_root) is not IngestionState.FAILED:
                    self._set_failed(
                        run_root=run_root,
                        request=request,
                        attempt=attempt,
                        now=self._now(),
                        exc=exc,
                    )
                raise
        else:
            checkpoint_path, checkpoint_manifest = checkpoint
            attempt = checkpoint_manifest.attempt
            try:
                frames, evidence = self._load_checkpoint(
                    checkpoint_path=checkpoint_path,
                    expected_request_hash=request_hash,
                )
            except BaseException as exc:
                self._set_failed(
                    run_root=run_root,
                    request=request,
                    attempt=attempt,
                    now=self._now(),
                    exc=exc,
                    checkpoint_path=checkpoint_path,
                )
                raise
            self._set_state(
                run_root=run_root,
                request=request,
                state=IngestionState.FETCHED,
                attempt=attempt,
                now=self._now(),
                checkpoint_path=checkpoint_path,
            )

        try:
            self._validate_frames(frames)
        except BaseException as exc:
            self._set_failed(
                run_root=run_root,
                request=request,
                attempt=attempt,
                now=self._now(),
                exc=exc,
                checkpoint_path=checkpoint_path,
            )
            raise
        self._set_state(
            run_root=run_root,
            request=request,
            state=IngestionState.VALIDATED,
            attempt=attempt,
            now=self._now(),
            checkpoint_path=checkpoint_path,
        )
        self._set_state(
            run_root=run_root,
            request=request,
            state=IngestionState.PUBLISHING,
            attempt=attempt,
            now=self._now(),
            checkpoint_path=checkpoint_path,
        )
        try:
            publication = self.publisher.publish(
                FrameBatchPublicationRequest(
                    datasets=tuple(
                        FrameDatasetInput(table_name=name, frame=frames[name])
                        for name in sorted(frames)
                    ),
                    data_version=request.data_version,
                    source=SOURCE,
                    source_request_hash=request_hash,
                    source_evidence_manifest=evidence,
                    code_commit=request.code_commit,
                    created_at=self._now(),
                )
            )
        except BaseException as exc:
            self._set_failed(
                run_root=run_root,
                request=request,
                attempt=attempt,
                now=self._now(),
                exc=exc,
                checkpoint_path=checkpoint_path,
            )
            raise
        self._set_state(
            run_root=run_root,
            request=request,
            state=IngestionState.PUBLISHED,
            attempt=attempt,
            now=self._now(),
            checkpoint_path=checkpoint_path,
            published_manifest_path=publication.manifest_path,
        )
        return _result_from_publication(
            publication=publication,
            state_path=run_root / "state.json",
            attempt=attempt,
            idempotent_reuse=False,
        )

    def _fetch_and_checkpoint(
        self,
        *,
        request: BaoStockIngestionRequest,
        request_hash: str,
        run_root: Path,
        attempt: int,
    ) -> tuple[dict[str, pd.DataFrame], FileManifest, Path]:
        started_at = self._now()
        recorder = JsonlEvidenceRecorder(
            data_root=self.data_root,
            source=SOURCE,
            run_id=request.run_id,
            attempt=attempt,
            started_at=started_at,
        )
        self._set_state(
            run_root=run_root,
            request=request,
            state=IngestionState.FETCHING,
            attempt=attempt,
            now=started_at,
        )
        try:
            source = self.source_factory(recorder)
            data_slice = source.load_slice(
                codes=request.codes,
                start_date=request.start_date,
                end_date=request.end_date,
                data_version=request.data_version,
                system_available_at=started_at,
            )
        except BaseException as exc:
            self._finalize_failed_evidence(recorder=recorder, exc=exc)
            self._set_failed(
                run_root=run_root,
                request=request,
                attempt=attempt,
                now=self._now(),
                exc=exc,
            )
            raise
        evidence = recorder.finalize(
            status=EvidenceAttemptStatus.SUCCEEDED,
            finished_at=self._now(),
        )
        frames = _slice_frames(data_slice)
        checkpoint_path = self._write_checkpoint(
            run_root=run_root,
            run_id=request.run_id,
            attempt=attempt,
            request_hash=request_hash,
            frames=frames,
            evidence=evidence,
            created_at=self._now(),
        )
        self._set_state(
            run_root=run_root,
            request=request,
            state=IngestionState.FETCHED,
            attempt=attempt,
            now=self._now(),
            checkpoint_path=checkpoint_path,
        )
        return frames, evidence.manifest_file, checkpoint_path

    def _write_checkpoint(
        self,
        *,
        run_root: Path,
        run_id: str,
        attempt: int,
        request_hash: str,
        frames: dict[str, pd.DataFrame],
        evidence: RawEvidencePublication,
        created_at: datetime,
    ) -> Path:
        attempt_root = run_root / f"attempt={attempt:04d}"
        attempt_root.mkdir(parents=True, exist_ok=True)
        checkpoint_root = attempt_root / "checkpoint"
        if checkpoint_root.exists():
            raise IngestionRunError(
                "CHECKPOINT_ALREADY_EXISTS",
                f"Checkpoint already exists for attempt {attempt}.",
            )
        with TemporaryDirectory(prefix="checkpoint-", dir=attempt_root) as temporary:
            temporary_root = Path(temporary)
            for table_name, frame in sorted(frames.items()):
                ordered = frame.sort_values(
                    list(get_schema(table_name).primary_key), kind="stable"
                ).reset_index(drop=True)
                ordered.to_parquet(
                    temporary_root / f"{table_name}.parquet",
                    engine="pyarrow",
                    index=False,
                )
            temporary_root.rename(checkpoint_root)
        table_files = tuple(
            self._checkpoint_file_manifest(
                checkpoint_root=checkpoint_root,
                table_name=table_name,
                frame=frames[table_name],
            )
            for table_name in sorted(frames)
        )
        manifest = CheckpointManifest(
            run_id=run_id,
            attempt=attempt,
            source_request_hash=request_hash,
            created_at=created_at,
            evidence_manifest=evidence.manifest_file,
            tables=table_files,
        )
        manifest_path = checkpoint_root / "manifest.json"
        _write_text_create_only(manifest_path, manifest.canonical_json() + "\n")
        return manifest_path

    def _checkpoint_file_manifest(
        self,
        *,
        checkpoint_root: Path,
        table_name: str,
        frame: pd.DataFrame,
    ) -> FileManifest:
        date_column = _CHECKPOINT_DATE_COLUMNS[table_name]
        dates = frame[date_column]
        return build_file_manifest(
            root=self.data_root,
            file_path=checkpoint_root / f"{table_name}.parquet",
            row_count=len(frame),
            schema_version="1",
            min_date=dates.min(),
            max_date=dates.max(),
        )

    def _find_latest_checkpoint(
        self,
        *,
        run_root: Path,
        source_request_hash: str,
    ) -> tuple[Path, CheckpointManifest] | None:
        candidates = sorted(
            run_root.glob("attempt=*/checkpoint/manifest.json"),
            reverse=True,
        )
        for path in candidates:
            manifest = CheckpointManifest.model_validate_json(path.read_text(encoding="utf-8"))
            if manifest.source_request_hash == source_request_hash:
                return path, manifest
        return None

    def _load_checkpoint(
        self,
        *,
        checkpoint_path: Path,
        expected_request_hash: str,
    ) -> tuple[dict[str, pd.DataFrame], FileManifest]:
        manifest = CheckpointManifest.model_validate_json(
            checkpoint_path.read_text(encoding="utf-8")
        )
        if manifest.source_request_hash != expected_request_hash:
            raise IngestionRunError(
                "CHECKPOINT_REQUEST_MISMATCH",
                "Checkpoint belongs to a different source request.",
            )
        frames: dict[str, pd.DataFrame] = {}
        for entry in manifest.tables:
            path = self.data_root / entry.relative_path
            actual = build_file_manifest(
                root=self.data_root,
                file_path=path,
                row_count=entry.row_count,
                schema_version=entry.schema_version,
                min_date=entry.min_date,
                max_date=entry.max_date,
            )
            if actual != entry:
                raise IngestionRunError(
                    "CHECKPOINT_TAMPERED",
                    f"Checkpoint file changed: {entry.relative_path}",
                )
            table_name = path.stem
            frame = pd.read_parquet(path, engine="pyarrow")
            get_schema(table_name).validate(frame)
            frames[table_name] = frame
        evidence_path = self.data_root / manifest.evidence_manifest.relative_path
        actual_evidence = build_file_manifest(
            root=self.data_root,
            file_path=evidence_path,
            row_count=manifest.evidence_manifest.row_count,
            schema_version=manifest.evidence_manifest.schema_version,
        )
        if actual_evidence != manifest.evidence_manifest:
            raise IngestionRunError(
                "EVIDENCE_TAMPERED",
                "Raw evidence manifest changed after checkpoint creation.",
            )
        self._validate_frames(frames)
        return frames, manifest.evidence_manifest

    @staticmethod
    def _validate_frames(frames: dict[str, pd.DataFrame]) -> None:
        if set(frames) != PUBLISHED_MARKET_TABLES:
            raise IngestionRunError(
                "INVALID_CHECKPOINT_TABLE_SET",
                "Checkpoint must contain exactly five normalized market tables.",
            )
        for name, frame in frames.items():
            get_schema(name).validate(frame)
        MarketDataBatchValidator().validate({name: frames[name] for name in CORE_MARKET_TABLES})

    def _ensure_request_identity(
        self,
        *,
        run_root: Path,
        request: BaoStockIngestionRequest,
    ) -> None:
        run_root.mkdir(parents=True, exist_ok=True)
        request_path = run_root / "request.json"
        canonical = request.canonical_json() + "\n"
        if request_path.exists():
            if request_path.read_text(encoding="utf-8") != canonical:
                raise IngestionRunError(
                    "RUN_REQUEST_CONFLICT",
                    "run_id already belongs to a different immutable request.",
                )
            return
        _write_text_create_only(request_path, canonical)
        self._set_state(
            run_root=run_root,
            request=request,
            state=IngestionState.CREATED,
            attempt=0,
            now=self._now(),
        )

    def _reuse_published(
        self,
        *,
        request: BaoStockIngestionRequest,
        request_hash: str,
        manifest_path: Path,
        run_root: Path,
        now: datetime,
    ) -> BaoStockIngestionResult:
        manifest = read_manifest(manifest_path)
        if (
            manifest.source != SOURCE
            or manifest.source_request_hash != request_hash
            or manifest.code_commit != request.code_commit
        ):
            raise IngestionRunError(
                "PUBLISHED_VERSION_CONFLICT",
                "data_version already exists with different source inputs or code.",
            )
        attempt = self._current_attempt(run_root)
        self._set_state(
            run_root=run_root,
            request=request,
            state=IngestionState.PUBLISHED,
            attempt=attempt,
            now=now,
            published_manifest_path=manifest_path,
        )
        parquet_files = tuple(
            self.data_root / file.relative_path
            for dataset in manifest.datasets
            for file in dataset.files
        )
        return BaoStockIngestionResult(
            manifest=manifest,
            manifest_path=manifest_path,
            state_path=run_root / "state.json",
            attempt=attempt,
            idempotent_reuse=True,
            parquet_files=parquet_files,
        )

    def _set_failed(
        self,
        *,
        run_root: Path,
        request: BaoStockIngestionRequest,
        attempt: int,
        now: datetime,
        exc: BaseException,
        checkpoint_path: Path | None = None,
    ) -> None:
        self._set_state(
            run_root=run_root,
            request=request,
            state=IngestionState.FAILED,
            attempt=attempt,
            now=now,
            checkpoint_path=checkpoint_path,
            error_code=str(getattr(exc, "code", type(exc).__name__)),
            error_message=str(exc),
        )

    def _set_state(
        self,
        *,
        run_root: Path,
        request: BaoStockIngestionRequest,
        state: IngestionState,
        attempt: int,
        now: datetime,
        checkpoint_path: Path | None = None,
        published_manifest_path: Path | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        snapshot = IngestionRunSnapshot(
            run_id=request.run_id,
            data_version=request.data_version,
            source_request_hash=request.source_request_hash(),
            state=state,
            attempt=attempt,
            updated_at=now,
            checkpoint_manifest_path=_relative_or_none(checkpoint_path, self.data_root),
            published_manifest_path=_relative_or_none(published_manifest_path, self.data_root),
            error_code=error_code,
            error_message=error_message,
        )
        payload = snapshot.model_dump_json(exclude_none=True)
        _write_text_atomic(run_root / "state.json", payload + "\n")
        with (run_root / "history.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.write("\n")

    def _next_attempt(self, run_id: str, run_root: Path) -> int:
        attempts = [self._current_attempt(run_root)]
        raw_root = self.data_root / "raw" / SOURCE / run_id
        for root in (run_root, raw_root):
            if root.exists():
                for path in root.glob("attempt=*"):
                    try:
                        attempts.append(int(path.name.split("=", maxsplit=1)[1]))
                    except (IndexError, ValueError):
                        continue
        return max(attempts, default=0) + 1

    @staticmethod
    def _current_attempt(run_root: Path) -> int:
        state_path = run_root / "state.json"
        if not state_path.exists():
            return 0
        return IngestionRunSnapshot.model_validate_json(
            state_path.read_text(encoding="utf-8")
        ).attempt

    @staticmethod
    def _current_state(run_root: Path) -> IngestionState | None:
        state_path = run_root / "state.json"
        if not state_path.exists():
            return None
        return IngestionRunSnapshot.model_validate_json(
            state_path.read_text(encoding="utf-8")
        ).state

    def _now(self) -> datetime:
        value = self.clock()
        _require_utc(value)
        return value

    def _finalize_failed_evidence(
        self, *, recorder: JsonlEvidenceRecorder, exc: BaseException
    ) -> None:
        recorder.finalize(
            status=EvidenceAttemptStatus.FAILED,
            finished_at=self._now(),
            error_code=str(getattr(exc, "code", type(exc).__name__)),
            error_message=str(exc),
        )


def _real_source_factory(sink: ProviderEvidenceSink) -> BaoStockDataSource:
    return BaoStockDataSource.from_installed(evidence_sink=sink)


def _slice_frames(data_slice: BaoStockDataSlice) -> dict[str, pd.DataFrame]:
    return {
        "adjustment_factors": data_slice.adjustment_factors,
        "bars_daily": data_slice.bars_daily,
        "daily_status": data_slice.daily_status,
        "instruments": data_slice.instruments,
        "trading_calendar": data_slice.trading_calendar,
    }


def _result_from_publication(
    *,
    publication: FrameBatchPublicationResult,
    state_path: Path,
    attempt: int,
    idempotent_reuse: bool,
) -> BaoStockIngestionResult:
    return BaoStockIngestionResult(
        manifest=publication.manifest,
        manifest_path=publication.manifest_path,
        state_path=state_path,
        attempt=attempt,
        idempotent_reuse=idempotent_reuse,
        parquet_files=publication.parquet_files,
    )


def _relative_or_none(path: Path | None, root: Path) -> str | None:
    if path is None:
        return None
    return path.resolve().relative_to(root.resolve()).as_posix()


def _write_text_create_only(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def _write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8", newline="\n")
    temporary.replace(path)


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware UTC.")
    if value.utcoffset() != timedelta(0):
        raise ValueError("Timestamp must use UTC.")
