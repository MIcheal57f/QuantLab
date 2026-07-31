"""Recoverable point-in-time BaoStock universe acquisition and publication."""

from __future__ import annotations

import json
import multiprocessing
import os
import queue
import re
import time as time_module
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Protocol, Self

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator, model_validator

from ashare_quant.data.baostock_source import SOURCE
from ashare_quant.data.baostock_universe import (
    SUPPORTED_BAOSTOCK_UNIVERSES,
    BaoStockUniverseRevision,
    BaoStockUniverseSource,
    _build_membership_frame,
    _build_universe_frame,
    _coalesce_compositions,
    _combine_component_revisions,
    _CompositionRevision,
    _parse_revision_frame,
    _resolve_spec,
    _validate_explained_component_shortfalls,
    universe_source_request_hash,
)
from ashare_quant.data.evidence import (
    EvidenceAttemptStatus,
    JsonlEvidenceRecorder,
    ProviderEvidenceSink,
    RawEvidencePublication,
)
from ashare_quant.data.ingestion import IngestionState
from ashare_quant.data.manifest import (
    DataVersionManifest,
    FileManifest,
    build_file_manifest,
    read_manifest,
)
from ashare_quant.data.publisher import (
    PUBLISHED_UNIVERSE_TABLES,
    FrameBatchPublicationRequest,
    FrameBatchPublisher,
    FrameDatasetInput,
)
from ashare_quant.data.schema import get_schema
from ashare_quant.data.universe import UniverseBatchValidator, minimum_index_member_count

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_RETRYABLE_CODES = {
    "LOGIN_FAILED",
    "LOGOUT_FAILED",
    "PROVIDER_ERROR",
    "PROVIDER_REQUEST_FAILED",
    "PROVIDER_TIMEOUT",
    "REVISION_WORKER_FAILED",
}


class BaoStockUniverseIngestionRequest(BaseModel):
    """Immutable identity plus bounded retry policy for one universe version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(pattern=_SAFE_ID)
    data_version: str = Field(pattern=_SAFE_ID)
    universe: str
    start_date: date
    end_date: date
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")
    request_timeout_seconds: PositiveInt = Field(default=120, ge=10, le=600)
    max_revision_retries: PositiveInt = Field(default=5, le=20)
    retry_backoff_seconds: int = Field(default=3, ge=0, le=60)

    @field_validator("universe")
    @classmethod
    def validate_universe(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in SUPPORTED_BAOSTOCK_UNIVERSES:
            raise ValueError(f"Unsupported BaoStock universe: {value}")
        return normalized

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end_date < self.start_date:
            raise ValueError("end_date cannot precede start_date.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    def source_request_hash(self) -> str:
        return universe_source_request_hash(
            universe=self.universe,
            start_date=self.start_date,
            end_date=self.end_date,
        )


class UniverseRevisionCheckpoint(BaseModel):
    """One validated component revision plus its durable raw evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    component: str
    query_date: date
    effective_date: date
    members: tuple[str, ...] = Field(min_length=1)
    evidence_file: FileManifest

    @field_validator("members")
    @classmethod
    def validate_members(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if tuple(sorted(values)) != values or len(values) != len(set(values)):
            raise ValueError("members must be unique and sorted.")
        return values


class UniverseCheckpointManifest(BaseModel):
    """Atomic progress marker updated after every successful revision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    checkpoint_schema_version: str = "1"
    run_id: str = Field(pattern=_SAFE_ID)
    data_version: str = Field(pattern=_SAFE_ID)
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime
    updated_at: datetime
    revisions: tuple[UniverseRevisionCheckpoint, ...] = ()
    master_instruments_file: FileManifest | None = None
    master_evidence_file: FileManifest | None = None

    @field_validator("created_at", "updated_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        _require_utc(value)
        return value

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json", exclude_none=True),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )


class UniverseIngestionRunSnapshot(BaseModel):
    """Human-readable current state for monitoring and safe restart."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(pattern=_SAFE_ID)
    data_version: str = Field(pattern=_SAFE_ID)
    source_request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: IngestionState
    updated_at: datetime
    component_revision_counts: dict[str, int]
    current_component: str | None = None
    current_query_date: date | None = None
    published_manifest_path: str | None = None
    error_code: str | None = None
    error_message: str | None = None

    @field_validator("updated_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        _require_utc(value)
        return value


class UniverseRevisionSource(Protocol):
    def load_revision(
        self,
        *,
        universe: str,
        query_date: date,
    ) -> BaoStockUniverseRevision: ...

    def load_master_instruments(
        self,
        *,
        member_codes: frozenset[str],
        data_version: str,
        system_available_at: datetime,
    ) -> pd.DataFrame: ...


UniverseSourceFactory = Callable[[ProviderEvidenceSink], UniverseRevisionSource]


class UniverseIngestionError(RuntimeError):
    """Stable operational failure for the recoverable universe runner."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class BaoStockUniverseIngestionResult:
    manifest: DataVersionManifest
    manifest_path: Path
    state_path: Path
    provider_snapshot_count: int
    distinct_composition_count: int
    idempotent_reuse: bool
    parquet_files: tuple[Path, ...]


class BaoStockUniverseIngestionRunner:
    """Checkpoint every historical revision and publish the complete union once."""

    def __init__(
        self,
        *,
        data_root: Path,
        source_factory: UniverseSourceFactory | None = None,
        publisher: FrameBatchPublisher | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.data_root = data_root.resolve()
        self.source_factory = source_factory
        self.publisher = publisher or FrameBatchPublisher(
            data_root=self.data_root,
            required_tables=PUBLISHED_UNIVERSE_TABLES,
            batch_validator=UniverseBatchValidator(),
        )
        self.clock = clock or (lambda: datetime.now(UTC))

    def run(
        self,
        request: BaoStockUniverseIngestionRequest,
    ) -> BaoStockUniverseIngestionResult:
        self.data_root.mkdir(parents=True, exist_ok=True)
        run_root = self.data_root / "universe_ingestion_runs" / request.run_id
        self._ensure_request_identity(run_root=run_root, request=request)
        manifest_path = self.data_root / "manifests" / f"{request.data_version}.json"
        if manifest_path.exists():
            return self._reuse_published(
                request=request,
                manifest_path=manifest_path,
                run_root=run_root,
            )

        checkpoint_path = run_root / "checkpoint.json"
        checkpoint = self._load_or_create_checkpoint(
            request=request,
            checkpoint_path=checkpoint_path,
        )
        components = _component_keys(request.universe)
        try:
            for component in components:
                checkpoint = self._complete_component(
                    request=request,
                    component=component,
                    checkpoint=checkpoint,
                    checkpoint_path=checkpoint_path,
                    run_root=run_root,
                )
            checkpoint, instruments = self._load_or_fetch_master(
                request=request,
                checkpoint=checkpoint,
                checkpoint_path=checkpoint_path,
                run_root=run_root,
            )
            frames, provider_snapshots, distinct_compositions = _build_frames(
                request=request,
                checkpoint=checkpoint,
                instruments=instruments,
            )
            evidence_index = self._write_evidence_index(
                request=request,
                checkpoint=checkpoint,
                run_root=run_root,
            )
            self._set_state(
                run_root=run_root,
                request=request,
                checkpoint=checkpoint,
                state=IngestionState.VALIDATED,
            )
            self._set_state(
                run_root=run_root,
                request=request,
                checkpoint=checkpoint,
                state=IngestionState.PUBLISHING,
            )
            publication = self.publisher.publish(
                FrameBatchPublicationRequest(
                    datasets=tuple(
                        FrameDatasetInput(table_name=name, frame=frames[name])
                        for name in sorted(frames)
                    ),
                    data_version=request.data_version,
                    source=SOURCE,
                    source_request_hash=request.source_request_hash(),
                    source_evidence_manifest=evidence_index,
                    code_commit=request.code_commit,
                    created_at=self._now(),
                )
            )
        except BaseException as exc:
            checkpoint = _latest_checkpoint_or_fallback(
                checkpoint_path=checkpoint_path,
                fallback=checkpoint,
                request=request,
            )
            self._set_state(
                run_root=run_root,
                request=request,
                checkpoint=checkpoint,
                state=IngestionState.FAILED,
                error_code=str(getattr(exc, "code", type(exc).__name__)),
                error_message=str(exc),
            )
            raise

        self._set_state(
            run_root=run_root,
            request=request,
            checkpoint=checkpoint,
            state=IngestionState.PUBLISHED,
            published_manifest_path=publication.manifest_path,
        )
        return BaoStockUniverseIngestionResult(
            manifest=publication.manifest,
            manifest_path=publication.manifest_path,
            state_path=run_root / "state.json",
            provider_snapshot_count=provider_snapshots,
            distinct_composition_count=distinct_compositions,
            idempotent_reuse=False,
            parquet_files=publication.parquet_files,
        )

    def _complete_component(
        self,
        *,
        request: BaoStockUniverseIngestionRequest,
        component: str,
        checkpoint: UniverseCheckpointManifest,
        checkpoint_path: Path,
        run_root: Path,
    ) -> UniverseCheckpointManifest:
        while True:
            revisions = _component_revisions(checkpoint, component)
            if revisions and revisions[0].effective_date <= request.start_date:
                return checkpoint
            query_date = (
                request.end_date
                if not revisions
                else revisions[0].effective_date - timedelta(days=1)
            )
            self._set_state(
                run_root=run_root,
                request=request,
                checkpoint=checkpoint,
                state=IngestionState.FETCHING,
                current_component=component,
                current_query_date=query_date,
            )
            revision = self._fetch_revision_with_retry(
                request=request,
                component=component,
                query_date=query_date,
                run_root=run_root,
            )
            checkpoint = _append_revision(
                checkpoint=checkpoint,
                revision=revision,
                updated_at=self._now(),
            )
            _write_checkpoint(checkpoint_path, checkpoint)
            self._set_state(
                run_root=run_root,
                request=request,
                checkpoint=checkpoint,
                state=IngestionState.FETCHED,
            )

    def _fetch_revision_with_retry(
        self,
        *,
        request: BaoStockUniverseIngestionRequest,
        component: str,
        query_date: date,
        run_root: Path,
    ) -> UniverseRevisionCheckpoint:
        last_error: BaseException | None = None
        for retry in range(1, request.max_revision_retries + 1):
            try:
                return self._fetch_revision(
                    request=request,
                    component=component,
                    query_date=query_date,
                    run_root=run_root,
                    retry=retry,
                )
            except BaseException as exc:
                last_error = exc
                code = str(getattr(exc, "code", type(exc).__name__))
                if code not in _RETRYABLE_CODES or retry == request.max_revision_retries:
                    raise
                if request.retry_backoff_seconds:
                    time_module.sleep(request.retry_backoff_seconds)
        raise UniverseIngestionError(
            "REVISION_RETRY_EXHAUSTED",
            str(last_error),
        )

    def _fetch_revision(
        self,
        *,
        request: BaoStockUniverseIngestionRequest,
        component: str,
        query_date: date,
        run_root: Path,
        retry: int,
    ) -> UniverseRevisionCheckpoint:
        evidence_run_id = _available_evidence_run_id(
            data_root=self.data_root,
            run_id=request.run_id,
            suffix=f"{component}.{query_date:%Y%m%d}.r{retry}",
        )
        if self.source_factory is None:
            return _fetch_real_revision_subprocess(
                data_root=self.data_root,
                evidence_run_id=evidence_run_id,
                component=component,
                query_date=query_date,
                timeout_seconds=request.request_timeout_seconds,
            )
        started_at = self._now()
        recorder = JsonlEvidenceRecorder(
            data_root=self.data_root,
            source=SOURCE,
            run_id=evidence_run_id,
            attempt=1,
            started_at=started_at,
        )
        evidence: RawEvidencePublication | None = None
        try:
            revision = self.source_factory(recorder).load_revision(
                universe=component,
                query_date=query_date,
            )
            evidence = recorder.finalize(
                status=EvidenceAttemptStatus.SUCCEEDED,
                finished_at=self._now(),
            )
        except BaseException as exc:
            if evidence is None:
                recorder.finalize(
                    status=EvidenceAttemptStatus.FAILED,
                    finished_at=self._now(),
                    error_code=str(getattr(exc, "code", type(exc).__name__)),
                    error_message=str(exc),
                )
            raise
        del run_root
        return _checkpoint_from_revision(revision=revision, evidence=evidence.manifest_file)

    def _load_or_fetch_master(
        self,
        *,
        request: BaoStockUniverseIngestionRequest,
        checkpoint: UniverseCheckpointManifest,
        checkpoint_path: Path,
        run_root: Path,
    ) -> tuple[UniverseCheckpointManifest, pd.DataFrame]:
        if checkpoint.master_instruments_file is not None:
            if checkpoint.master_evidence_file is None:
                raise UniverseIngestionError(
                    "MASTER_CHECKPOINT_INCOMPLETE",
                    "Master instruments exist without evidence.",
                )
            _verify_file(self.data_root, checkpoint.master_instruments_file)
            _verify_file(self.data_root, checkpoint.master_evidence_file)
            path = self.data_root / checkpoint.master_instruments_file.relative_path
            frame = pd.read_parquet(path, engine="pyarrow")
            get_schema("instruments").validate(frame)
            return checkpoint, frame

        member_codes = frozenset(
            code for revision in checkpoint.revisions for code in revision.members
        )
        self._set_state(
            run_root=run_root,
            request=request,
            checkpoint=checkpoint,
            state=IngestionState.FETCHING,
            current_component="stock_master",
        )
        instruments, evidence = self._fetch_master_with_retry(
            request=request,
            member_codes=member_codes,
        )
        master_file = _write_master_checkpoint(
            data_root=self.data_root,
            run_root=run_root,
            frame=instruments,
        )
        checkpoint = checkpoint.model_copy(
            update={
                "updated_at": self._now(),
                "master_instruments_file": master_file,
                "master_evidence_file": evidence,
            }
        )
        _write_checkpoint(checkpoint_path, checkpoint)
        return checkpoint, instruments

    def _fetch_master_with_retry(
        self,
        *,
        request: BaoStockUniverseIngestionRequest,
        member_codes: frozenset[str],
    ) -> tuple[pd.DataFrame, FileManifest]:
        last_error: BaseException | None = None
        for retry in range(1, request.max_revision_retries + 1):
            try:
                return self._fetch_master(
                    request=request,
                    member_codes=member_codes,
                    retry=retry,
                )
            except BaseException as exc:
                last_error = exc
                code = str(getattr(exc, "code", type(exc).__name__))
                if code not in _RETRYABLE_CODES or retry == request.max_revision_retries:
                    raise
                if request.retry_backoff_seconds:
                    time_module.sleep(request.retry_backoff_seconds)
        raise UniverseIngestionError("MASTER_RETRY_EXHAUSTED", str(last_error))

    def _fetch_master(
        self,
        *,
        request: BaoStockUniverseIngestionRequest,
        member_codes: frozenset[str],
        retry: int,
    ) -> tuple[pd.DataFrame, FileManifest]:
        evidence_run_id = _available_evidence_run_id(
            data_root=self.data_root,
            run_id=request.run_id,
            suffix=f"stock-master.r{retry}",
        )
        started_at = self._now()
        if self.source_factory is None:
            return _fetch_real_master_subprocess(
                data_root=self.data_root,
                evidence_run_id=evidence_run_id,
                member_codes=member_codes,
                data_version=request.data_version,
                system_available_at=started_at,
                timeout_seconds=request.request_timeout_seconds,
            )
        recorder = JsonlEvidenceRecorder(
            data_root=self.data_root,
            source=SOURCE,
            run_id=evidence_run_id,
            attempt=1,
            started_at=started_at,
        )
        evidence: RawEvidencePublication | None = None
        try:
            frame = self.source_factory(recorder).load_master_instruments(
                member_codes=member_codes,
                data_version=request.data_version,
                system_available_at=started_at,
            )
            evidence = recorder.finalize(
                status=EvidenceAttemptStatus.SUCCEEDED,
                finished_at=self._now(),
            )
        except BaseException as exc:
            if evidence is None:
                recorder.finalize(
                    status=EvidenceAttemptStatus.FAILED,
                    finished_at=self._now(),
                    error_code=str(getattr(exc, "code", type(exc).__name__)),
                    error_message=str(exc),
                )
            raise
        return frame, evidence.manifest_file

    def _load_or_create_checkpoint(
        self,
        *,
        request: BaoStockUniverseIngestionRequest,
        checkpoint_path: Path,
    ) -> UniverseCheckpointManifest:
        if checkpoint_path.exists():
            checkpoint = UniverseCheckpointManifest.model_validate_json(
                checkpoint_path.read_text(encoding="utf-8")
            )
            if (
                checkpoint.run_id != request.run_id
                or checkpoint.data_version != request.data_version
                or checkpoint.request_hash != request.source_request_hash()
            ):
                raise UniverseIngestionError(
                    "CHECKPOINT_REQUEST_MISMATCH",
                    "Universe checkpoint belongs to another immutable request.",
                )
            _verify_checkpoint_evidence(self.data_root, checkpoint)
            return checkpoint

        imported = _import_best_legacy_evidence(
            data_root=self.data_root,
            request=request,
        )
        now = self._now()
        checkpoint = UniverseCheckpointManifest(
            run_id=request.run_id,
            data_version=request.data_version,
            request_hash=request.source_request_hash(),
            created_at=now,
            updated_at=now,
            revisions=imported,
        )
        _write_checkpoint(checkpoint_path, checkpoint)
        return checkpoint

    def _write_evidence_index(
        self,
        *,
        request: BaoStockUniverseIngestionRequest,
        checkpoint: UniverseCheckpointManifest,
        run_root: Path,
    ) -> FileManifest:
        files = {
            revision.evidence_file.relative_path: revision.evidence_file
            for revision in checkpoint.revisions
        }
        if checkpoint.master_evidence_file is None:
            raise UniverseIngestionError(
                "MASTER_EVIDENCE_MISSING",
                "Cannot publish without stock-master evidence.",
            )
        files[checkpoint.master_evidence_file.relative_path] = checkpoint.master_evidence_file
        payload = {
            "evidence_index_schema_version": "1",
            "run_id": request.run_id,
            "source": SOURCE,
            "source_request_hash": request.source_request_hash(),
            "files": [entry.model_dump(mode="json") for _, entry in sorted(files.items())],
            "revision_count": len(checkpoint.revisions),
        }
        encoded = (
            json.dumps(
                payload,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        )
        path = run_root / "evidence_index.json"
        if path.exists() and path.read_text(encoding="utf-8") != encoded:
            raise UniverseIngestionError(
                "EVIDENCE_INDEX_CHANGED",
                "Universe evidence index differs from verified checkpoints.",
            )
        if not path.exists():
            path.write_text(encoded, encoding="utf-8", newline="\n")
        return build_file_manifest(
            root=self.data_root,
            file_path=path,
            row_count=len(files),
            schema_version="1",
        )

    def _ensure_request_identity(
        self,
        *,
        run_root: Path,
        request: BaoStockUniverseIngestionRequest,
    ) -> None:
        run_root.mkdir(parents=True, exist_ok=True)
        path = run_root / "request.json"
        encoded = request.canonical_json() + "\n"
        if not path.exists():
            path.write_text(encoded, encoding="utf-8", newline="\n")
            return
        original = BaoStockUniverseIngestionRequest.model_validate_json(
            path.read_text(encoding="utf-8")
        )
        original_identity = original.model_dump(exclude={"code_commit"})
        requested_identity = request.model_dump(exclude={"code_commit"})
        if original_identity != requested_identity:
            raise UniverseIngestionError(
                "RUN_REQUEST_CONFLICT",
                "run_id already belongs to another immutable data request.",
            )
        if original.code_commit == request.code_commit:
            return
        history_path = run_root / "resume_requests.jsonl"
        canonical = request.canonical_json()
        existing = (
            set(history_path.read_text(encoding="utf-8").splitlines())
            if history_path.exists()
            else set()
        )
        if canonical in existing:
            return
        with history_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(canonical)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _reuse_published(
        self,
        *,
        request: BaoStockUniverseIngestionRequest,
        manifest_path: Path,
        run_root: Path,
    ) -> BaoStockUniverseIngestionResult:
        manifest = read_manifest(manifest_path)
        if (
            manifest.source != SOURCE
            or manifest.source_request_hash != request.source_request_hash()
            or manifest.code_commit != request.code_commit
            or {dataset.name for dataset in manifest.datasets} != PUBLISHED_UNIVERSE_TABLES
        ):
            raise UniverseIngestionError(
                "PUBLISHED_VERSION_CONFLICT",
                "data_version belongs to another source request or code version.",
            )
        checkpoint = UniverseCheckpointManifest.model_validate_json(
            (run_root / "checkpoint.json").read_text(encoding="utf-8")
        )
        _, _, distinct = _build_frames(
            request=request,
            checkpoint=checkpoint,
            instruments=pd.read_parquet(
                self.data_root / checkpoint.master_instruments_file.relative_path,
                engine="pyarrow",
            ),
        )
        self._set_state(
            run_root=run_root,
            request=request,
            checkpoint=checkpoint,
            state=IngestionState.PUBLISHED,
            published_manifest_path=manifest_path,
        )
        return BaoStockUniverseIngestionResult(
            manifest=manifest,
            manifest_path=manifest_path,
            state_path=run_root / "state.json",
            provider_snapshot_count=len(checkpoint.revisions),
            distinct_composition_count=distinct,
            idempotent_reuse=True,
            parquet_files=tuple(
                self.data_root / entry.relative_path
                for dataset in manifest.datasets
                for entry in dataset.files
            ),
        )

    def _set_state(
        self,
        *,
        run_root: Path,
        request: BaoStockUniverseIngestionRequest,
        checkpoint: UniverseCheckpointManifest,
        state: IngestionState,
        current_component: str | None = None,
        current_query_date: date | None = None,
        published_manifest_path: Path | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        snapshot = UniverseIngestionRunSnapshot(
            run_id=request.run_id,
            data_version=request.data_version,
            source_request_hash=request.source_request_hash(),
            state=state,
            updated_at=self._now(),
            component_revision_counts={
                component: len(_component_revisions(checkpoint, component))
                for component in _component_keys(request.universe)
            },
            current_component=current_component,
            current_query_date=current_query_date,
            published_manifest_path=(
                published_manifest_path.resolve().relative_to(self.data_root).as_posix()
                if published_manifest_path is not None
                else None
            ),
            error_code=error_code,
            error_message=error_message,
        )
        encoded = snapshot.model_dump_json(exclude_none=True) + "\n"
        path = run_root / "state.json"
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(encoded, encoding="utf-8", newline="\n")
        temporary.replace(path)
        with (run_root / "history.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded)

    def _now(self) -> datetime:
        value = self.clock()
        _require_utc(value)
        return value


def _component_keys(universe: str) -> tuple[str, ...]:
    spec = _resolve_spec(universe)
    return spec.component_universes or (universe,)


def _component_revisions(
    checkpoint: UniverseCheckpointManifest,
    component: str,
) -> tuple[UniverseRevisionCheckpoint, ...]:
    return tuple(
        sorted(
            (revision for revision in checkpoint.revisions if revision.component == component),
            key=lambda revision: revision.effective_date,
        )
    )


def _append_revision(
    *,
    checkpoint: UniverseCheckpointManifest,
    revision: UniverseRevisionCheckpoint,
    updated_at: datetime,
) -> UniverseCheckpointManifest:
    spec = _resolve_spec(revision.component)
    minimum_count = minimum_index_member_count(spec.expected_member_count)
    if not minimum_count <= len(revision.members) <= spec.expected_member_count:
        raise UniverseIngestionError(
            "UNEXPECTED_UNIVERSE_SIZE",
            f"{revision.component} expected {minimum_count}..{spec.expected_member_count} members.",
        )
    existing = {(item.component, item.effective_date): item for item in checkpoint.revisions}
    key = (revision.component, revision.effective_date)
    if key in existing:
        if existing[key].members != revision.members:
            raise UniverseIngestionError(
                "REVISION_CONTENT_CONFLICT",
                f"{revision.component}@{revision.effective_date} changed.",
            )
        return checkpoint
    revisions = tuple(
        sorted(
            (*checkpoint.revisions, revision),
            key=lambda item: (item.component, item.effective_date),
        )
    )
    return checkpoint.model_copy(update={"updated_at": updated_at, "revisions": revisions})


def _checkpoint_from_revision(
    *,
    revision: BaoStockUniverseRevision,
    evidence: FileManifest,
) -> UniverseRevisionCheckpoint:
    return UniverseRevisionCheckpoint(
        component=revision.universe,
        query_date=revision.query_date,
        effective_date=revision.effective_date,
        members=revision.members,
        evidence_file=evidence,
    )


def _build_frames(
    *,
    request: BaoStockUniverseIngestionRequest,
    checkpoint: UniverseCheckpointManifest,
    instruments: pd.DataFrame,
) -> tuple[dict[str, pd.DataFrame], int, int]:
    spec = _resolve_spec(request.universe)
    components = _component_keys(request.universe)
    component_revisions = tuple(
        tuple(
            _CompositionRevision(
                effective_date=item.effective_date,
                members=frozenset(item.members),
            )
            for item in _component_revisions(checkpoint, component)
        )
        for component in components
    )
    for component, revisions in zip(components, component_revisions, strict=True):
        _validate_explained_component_shortfalls(
            spec=_resolve_spec(component),
            revisions=revisions,
            instruments=instruments,
        )
    revisions = (
        _combine_component_revisions(
            spec=spec,
            component_revisions=component_revisions,
        )
        if spec.component_universes
        else component_revisions[0]
    )
    compositions = _coalesce_compositions(revisions)
    fetched_at = max(instruments["system_available_at"])
    universes = _build_universe_frame(
        spec=spec,
        start_date=request.start_date,
        end_date=request.end_date,
        data_version=request.data_version,
        fetched_at=fetched_at,
    )
    memberships = _build_membership_frame(
        spec=spec,
        compositions=compositions,
        instruments=instruments,
        start_date=request.start_date,
        end_date=request.end_date,
        data_version=request.data_version,
        fetched_at=fetched_at,
    )
    frames = {
        "instruments": instruments,
        "universes": universes,
        "universe_memberships": memberships,
    }
    UniverseBatchValidator().validate(frames)
    return frames, len(checkpoint.revisions), len(compositions)


def _import_best_legacy_evidence(
    *,
    data_root: Path,
    request: BaoStockUniverseIngestionRequest,
) -> tuple[UniverseRevisionCheckpoint, ...]:
    root = data_root / "raw" / SOURCE / request.run_id
    candidates: list[tuple[int, tuple[UniverseRevisionCheckpoint, ...]]] = []
    for records_path in sorted(root.glob("attempt=*/requests.jsonl")):
        try:
            revisions = _parse_legacy_records(
                data_root=data_root,
                records_path=records_path,
                request=request,
            )
        except (ValueError, UniverseIngestionError):
            continue
        candidates.append((len(revisions), revisions))
    if not candidates:
        return ()
    return max(candidates, key=lambda item: item[0])[1]


def _parse_legacy_records(
    *,
    data_root: Path,
    records_path: Path,
    request: BaoStockUniverseIngestionRequest,
) -> tuple[UniverseRevisionCheckpoint, ...]:
    lines = records_path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return ()
    evidence = build_file_manifest(
        root=data_root,
        file_path=records_path,
        row_count=len(lines),
        schema_version="legacy-requests-v1",
    )
    endpoint_to_component = {
        _resolve_spec(component).endpoint: component
        for component in _component_keys(request.universe)
    }
    revisions: dict[tuple[str, date], UniverseRevisionCheckpoint] = {}
    for line in lines:
        payload = json.loads(line)
        endpoint = str(payload.get("endpoint", ""))
        if endpoint not in endpoint_to_component or payload.get("status") != "SUCCESS":
            continue
        fields = [str(value) for value in payload.get("fields", [])]
        rows = payload.get("rows", [])
        if not rows or any(len(row) != len(fields) for row in rows):
            raise UniverseIngestionError(
                "INVALID_LEGACY_EVIDENCE",
                f"Invalid rows in {records_path}.",
            )
        query_date = date.fromisoformat(str(payload["request_kwargs"]["date"]))
        component = endpoint_to_component[endpoint]
        parsed = _parse_revision_frame(
            raw=pd.DataFrame(rows, columns=fields),
            spec=_resolve_spec(component),
            query_date=query_date,
        )
        checkpoint = UniverseRevisionCheckpoint(
            component=component,
            query_date=query_date,
            effective_date=parsed.effective_date,
            members=tuple(sorted(parsed.members)),
            evidence_file=evidence,
        )
        key = (component, parsed.effective_date)
        if key in revisions and revisions[key].members != checkpoint.members:
            raise UniverseIngestionError(
                "LEGACY_REVISION_CONFLICT",
                f"Conflicting legacy evidence for {component}@{parsed.effective_date}.",
            )
        revisions[key] = checkpoint
    return tuple(sorted(revisions.values(), key=lambda item: (item.component, item.effective_date)))


def _write_checkpoint(path: Path, checkpoint: UniverseCheckpointManifest) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        checkpoint.canonical_json() + "\n",
        encoding="utf-8",
        newline="\n",
    )
    temporary.replace(path)


def _latest_checkpoint_or_fallback(
    *,
    checkpoint_path: Path,
    fallback: UniverseCheckpointManifest,
    request: BaoStockUniverseIngestionRequest,
) -> UniverseCheckpointManifest:
    try:
        observed = UniverseCheckpointManifest.model_validate_json(
            checkpoint_path.read_text(encoding="utf-8")
        )
    except (FileNotFoundError, ValueError):
        return fallback
    if (
        observed.run_id != request.run_id
        or observed.data_version != request.data_version
        or observed.request_hash != request.source_request_hash()
    ):
        return fallback
    return observed


def _write_master_checkpoint(
    *,
    data_root: Path,
    run_root: Path,
    frame: pd.DataFrame,
) -> FileManifest:
    destination = run_root / "master" / "instruments.parquet"
    if destination.exists():
        raise UniverseIngestionError(
            "MASTER_CHECKPOINT_ALREADY_EXISTS",
            f"Unbound master checkpoint exists: {destination}",
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="master-checkpoint-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "instruments.parquet"
        ordered = frame.sort_values(
            list(get_schema("instruments").primary_key),
            kind="stable",
        ).reset_index(drop=True)
        ordered.to_parquet(staged, engine="pyarrow", index=False)
        staged_manifest = build_file_manifest(
            root=data_root,
            file_path=staged,
            row_count=len(ordered),
            schema_version="1",
            min_date=ordered["list_date"].min(),
            max_date=ordered["list_date"].max(),
        )
        staged.replace(destination)
    return staged_manifest.model_copy(
        update={"relative_path": destination.resolve().relative_to(data_root.resolve()).as_posix()}
    )


def _verify_checkpoint_evidence(
    data_root: Path,
    checkpoint: UniverseCheckpointManifest,
) -> None:
    files = {
        revision.evidence_file.relative_path: revision.evidence_file
        for revision in checkpoint.revisions
    }
    if checkpoint.master_evidence_file is not None:
        files[checkpoint.master_evidence_file.relative_path] = checkpoint.master_evidence_file
    for entry in files.values():
        _verify_file(data_root, entry)
    if checkpoint.master_instruments_file is not None:
        _verify_file(data_root, checkpoint.master_instruments_file)


def _verify_file(root: Path, entry: FileManifest) -> None:
    path = root / entry.relative_path
    try:
        actual = build_file_manifest(
            root=root,
            file_path=path,
            row_count=entry.row_count,
            schema_version=entry.schema_version,
            min_date=entry.min_date,
            max_date=entry.max_date,
        )
    except (FileNotFoundError, ValueError) as exc:
        raise UniverseIngestionError(
            "CHECKPOINT_FILE_MISSING",
            f"Cannot verify {entry.relative_path}.",
        ) from exc
    if actual != entry:
        raise UniverseIngestionError(
            "CHECKPOINT_FILE_CHANGED",
            f"Checkpoint file changed: {entry.relative_path}",
        )


def _evidence_run_id(run_id: str, suffix: str) -> str:
    safe_suffix = re.sub(r"[^A-Za-z0-9._-]", "-", suffix)
    return f"{run_id[:80]}.{safe_suffix}"[:128]


def _available_evidence_run_id(*, data_root: Path, run_id: str, suffix: str) -> str:
    base = _evidence_run_id(run_id, suffix)
    raw_root = data_root / "raw" / SOURCE
    if not (raw_root / base).exists():
        return base
    retry = 2
    while True:
        candidate = f"{base[:120]}.a{retry}"
        if not (raw_root / candidate).exists():
            return candidate
        retry += 1


def _fetch_real_revision_subprocess(
    *,
    data_root: Path,
    evidence_run_id: str,
    component: str,
    query_date: date,
    timeout_seconds: int,
) -> UniverseRevisionCheckpoint:
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    process = context.Process(
        target=_revision_worker,
        args=(
            str(data_root),
            evidence_run_id,
            component,
            query_date.isoformat(),
            result_queue,
        ),
    )
    process.start()
    process.join(timeout_seconds)
    if process.is_alive():
        process.terminate()
        process.join(10)
        raise UniverseIngestionError(
            "PROVIDER_TIMEOUT",
            f"{component}@{query_date} exceeded {timeout_seconds} seconds.",
        )
    try:
        payload = result_queue.get(timeout=5)
    except queue.Empty as exc:
        raise UniverseIngestionError(
            "REVISION_WORKER_FAILED",
            f"Revision worker exited with code {process.exitcode} without a result.",
        ) from exc
    finally:
        result_queue.close()
        result_queue.join_thread()
    if not payload["ok"]:
        raise UniverseIngestionError(payload["error_code"], payload["error_message"])
    revision = BaoStockUniverseRevision(
        universe=component,
        query_date=query_date,
        effective_date=date.fromisoformat(payload["effective_date"]),
        members=tuple(payload["members"]),
    )
    return _checkpoint_from_revision(
        revision=revision,
        evidence=FileManifest.model_validate(payload["evidence_file"]),
    )


def _fetch_real_master_subprocess(
    *,
    data_root: Path,
    evidence_run_id: str,
    member_codes: frozenset[str],
    data_version: str,
    system_available_at: datetime,
    timeout_seconds: int,
) -> tuple[pd.DataFrame, FileManifest]:
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    output_path = data_root / "universe_worker_outputs" / evidence_run_id / "instruments.parquet"
    process = context.Process(
        target=_master_worker,
        args=(
            str(data_root),
            evidence_run_id,
            tuple(sorted(member_codes)),
            data_version,
            system_available_at.isoformat(),
            str(output_path),
            result_queue,
        ),
    )
    process.start()
    process.join(timeout_seconds)
    if process.is_alive():
        process.terminate()
        process.join(10)
        raise UniverseIngestionError(
            "PROVIDER_TIMEOUT",
            f"Stock-master request exceeded {timeout_seconds} seconds.",
        )
    try:
        payload = result_queue.get(timeout=5)
    except queue.Empty as exc:
        raise UniverseIngestionError(
            "REVISION_WORKER_FAILED",
            f"Master worker exited with code {process.exitcode} without a result.",
        ) from exc
    finally:
        result_queue.close()
        result_queue.join_thread()
    if not payload["ok"]:
        raise UniverseIngestionError(payload["error_code"], payload["error_message"])
    frame = pd.read_parquet(output_path, engine="pyarrow")
    get_schema("instruments").validate(frame)
    return frame, FileManifest.model_validate(payload["evidence_file"])


def _revision_worker(
    data_root: str,
    evidence_run_id: str,
    component: str,
    query_date: str,
    result_queue: Any,
) -> None:
    started_at = datetime.now(UTC)
    recorder = JsonlEvidenceRecorder(
        data_root=Path(data_root),
        source=SOURCE,
        run_id=evidence_run_id,
        attempt=1,
        started_at=started_at,
    )
    evidence: RawEvidencePublication | None = None
    try:
        revision = BaoStockUniverseSource.from_installed(evidence_sink=recorder).load_revision(
            universe=component,
            query_date=date.fromisoformat(query_date),
        )
        evidence = recorder.finalize(
            status=EvidenceAttemptStatus.SUCCEEDED,
            finished_at=datetime.now(UTC),
        )
        result_queue.put(
            {
                "ok": True,
                "effective_date": revision.effective_date.isoformat(),
                "members": list(revision.members),
                "evidence_file": evidence.manifest_file.model_dump(mode="json"),
            }
        )
    except BaseException as exc:
        if evidence is None:
            with suppress(BaseException):
                recorder.finalize(
                    status=EvidenceAttemptStatus.FAILED,
                    finished_at=datetime.now(UTC),
                    error_code=str(getattr(exc, "code", type(exc).__name__)),
                    error_message=str(exc),
                )
        result_queue.put(
            {
                "ok": False,
                "error_code": str(getattr(exc, "code", type(exc).__name__)),
                "error_message": str(exc),
            }
        )


def _master_worker(
    data_root: str,
    evidence_run_id: str,
    member_codes: tuple[str, ...],
    data_version: str,
    system_available_at: str,
    output_path: str,
    result_queue: Any,
) -> None:
    started_at = datetime.now(UTC)
    recorder = JsonlEvidenceRecorder(
        data_root=Path(data_root),
        source=SOURCE,
        run_id=evidence_run_id,
        attempt=1,
        started_at=started_at,
    )
    evidence: RawEvidencePublication | None = None
    try:
        frame = BaoStockUniverseSource.from_installed(
            evidence_sink=recorder
        ).load_master_instruments(
            member_codes=frozenset(member_codes),
            data_version=data_version,
            system_available_at=datetime.fromisoformat(system_available_at),
        )
        evidence = recorder.finalize(
            status=EvidenceAttemptStatus.SUCCEEDED,
            finished_at=datetime.now(UTC),
        )
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(path, engine="pyarrow", index=False)
        result_queue.put(
            {
                "ok": True,
                "evidence_file": evidence.manifest_file.model_dump(mode="json"),
            }
        )
    except BaseException as exc:
        if evidence is None:
            with suppress(BaseException):
                recorder.finalize(
                    status=EvidenceAttemptStatus.FAILED,
                    finished_at=datetime.now(UTC),
                    error_code=str(getattr(exc, "code", type(exc).__name__)),
                    error_message=str(exc),
                )
        result_queue.put(
            {
                "ok": False,
                "error_code": str(getattr(exc, "code", type(exc).__name__)),
                "error_message": str(exc),
            }
        )


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware UTC.")
    if value.utcoffset() != timedelta(0):
        raise ValueError("Timestamp must use UTC.")
