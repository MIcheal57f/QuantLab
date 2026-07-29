"""Durable chunk-by-symbol BaoStock ingestion for large historical universes."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator

from ashare_quant.data.baostock_source import SOURCE, BaoStockDataSlice
from ashare_quant.data.evidence import (
    EvidenceAttemptStatus,
    JsonlEvidenceRecorder,
    ProviderEvidenceSink,
    RawEvidencePublication,
)
from ashare_quant.data.ingestion import (
    BaoStockIngestionRequest,
    BaoStockIngestionResult,
    BaoStockSliceSource,
    IngestionRunError,
    IngestionState,
    _real_source_factory,
    _require_utc,
)
from ashare_quant.data.manifest import FileManifest, build_file_manifest, read_manifest
from ashare_quant.data.publisher import (
    PUBLISHED_MARKET_TABLES,
    FrameBatchPublicationRequest,
    FrameBatchPublisher,
    FrameDatasetInput,
)
from ashare_quant.data.schema import get_schema

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
class BaoStockChunkedIngestionRequest(BaoStockIngestionRequest):
    """Immutable market request with an operational chunk size."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    chunk_size: PositiveInt = Field(default=50, le=500)


class ChunkCheckpointManifest(BaseModel):
    """Hash-linked normalized files for one completed symbol chunk."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    checkpoint_schema_version: str = "1"
    run_id: str = Field(pattern=_SAFE_ID)
    attempt: int = Field(ge=1)
    chunk_index: PositiveInt
    codes: tuple[str, ...] = Field(min_length=1)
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
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )


class ChunkedIngestionRunSnapshot(BaseModel):
    """Latest durable state for a chunked acquisition run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(pattern=_SAFE_ID)
    data_version: str = Field(pattern=_SAFE_ID)
    source_request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: IngestionState
    attempt: int = Field(ge=0)
    chunk_count: PositiveInt
    completed_chunks: tuple[int, ...] = ()
    updated_at: datetime
    published_manifest_path: str | None = None
    error_code: str | None = None
    error_message: str | None = None

    @field_validator("updated_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        _require_utc(value)
        return value


ChunkSourceFactory = Callable[[ProviderEvidenceSink], BaoStockSliceSource]


class BaoStockChunkedIngestionRunner:
    """Fetch, checkpoint, merge, and publish a large request with chunk recovery."""

    def __init__(
        self,
        *,
        data_root: Path,
        source_factory: ChunkSourceFactory | None = None,
        publisher: FrameBatchPublisher | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.data_root = data_root.resolve()
        self.source_factory = source_factory or _real_source_factory
        self.publisher = publisher or FrameBatchPublisher(data_root=self.data_root)
        self.clock = clock or (lambda: datetime.now(UTC))

    def run(self, request: BaoStockChunkedIngestionRequest) -> BaoStockIngestionResult:
        """Resume completed chunks and publish one immutable five-table version."""

        self.data_root.mkdir(parents=True, exist_ok=True)
        request_hash = request.source_request_hash()
        run_root = self.data_root / "ingestion_runs" / request.run_id
        self._ensure_request_identity(run_root, request)
        manifest_path = self.data_root / "manifests" / f"{request.data_version}.json"
        chunks = _chunks(request.codes, request.chunk_size)
        if manifest_path.exists():
            return self._reuse_published(
                request=request,
                request_hash=request_hash,
                manifest_path=manifest_path,
                run_root=run_root,
                chunk_count=len(chunks),
            )

        attempt_root, attempt = self._select_attempt(run_root, request, len(chunks))
        completed: set[int] = set()
        evidence: dict[int, FileManifest] = {}
        frames_by_chunk: dict[int, dict[str, pd.DataFrame]] = {}
        for index, codes in enumerate(chunks, start=1):
            checkpoint_path = attempt_root / "chunks" / f"chunk={index:04d}" / "manifest.json"
            try:
                if checkpoint_path.exists():
                    frames, checkpoint = self._load_checkpoint(
                        checkpoint_path=checkpoint_path,
                        request=request,
                        request_hash=request_hash,
                        expected_chunk_index=index,
                        expected_codes=codes,
                    )
                else:
                    self._set_state(
                        run_root,
                        request,
                        attempt,
                        IngestionState.FETCHING,
                        len(chunks),
                        completed,
                    )
                    frames, checkpoint = self._fetch_chunk(
                        request=request,
                        request_hash=request_hash,
                        run_root=run_root,
                        attempt=attempt,
                        chunk_index=index,
                        codes=codes,
                    )
            except BaseException as exc:
                self._set_state(
                    run_root,
                    request,
                    attempt,
                    IngestionState.FAILED,
                    len(chunks),
                    completed,
                    error_code=str(getattr(exc, "code", type(exc).__name__)),
                    error_message=str(exc),
                )
                raise
            completed.add(index)
            frames_by_chunk[index] = frames
            evidence[index] = checkpoint.evidence_manifest
            self._set_state(
                run_root,
                request,
                attempt,
                IngestionState.FETCHED,
                len(chunks),
                completed,
            )

        try:
            merged = _merge_chunks(frames_by_chunk)
            _validate_frames(merged)
            evidence_manifest = self._write_evidence_index(
                attempt_root=attempt_root,
                request=request,
                request_hash=request_hash,
                checkpoints={
                    index: attempt_root / "chunks" / f"chunk={index:04d}" / "manifest.json"
                    for index in range(1, len(chunks) + 1)
                },
                evidence=evidence,
            )
            self._set_state(
                run_root,
                request,
                attempt,
                IngestionState.VALIDATED,
                len(chunks),
                completed,
            )
            self._set_state(
                run_root,
                request,
                attempt,
                IngestionState.PUBLISHING,
                len(chunks),
                completed,
            )
            publication = self.publisher.publish(
                FrameBatchPublicationRequest(
                    datasets=tuple(
                        FrameDatasetInput(table_name=name, frame=merged[name])
                        for name in sorted(merged)
                    ),
                    data_version=request.data_version,
                    source=SOURCE,
                    source_request_hash=request_hash,
                    source_evidence_manifest=evidence_manifest,
                    code_commit=request.code_commit,
                    created_at=self._now(),
                )
            )
        except BaseException as exc:
            self._set_state(
                run_root,
                request,
                attempt,
                IngestionState.FAILED,
                len(chunks),
                completed,
                error_code=str(getattr(exc, "code", type(exc).__name__)),
                error_message=str(exc),
            )
            raise

        self._set_state(
            run_root,
            request,
            attempt,
            IngestionState.PUBLISHED,
            len(chunks),
            completed,
            published_manifest_path=publication.manifest_path,
        )
        return BaoStockIngestionResult(
            manifest=publication.manifest,
            manifest_path=publication.manifest_path,
            state_path=run_root / "state.json",
            attempt=attempt,
            idempotent_reuse=False,
            parquet_files=publication.parquet_files,
        )

    def _fetch_chunk(
        self,
        *,
        request: BaoStockChunkedIngestionRequest,
        request_hash: str,
        run_root: Path,
        attempt: int,
        chunk_index: int,
        codes: tuple[str, ...],
    ) -> tuple[dict[str, pd.DataFrame], ChunkCheckpointManifest]:
        chunk_dir = run_root / f"attempt={attempt:04d}" / "chunks" / f"chunk={chunk_index:04d}"
        if chunk_dir.exists():
            raise IngestionRunError(
                "PARTIAL_CHUNK_EXISTS",
                f"Chunk directory exists without a manifest: {chunk_dir}",
            )
        retry = len(list((self.data_root / "raw" / SOURCE).glob(
            f"{request.run_id}.a{attempt}.c{chunk_index}.r*"
        ))) + 1
        evidence_run_id = f"{request.run_id[:90]}.a{attempt}.c{chunk_index}.r{retry}"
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
            source = self.source_factory(recorder)
            data_slice = source.load_slice(
                codes=codes,
                start_date=request.start_date,
                end_date=request.end_date,
                data_version=request.data_version,
                system_available_at=started_at,
            )
            evidence = recorder.finalize(
                status=EvidenceAttemptStatus.SUCCEEDED,
                finished_at=self._now(),
            )
            frames = _slice_frames(data_slice)
            _validate_frames(frames)
        except BaseException as exc:
            if evidence is None:
                recorder.finalize(
                    status=EvidenceAttemptStatus.FAILED,
                    finished_at=self._now(),
                    error_code=str(getattr(exc, "code", type(exc).__name__)),
                    error_message=str(exc),
                )
            raise
        if evidence is None:
            raise IngestionRunError(
                "CHUNK_EVIDENCE_MISSING",
                f"Successful chunk {chunk_index} did not produce evidence.",
            )
        return frames, self._write_checkpoint(
            checkpoint_dir=chunk_dir,
            request=request,
            request_hash=request_hash,
            attempt=attempt,
            chunk_index=chunk_index,
            codes=codes,
            frames=frames,
            evidence=evidence,
        )

    def _write_checkpoint(
        self,
        *,
        checkpoint_dir: Path,
        request: BaoStockChunkedIngestionRequest,
        request_hash: str,
        attempt: int,
        chunk_index: int,
        codes: tuple[str, ...],
        frames: dict[str, pd.DataFrame],
        evidence: RawEvidencePublication,
    ) -> ChunkCheckpointManifest:
        checkpoint_dir.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="chunk-checkpoint-", dir=checkpoint_dir.parent) as temporary:
            temporary_root = Path(temporary)
            for table_name, frame in sorted(frames.items()):
                ordered = frame.sort_values(
                    list(get_schema(table_name).primary_key),
                    kind="stable",
                ).reset_index(drop=True)
                ordered.to_parquet(
                    temporary_root / f"{table_name}.parquet",
                    engine="pyarrow",
                    index=False,
                )
            manifest = ChunkCheckpointManifest(
                run_id=request.run_id,
                attempt=attempt,
                chunk_index=chunk_index,
                codes=codes,
                source_request_hash=request_hash,
                created_at=self._now(),
                evidence_manifest=evidence.manifest_file,
                tables=tuple(
                    _checkpoint_file_manifest(
                        root=self.data_root,
                        staged_path=temporary_root / f"{table_name}.parquet",
                        final_path=checkpoint_dir / f"{table_name}.parquet",
                        table_name=table_name,
                        frame=frames[table_name],
                    )
                    for table_name in sorted(frames)
                ),
            )
            (temporary_root / "manifest.json").write_text(
                manifest.canonical_json() + "\n",
                encoding="utf-8",
                newline="\n",
            )
            temporary_root.rename(checkpoint_dir)
        return manifest

    def _load_checkpoint(
        self,
        *,
        checkpoint_path: Path,
        request: BaoStockChunkedIngestionRequest,
        request_hash: str,
        expected_chunk_index: int,
        expected_codes: tuple[str, ...],
    ) -> tuple[dict[str, pd.DataFrame], ChunkCheckpointManifest]:
        try:
            manifest = ChunkCheckpointManifest.model_validate_json(
                checkpoint_path.read_text(encoding="utf-8")
            )
        except Exception as exc:
            raise IngestionRunError("CHUNK_CHECKPOINT_INVALID", str(exc)) from exc
        if (
            manifest.run_id != request.run_id
            or manifest.attempt <= 0
            or manifest.chunk_index != expected_chunk_index
            or manifest.codes != expected_codes
            or manifest.source_request_hash != request_hash
        ):
            raise IngestionRunError(
                "CHUNK_CHECKPOINT_REQUEST_MISMATCH",
                f"Chunk checkpoint does not match chunk {expected_chunk_index}.",
            )
        frames: dict[str, pd.DataFrame] = {}
        for entry in manifest.tables:
            path = self.data_root / entry.relative_path
            actual = _verify_file_manifest(
                root=self.data_root,
                path=path,
                entry=entry,
            )
            if actual != entry:
                raise IngestionRunError("CHUNK_CHECKPOINT_TAMPERED", f"Changed file: {path}")
            table_name = path.stem
            frames[table_name] = pd.read_parquet(path, engine="pyarrow")
        _verify_file_manifest(
            root=self.data_root,
            path=self.data_root / manifest.evidence_manifest.relative_path,
            entry=manifest.evidence_manifest,
            error_code="CHUNK_EVIDENCE_TAMPERED",
        )
        _validate_frames(frames)
        return frames, manifest

    def _write_evidence_index(
        self,
        *,
        attempt_root: Path,
        request: BaoStockChunkedIngestionRequest,
        request_hash: str,
        checkpoints: dict[int, Path],
        evidence: dict[int, FileManifest],
    ) -> FileManifest:
        path = attempt_root / "evidence_index.json"
        payload = {
            "schema_version": "1",
            "run_id": request.run_id,
            "attempt": int(attempt_root.name.split("=", maxsplit=1)[1]),
            "source": SOURCE,
            "source_request_hash": request_hash,
            "chunks": [
                {
                    "chunk_index": index,
                    "checkpoint_manifest": (
                        checkpoints[index].relative_to(self.data_root).as_posix()
                    ),
                    "evidence_manifest": evidence[index].relative_path,
                    "evidence_sha256": evidence[index].sha256,
                }
                for index in sorted(evidence)
            ],
        }
        encoded = (
            json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n"
        )
        if path.exists() and path.read_text(encoding="utf-8") != encoded:
            raise IngestionRunError(
                "EVIDENCE_INDEX_CHANGED",
                "Chunk evidence index no longer matches completed checkpoints.",
            )
        if not path.exists():
            path.write_text(
                encoded,
                encoding="utf-8",
                newline="\n",
            )
        return build_file_manifest(
            root=self.data_root,
            file_path=path,
            row_count=len(evidence),
            schema_version="1",
        )

    def _reuse_published(
        self,
        *,
        request: BaoStockChunkedIngestionRequest,
        request_hash: str,
        manifest_path: Path,
        run_root: Path,
        chunk_count: int,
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
        state_path = run_root / "state.json"
        attempt = 0
        completed: set[int] = set()
        if state_path.exists():
            state = ChunkedIngestionRunSnapshot.model_validate_json(
                state_path.read_text(encoding="utf-8")
            )
            attempt = state.attempt
            completed = set(state.completed_chunks)
        self._set_state(
            run_root,
            request,
            attempt,
            IngestionState.PUBLISHED,
            chunk_count,
            completed,
            published_manifest_path=manifest_path,
        )
        return BaoStockIngestionResult(
            manifest=manifest,
            manifest_path=manifest_path,
            state_path=state_path,
            attempt=attempt,
            idempotent_reuse=True,
            parquet_files=tuple(
                self.data_root / entry.relative_path
                for dataset in manifest.datasets
                for entry in dataset.files
            ),
        )

    def _ensure_request_identity(
        self,
        run_root: Path,
        request: BaoStockChunkedIngestionRequest,
    ) -> None:
        run_root.mkdir(parents=True, exist_ok=True)
        path = run_root / "request.json"
        canonical = request.canonical_json() + "\n"
        if path.exists() and path.read_text(encoding="utf-8") != canonical:
            raise IngestionRunError("RUN_REQUEST_CONFLICT", "run_id belongs to another request.")
        if not path.exists():
            path.write_text(canonical, encoding="utf-8", newline="\n")

    def _select_attempt(
        self,
        run_root: Path,
        request: BaoStockChunkedIngestionRequest,
        chunk_count: int,
    ) -> tuple[Path, int]:
        attempts = sorted(
            (
                int(path.name.split("=", maxsplit=1)[1]),
                path,
            )
            for path in run_root.glob("attempt=*")
            if path.is_dir() and path.name.split("=", maxsplit=1)[-1].isdigit()
        )
        if attempts:
            attempt, root = attempts[-1]
            return root, attempt
        root = run_root / "attempt=0001"
        root.mkdir(parents=True, exist_ok=True)
        self._set_state(
            run_root,
            request,
            1,
            IngestionState.CREATED,
            chunk_count,
            set(),
        )
        return root, 1

    def _set_state(
        self,
        run_root: Path,
        request: BaoStockChunkedIngestionRequest,
        attempt: int,
        state: IngestionState,
        chunk_count: int,
        completed: set[int],
        *,
        published_manifest_path: Path | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        snapshot = ChunkedIngestionRunSnapshot(
            run_id=request.run_id,
            data_version=request.data_version,
            source_request_hash=request.source_request_hash(),
            state=state,
            attempt=attempt,
            chunk_count=chunk_count,
            completed_chunks=tuple(sorted(completed)),
            updated_at=self._now(),
            published_manifest_path=(
                published_manifest_path.resolve().relative_to(self.data_root).as_posix()
                if published_manifest_path is not None
                else None
            ),
            error_code=error_code,
            error_message=error_message,
        )
        payload = snapshot.model_dump_json(exclude_none=True) + "\n"
        state_path = run_root / "state.json"
        temporary = state_path.with_suffix(".json.tmp")
        temporary.write_text(payload, encoding="utf-8", newline="\n")
        temporary.replace(state_path)
        with (run_root / "history.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)

    def _now(self) -> datetime:
        value = self.clock()
        _require_utc(value)
        return value


def _chunks(codes: tuple[str, ...], chunk_size: int) -> tuple[tuple[str, ...], ...]:
    return tuple(codes[index : index + chunk_size] for index in range(0, len(codes), chunk_size))


def _slice_frames(data_slice: BaoStockDataSlice) -> dict[str, pd.DataFrame]:
    return {
        "adjustment_factors": data_slice.adjustment_factors,
        "bars_daily": data_slice.bars_daily,
        "daily_status": data_slice.daily_status,
        "instruments": data_slice.instruments,
        "trading_calendar": data_slice.trading_calendar,
    }


def _merge_chunks(frames_by_chunk: dict[int, dict[str, pd.DataFrame]]) -> dict[str, pd.DataFrame]:
    merged: dict[str, pd.DataFrame] = {}
    for table_name in sorted(PUBLISHED_MARKET_TABLES):
        frames = [frames_by_chunk[index][table_name] for index in sorted(frames_by_chunk)]
        frame = pd.concat(frames, ignore_index=True)
        key = list(get_schema(table_name).primary_key)
        duplicated = frame.loc[frame.duplicated(key, keep=False)]
        if not duplicated.empty:
            comparison_columns = list(frame.columns)
            if table_name == "trading_calendar":
                comparison_columns = [
                    column
                    for column in comparison_columns
                    if column not in {"market_available_at", "system_available_at"}
                ]
            for _, group in duplicated.groupby(key, sort=False, dropna=False):
                if len(group.loc[:, comparison_columns].drop_duplicates()) != 1:
                    raise IngestionRunError(
                        "CONFLICTING_CHUNK_ROW",
                        f"Chunks contain conflicting {table_name} rows for {key}.",
                    )
            frame = frame.drop_duplicates(key, keep="first")
        merged[table_name] = frame.sort_values(key, kind="stable").reset_index(drop=True)
    return merged


def _validate_frames(frames: dict[str, pd.DataFrame]) -> None:
    if set(frames) != PUBLISHED_MARKET_TABLES:
        raise IngestionRunError(
            "INVALID_CHUNK_TABLE_SET",
            "Chunk must contain exactly five tables.",
        )
    for name, frame in frames.items():
        get_schema(name).validate(frame)
    from ashare_quant.data.cross_table import CORE_MARKET_TABLES, MarketDataBatchValidator

    MarketDataBatchValidator().validate({name: frames[name] for name in CORE_MARKET_TABLES})


def _checkpoint_file_manifest(
    *,
    root: Path,
    staged_path: Path,
    final_path: Path,
    table_name: str,
    frame: pd.DataFrame,
) -> FileManifest:
    date_column = {
        "instruments": "list_date",
        "trading_calendar": "calendar_date",
        "bars_daily": "trading_date",
        "daily_status": "trading_date",
        "adjustment_factors": "effective_date",
    }[table_name]
    staged = build_file_manifest(
        root=root,
        file_path=staged_path,
        row_count=len(frame),
        schema_version="1",
        min_date=frame[date_column].min(),
        max_date=frame[date_column].max(),
    )
    return staged.model_copy(
        update={"relative_path": final_path.resolve().relative_to(root.resolve()).as_posix()}
    )


def _verify_file_manifest(
    *,
    root: Path,
    path: Path,
    entry: FileManifest,
    error_code: str = "CHUNK_CHECKPOINT_TAMPERED",
) -> FileManifest:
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
        raise IngestionRunError(error_code, f"Cannot verify file: {path}") from exc
    if actual != entry:
        raise IngestionRunError(error_code, f"Changed file: {path}")
    return actual
