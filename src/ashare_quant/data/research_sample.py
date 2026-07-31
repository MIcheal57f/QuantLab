"""Deterministic research-sample selection and immutable parent-version binding."""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Self

import pandas as pd
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    field_validator,
    model_validator,
)

from ashare_quant.data.manifest import (
    DataVersionManifest,
    FileManifest,
    ValidationStatus,
    build_file_manifest,
    read_manifest,
)
from ashare_quant.data.publisher import PUBLISHED_MARKET_TABLES, PUBLISHED_UNIVERSE_TABLES
from ashare_quant.data.schema import get_schema
from ashare_quant.data.universe import UniverseBatchValidator, UniverseRepository

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_SELECTION_METHOD = "sha256_seeded_rank_v1"
_HISTORICAL_SELECTION_METHOD = "point_in_time_membership_union_v1"
_SELECTED_COLUMNS = (
    "selection_rank",
    "selection_hash",
    "universe_id",
    "selection_date",
    "universe_data_version",
    "listing_id",
    "symbol",
    "source_symbol",
    "exchange",
    "list_date",
    "delist_date",
)
_HISTORICAL_SELECTED_COLUMNS = (
    "history_rank",
    "universe_id",
    "membership_start",
    "membership_end",
    "membership_interval_count",
    "universe_data_version",
    "listing_id",
    "symbol",
    "source_symbol",
    "exchange",
    "list_date",
    "delist_date",
)


class ResearchSampleError(RuntimeError):
    """Stable error raised when a research sample cannot be trusted."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class ResearchSampleRequest(BaseModel):
    """All choices that define one reproducible development sample."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sample_id: str = Field(pattern=_SAFE_ID)
    universe_id: str = Field(pattern=r"^[A-Z0-9][A-Z0-9._-]{2,31}$")
    universe_data_version: str = Field(pattern=_SAFE_ID)
    market_data_version: str = Field(pattern=_SAFE_ID)
    selection_date: date
    warmup_start: date
    analysis_end: date
    sample_size: PositiveInt
    selection_seed: str = Field(min_length=1, max_length=128)
    minimum_open_days: PositiveInt = 40
    minimum_history_bars: PositiveInt = 21
    minimum_future_bars: PositiveInt = 5
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @field_validator("selection_seed")
    @classmethod
    def normalize_seed(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("selection_seed cannot be blank.")
        return normalized

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.selection_date < self.warmup_start:
            raise ValueError("selection_date cannot precede warmup_start.")
        if self.analysis_end <= self.selection_date:
            raise ValueError("analysis_end must follow selection_date.")
        return self

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class ParentDataVersionReference(BaseModel):
    """Portable identity of one verified parent data version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: str = Field(pattern=r"^(UNIVERSE|MARKET)$")
    data_version: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source: str = Field(min_length=1, max_length=128)
    source_request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")
    datasets: tuple[str, ...] = Field(min_length=1)


class ResearchSampleMetrics(BaseModel):
    """Coverage facts proven before the sample is published."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    selected_instruments: PositiveInt
    market_instruments: PositiveInt
    open_trading_days: PositiveInt
    history_open_days: PositiveInt
    future_open_days: PositiveInt
    minimum_observed_history_bars: PositiveInt
    minimum_observed_future_bars: PositiveInt
    complete_status_rows: PositiveInt


class ResearchSampleManifest(BaseModel):
    """Immutable binding between selection rules, Universe, and market data."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sample_schema_version: str = "1"
    created_at: datetime
    selection_method: str = _SELECTION_METHOD
    request: ResearchSampleRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    universe_version: ParentDataVersionReference
    market_version: ParentDataVersionReference
    selected_instruments_file: FileManifest
    validation_report_file: FileManifest
    metrics: ResearchSampleMetrics

    @field_validator("created_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        _require_utc(value)
        return value

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
        if self.universe_version.role != "UNIVERSE":
            raise ValueError("universe_version must use the UNIVERSE role.")
        if self.market_version.role != "MARKET":
            raise ValueError("market_version must use the MARKET role.")
        return self

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class HistoricalResearchSampleRequest(BaseModel):
    """Bind every listing that belonged to an index during a bounded history."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sample_id: str = Field(pattern=_SAFE_ID)
    universe_id: str = Field(pattern=r"^[A-Z0-9][A-Z0-9._-]{2,31}$")
    universe_data_version: str = Field(pattern=_SAFE_ID)
    market_data_version: str = Field(pattern=_SAFE_ID)
    membership_start: date
    warmup_start: date
    analysis_end: date
    minimum_open_days: PositiveInt = 250
    minimum_warmup_open_days: PositiveInt = 21
    minimum_member_count: PositiveInt = 1
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.warmup_start >= self.membership_start:
            raise ValueError("warmup_start must precede membership_start.")
        if self.analysis_end < self.membership_start:
            raise ValueError("analysis_end cannot precede membership_start.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class HistoricalResearchSampleMetrics(BaseModel):
    """Coverage evidence for a dynamic point-in-time research universe."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    selected_instruments: PositiveInt
    market_instruments: PositiveInt
    membership_intervals: PositiveInt
    expected_members_per_date: PositiveInt
    minimum_members_per_date: PositiveInt | None = None
    maximum_members_per_date: PositiveInt | None = None
    underfilled_open_days: NonNegativeInt = 0
    open_trading_days: PositiveInt
    warmup_open_days: PositiveInt
    analysis_open_days: PositiveInt
    complete_status_rows: PositiveInt
    membership_start: date
    membership_end: date


class HistoricalResearchSampleManifest(BaseModel):
    """Version 2 sample manifest for all historical members, without survivor selection."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sample_schema_version: Literal["2"] = "2"
    created_at: datetime
    selection_method: Literal["point_in_time_membership_union_v1"] = _HISTORICAL_SELECTION_METHOD
    request: HistoricalResearchSampleRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    universe_version: ParentDataVersionReference
    market_version: ParentDataVersionReference
    selected_instruments_file: FileManifest
    validation_report_file: FileManifest
    metrics: HistoricalResearchSampleMetrics

    @field_validator("created_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        _require_utc(value)
        return value

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
        if self.universe_version.role != "UNIVERSE":
            raise ValueError("universe_version must use the UNIVERSE role.")
        if self.market_version.role != "MARKET":
            raise ValueError("market_version must use the MARKET role.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


ResearchSampleManifestLike = ResearchSampleManifest | HistoricalResearchSampleManifest


@dataclass(frozen=True, slots=True)
class ResearchSampleResult:
    """Published sample metadata and whether an existing binding was reused."""

    manifest: ResearchSampleManifest
    manifest_path: Path
    selected_instruments_path: Path
    validation_report_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class HistoricalResearchSampleResult:
    manifest: HistoricalResearchSampleManifest
    manifest_path: Path
    selected_instruments_path: Path
    validation_report_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class LoadedDataVersion:
    """One verified immutable data version and its normalized frames."""

    manifest: DataVersionManifest
    reference: ParentDataVersionReference
    frames: dict[str, pd.DataFrame]


@dataclass(frozen=True, slots=True)
class BoundResearchSample:
    """A verified M1J sample plus both parent data versions."""

    manifest: ResearchSampleManifestLike
    manifest_path: Path
    selected_instruments: pd.DataFrame
    universe_version: LoadedDataVersion
    market_version: LoadedDataVersion


class ResearchSampleBuilder:
    """Select a stable sample, validate market coverage, and bind both versions."""

    def __init__(
        self,
        *,
        universe_data_root: Path,
        market_data_root: Path,
        output_root: Path,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.universe_data_root = universe_data_root.resolve()
        self.market_data_root = market_data_root.resolve()
        self.output_root = output_root.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def select(self, request: ResearchSampleRequest) -> pd.DataFrame:
        """Return the exact deterministic member sample without fetching market data."""

        universe = load_verified_data_version(
            data_root=self.universe_data_root,
            data_version=request.universe_data_version,
            role="UNIVERSE",
            required_tables=PUBLISHED_UNIVERSE_TABLES,
        )
        return _select_members(request=request, frames=universe.frames)

    def build(self, request: ResearchSampleRequest) -> ResearchSampleResult:
        """Verify both parent versions and create the binding manifest once."""

        universe = load_verified_data_version(
            data_root=self.universe_data_root,
            data_version=request.universe_data_version,
            role="UNIVERSE",
            required_tables=PUBLISHED_UNIVERSE_TABLES,
        )
        selected = _select_members(request=request, frames=universe.frames)
        market = load_verified_data_version(
            data_root=self.market_data_root,
            data_version=request.market_data_version,
            role="MARKET",
            required_tables=PUBLISHED_MARKET_TABLES,
        )
        metrics = _validate_market_coverage(
            request=request,
            selected=selected,
            market_frames=market.frames,
        )

        sample_dir = self.output_root / "research_samples" / request.sample_id
        manifest_path = sample_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                manifest_path=manifest_path,
                request=request,
                universe_reference=universe.reference,
                market_reference=market.reference,
            )
        if sample_dir.exists():
            raise ResearchSampleError(
                "PARTIAL_SAMPLE_EXISTS",
                f"Sample directory exists without a manifest: {sample_dir}",
            )

        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="research-sample-", dir=staging_root) as temporary:
            staged_sample = Path(temporary) / request.sample_id
            staged_sample.mkdir()
            selected_path = staged_sample / "selected_instruments.parquet"
            report_path = staged_sample / "validation_report.json"
            selected.to_parquet(selected_path, engine="pyarrow", index=False)
            _validate_selected_file(selected_path, selected)
            report_path.write_text(
                _validation_report_json(
                    request=request,
                    universe_reference=universe.reference,
                    market_reference=market.reference,
                    metrics=metrics,
                )
                + "\n",
                encoding="utf-8",
                newline="\n",
            )
            sample_dir.parent.mkdir(parents=True, exist_ok=True)
            staged_sample.replace(sample_dir)

        selected_path = sample_dir / "selected_instruments.parquet"
        report_path = sample_dir / "validation_report.json"
        selected_file = build_file_manifest(
            root=self.output_root,
            file_path=selected_path,
            row_count=len(selected),
            schema_version="1",
            min_date=request.selection_date,
            max_date=request.selection_date,
        )
        report_file = build_file_manifest(
            root=self.output_root,
            file_path=report_path,
            row_count=1,
            schema_version="1",
        )
        manifest = ResearchSampleManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            universe_version=universe.reference,
            market_version=market.reference,
            selected_instruments_file=selected_file,
            validation_report_file=report_file,
            metrics=metrics,
        )
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return ResearchSampleResult(
            manifest=manifest,
            manifest_path=manifest_path,
            selected_instruments_path=selected_path,
            validation_report_path=report_path,
            idempotent_reuse=False,
        )

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: ResearchSampleRequest,
        universe_reference: ParentDataVersionReference,
        market_reference: ParentDataVersionReference,
    ) -> ResearchSampleResult:
        manifest = read_research_sample_manifest(manifest_path)
        if (
            manifest.request != request
            or manifest.universe_version != universe_reference
            or manifest.market_version != market_reference
        ):
            raise ResearchSampleError(
                "SAMPLE_ID_CONFLICT",
                "sample_id already belongs to different choices or parent data versions.",
            )
        _verify_file_entry(self.output_root, manifest.selected_instruments_file)
        _verify_file_entry(self.output_root, manifest.validation_report_file)
        selected_path = self.output_root / manifest.selected_instruments_file.relative_path
        selected = pd.read_parquet(selected_path, engine="pyarrow")
        _validate_selected_frame(selected, expected_count=request.sample_size)
        return ResearchSampleResult(
            manifest=manifest,
            manifest_path=manifest_path,
            selected_instruments_path=selected_path,
            validation_report_path=self.output_root / manifest.validation_report_file.relative_path,
            idempotent_reuse=True,
        )


class HistoricalResearchSampleBuilder:
    """Bind the union of every point-in-time member during a historical period."""

    def __init__(
        self,
        *,
        universe_data_root: Path,
        market_data_root: Path,
        output_root: Path,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.universe_data_root = universe_data_root.resolve()
        self.market_data_root = market_data_root.resolve()
        self.output_root = output_root.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def select(self, request: HistoricalResearchSampleRequest) -> pd.DataFrame:
        universe = load_verified_data_version(
            data_root=self.universe_data_root,
            data_version=request.universe_data_version,
            role="UNIVERSE",
            required_tables=PUBLISHED_UNIVERSE_TABLES,
        )
        return _select_historical_members(request=request, frames=universe.frames)

    def build(
        self,
        request: HistoricalResearchSampleRequest,
    ) -> HistoricalResearchSampleResult:
        universe = load_verified_data_version(
            data_root=self.universe_data_root,
            data_version=request.universe_data_version,
            role="UNIVERSE",
            required_tables=PUBLISHED_UNIVERSE_TABLES,
        )
        selected = _select_historical_members(request=request, frames=universe.frames)
        market = load_verified_data_version(
            data_root=self.market_data_root,
            data_version=request.market_data_version,
            role="MARKET",
            required_tables=PUBLISHED_MARKET_TABLES,
        )
        metrics = _validate_historical_market_coverage(
            request=request,
            selected=selected,
            universe_frames=universe.frames,
            market_frames=market.frames,
        )
        sample_dir = self.output_root / "research_samples" / request.sample_id
        manifest_path = sample_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                manifest_path=manifest_path,
                request=request,
                universe_reference=universe.reference,
                market_reference=market.reference,
            )
        if sample_dir.exists():
            raise ResearchSampleError(
                "PARTIAL_SAMPLE_EXISTS",
                f"Sample directory exists without a manifest: {sample_dir}",
            )

        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(
            prefix="historical-research-sample-",
            dir=staging_root,
        ) as temporary:
            staged_sample = Path(temporary) / request.sample_id
            staged_sample.mkdir()
            selected_path = staged_sample / "selected_instruments.parquet"
            report_path = staged_sample / "validation_report.json"
            selected.to_parquet(selected_path, engine="pyarrow", index=False)
            _validate_historical_selected_file(selected_path, selected)
            report_path.write_text(
                _historical_validation_report_json(
                    request=request,
                    universe_reference=universe.reference,
                    market_reference=market.reference,
                    metrics=metrics,
                )
                + "\n",
                encoding="utf-8",
                newline="\n",
            )
            sample_dir.parent.mkdir(parents=True, exist_ok=True)
            staged_sample.replace(sample_dir)

        selected_path = sample_dir / "selected_instruments.parquet"
        report_path = sample_dir / "validation_report.json"
        manifest = HistoricalResearchSampleManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            universe_version=universe.reference,
            market_version=market.reference,
            selected_instruments_file=build_file_manifest(
                root=self.output_root,
                file_path=selected_path,
                row_count=len(selected),
                schema_version="2",
                min_date=request.membership_start,
                max_date=request.analysis_end,
            ),
            validation_report_file=build_file_manifest(
                root=self.output_root,
                file_path=report_path,
                row_count=1,
                schema_version="2",
            ),
            metrics=metrics,
        )
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return HistoricalResearchSampleResult(
            manifest=manifest,
            manifest_path=manifest_path,
            selected_instruments_path=selected_path,
            validation_report_path=report_path,
            idempotent_reuse=False,
        )

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: HistoricalResearchSampleRequest,
        universe_reference: ParentDataVersionReference,
        market_reference: ParentDataVersionReference,
    ) -> HistoricalResearchSampleResult:
        manifest = read_research_sample_manifest(manifest_path)
        if not isinstance(manifest, HistoricalResearchSampleManifest) or (
            manifest.request != request
            or manifest.universe_version != universe_reference
            or manifest.market_version != market_reference
        ):
            raise ResearchSampleError(
                "SAMPLE_ID_CONFLICT",
                "sample_id already belongs to different choices or parent data versions.",
            )
        _verify_file_entry(self.output_root, manifest.selected_instruments_file)
        _verify_file_entry(self.output_root, manifest.validation_report_file)
        selected_path = self.output_root / manifest.selected_instruments_file.relative_path
        selected = pd.read_parquet(selected_path, engine="pyarrow")
        _validate_historical_selected_frame(
            selected,
            expected_count=manifest.metrics.selected_instruments,
        )
        return HistoricalResearchSampleResult(
            manifest=manifest,
            manifest_path=manifest_path,
            selected_instruments_path=selected_path,
            validation_report_path=self.output_root / manifest.validation_report_file.relative_path,
            idempotent_reuse=True,
        )


def read_research_sample_manifest(source: Path) -> ResearchSampleManifestLike:
    """Load a strict research-sample manifest."""

    payload = json.loads(source.read_text(encoding="utf-8"))
    version = str(payload.get("sample_schema_version", "1"))
    if version == "1":
        return ResearchSampleManifest.model_validate(payload)
    if version == "2":
        return HistoricalResearchSampleManifest.model_validate(payload)
    raise ResearchSampleError(
        "UNSUPPORTED_SAMPLE_SCHEMA_VERSION",
        f"Unsupported research sample schema version: {version}",
    )


def load_bound_research_sample(
    *,
    sample_root: Path,
    sample_id: str,
    universe_data_root: Path,
    market_data_root: Path,
) -> BoundResearchSample:
    """Verify a sample manifest, its files, and both immutable parent versions."""

    if not re.fullmatch(_SAFE_ID, sample_id):
        raise ResearchSampleError("INVALID_SAMPLE_ID", f"Unsafe sample_id: {sample_id}")
    resolved_sample_root = sample_root.resolve()
    manifest_path = resolved_sample_root / "research_samples" / sample_id / "manifest.json"
    if not manifest_path.is_file():
        raise ResearchSampleError(
            "SAMPLE_MANIFEST_NOT_FOUND",
            f"Research sample manifest does not exist: {manifest_path}",
        )
    manifest = read_research_sample_manifest(manifest_path)
    if manifest.request.sample_id != sample_id:
        raise ResearchSampleError(
            "SAMPLE_ID_MISMATCH",
            f"Manifest contains {manifest.request.sample_id}, expected {sample_id}.",
        )
    _verify_file_entry(resolved_sample_root, manifest.selected_instruments_file)
    _verify_file_entry(resolved_sample_root, manifest.validation_report_file)
    selected_path = resolved_sample_root / manifest.selected_instruments_file.relative_path
    selected = pd.read_parquet(selected_path, engine="pyarrow")
    if isinstance(manifest, HistoricalResearchSampleManifest):
        _validate_historical_selected_frame(
            selected,
            expected_count=manifest.metrics.selected_instruments,
        )
    else:
        _validate_selected_frame(selected, expected_count=manifest.request.sample_size)

    universe = load_verified_data_version(
        data_root=universe_data_root.resolve(),
        data_version=manifest.request.universe_data_version,
        role="UNIVERSE",
        required_tables=PUBLISHED_UNIVERSE_TABLES,
    )
    market = load_verified_data_version(
        data_root=market_data_root.resolve(),
        data_version=manifest.request.market_data_version,
        role="MARKET",
        required_tables=PUBLISHED_MARKET_TABLES,
    )
    if universe.reference != manifest.universe_version:
        raise ResearchSampleError(
            "UNIVERSE_PARENT_CHANGED",
            "Verified Universe version no longer matches the sample binding.",
        )
    if market.reference != manifest.market_version:
        raise ResearchSampleError(
            "MARKET_PARENT_CHANGED",
            "Verified market version no longer matches the sample binding.",
        )
    return BoundResearchSample(
        manifest=manifest,
        manifest_path=manifest_path,
        selected_instruments=selected,
        universe_version=universe,
        market_version=market,
    )


def load_verified_data_version(
    *,
    data_root: Path,
    data_version: str,
    role: str,
    required_tables: frozenset[str],
) -> LoadedDataVersion:
    manifest_path = data_root / "manifests" / f"{data_version}.json"
    if not manifest_path.is_file():
        raise ResearchSampleError(
            "PARENT_MANIFEST_NOT_FOUND",
            f"{role} manifest does not exist: {manifest_path}",
        )
    manifest = read_manifest(manifest_path)
    if manifest.data_version != data_version:
        raise ResearchSampleError(
            "PARENT_VERSION_MISMATCH",
            f"{role} manifest contains {manifest.data_version}, expected {data_version}.",
        )
    if manifest.validation_status is not ValidationStatus.PASSED:
        raise ResearchSampleError(
            "PARENT_NOT_VALIDATED",
            f"{role} version did not pass its publication gate.",
        )
    dataset_names = frozenset(dataset.name for dataset in manifest.datasets)
    if dataset_names != required_tables:
        raise ResearchSampleError(
            "PARENT_TABLE_SET_MISMATCH",
            f"{role} version contains {sorted(dataset_names)}, expected {sorted(required_tables)}.",
        )
    if manifest.source_evidence_manifest is not None:
        _verify_file_entry(data_root, manifest.source_evidence_manifest)

    frames: dict[str, pd.DataFrame] = {}
    for dataset in manifest.datasets:
        parts: list[pd.DataFrame] = []
        for entry in dataset.files:
            _verify_file_entry(data_root, entry)
            parts.append(pd.read_parquet(data_root / entry.relative_path, engine="pyarrow"))
        frame = pd.concat(parts, ignore_index=True) if len(parts) > 1 else parts[0]
        get_schema(dataset.name).validate(frame)
        frames[dataset.name] = frame

    reference = ParentDataVersionReference(
        role=role,
        data_version=manifest.data_version,
        manifest_sha256=_sha256_file(manifest_path),
        manifest_content_hash=manifest.content_hash(),
        source=manifest.source,
        source_request_hash=manifest.source_request_hash,
        code_commit=manifest.code_commit,
        datasets=tuple(sorted(dataset_names)),
    )
    return LoadedDataVersion(manifest=manifest, reference=reference, frames=frames)


def _select_historical_members(
    *,
    request: HistoricalResearchSampleRequest,
    frames: dict[str, pd.DataFrame],
) -> pd.DataFrame:
    UniverseBatchValidator().validate(
        {
            "instruments": frames["instruments"],
            "universes": frames["universes"],
            "universe_memberships": frames["universe_memberships"],
        }
    )
    definitions = frames["universes"].loc[
        (frames["universes"]["universe_id"] == request.universe_id)
        & (frames["universes"]["data_version"] == request.universe_data_version)
    ]
    if len(definitions) != 1:
        raise ResearchSampleError(
            "HISTORICAL_UNIVERSE_NOT_FOUND",
            f"Expected one {request.universe_id} definition, observed {len(definitions)}.",
        )
    definition = definitions.iloc[0]
    if (
        request.membership_start < definition["coverage_start"]
        or request.analysis_end > definition["coverage_end"]
    ):
        raise ResearchSampleError(
            "HISTORICAL_RANGE_OUTSIDE_UNIVERSE_COVERAGE",
            "Historical sample range exceeds the bound Universe coverage.",
        )
    expected_count = int(definition["expected_member_count"])
    if expected_count < request.minimum_member_count:
        raise ResearchSampleError(
            "HISTORICAL_UNIVERSE_TOO_SMALL",
            f"Expected at least {request.minimum_member_count} daily members, "
            f"observed {expected_count}.",
        )
    memberships = (
        frames["universe_memberships"]
        .loc[
            (frames["universe_memberships"]["universe_id"] == request.universe_id)
            & (frames["universe_memberships"]["effective_to"] >= request.membership_start)
            & (frames["universe_memberships"]["effective_from"] <= request.analysis_end)
        ]
        .copy()
    )
    if memberships.empty:
        raise ResearchSampleError(
            "EMPTY_HISTORICAL_MEMBERSHIP",
            "No point-in-time memberships overlap the requested history.",
        )
    membership_summary = (
        memberships.groupby("listing_id", sort=False)
        .agg(
            membership_start=("effective_from", "min"),
            membership_end=("effective_to", "max"),
            membership_interval_count=("listing_id", "size"),
        )
        .reset_index()
    )
    membership_summary["membership_start"] = membership_summary["membership_start"].map(
        lambda value: max(value, request.membership_start)
    )
    membership_summary["membership_end"] = membership_summary["membership_end"].map(
        lambda value: min(value, request.analysis_end)
    )
    instruments = frames["instruments"].loc[
        :,
        [
            "listing_id",
            "symbol",
            "source_symbol",
            "exchange",
            "list_date",
            "delist_date",
        ],
    ]
    try:
        selected = membership_summary.merge(
            instruments,
            how="left",
            on="listing_id",
            validate="one_to_one",
        )
    except pd.errors.MergeError as exc:
        raise ResearchSampleError("DUPLICATE_HISTORICAL_INSTRUMENT", str(exc)) from exc
    if selected[["symbol", "source_symbol", "exchange", "list_date"]].isna().any().any():
        raise ResearchSampleError(
            "HISTORICAL_MEMBER_WITHOUT_INSTRUMENT",
            "Every historical membership must resolve to one instrument identity.",
        )
    selected = selected.sort_values("listing_id", kind="stable").reset_index(drop=True)
    selected.insert(0, "history_rank", range(1, len(selected) + 1))
    selected["universe_id"] = request.universe_id
    selected["universe_data_version"] = request.universe_data_version
    selected = selected.loc[:, _HISTORICAL_SELECTED_COLUMNS]
    _validate_historical_selected_frame(selected, expected_count=len(selected))
    return selected


def _validate_historical_market_coverage(
    *,
    request: HistoricalResearchSampleRequest,
    selected: pd.DataFrame,
    universe_frames: dict[str, pd.DataFrame],
    market_frames: dict[str, pd.DataFrame],
) -> HistoricalResearchSampleMetrics:
    instruments = market_frames["instruments"]
    calendar = market_frames["trading_calendar"]
    status = market_frames["daily_status"]
    selected_ids = set(selected["listing_id"])
    market_ids = set(instruments["listing_id"])
    if market_ids != selected_ids:
        missing = sorted(selected_ids - market_ids)
        extra = sorted(market_ids - selected_ids)
        raise ResearchSampleError(
            "MARKET_SAMPLE_MISMATCH",
            f"Market instruments differ from historical members; "
            f"missing={missing[:5]}, extra={extra[:5]}.",
        )
    selected_symbols = selected.set_index("listing_id")["source_symbol"].to_dict()
    market_symbols = instruments.set_index("listing_id")["source_symbol"].to_dict()
    if market_symbols != selected_symbols:
        raise ResearchSampleError(
            "MARKET_SYMBOL_MISMATCH",
            "Market and Universe versions disagree on historical source symbols.",
        )

    exchanges = sorted(set(selected["exchange"]))
    bounded_calendar = calendar.loc[
        calendar["exchange"].isin(exchanges)
        & calendar["calendar_date"].between(request.warmup_start, request.analysis_end)
    ]
    pivot = bounded_calendar.pivot(
        index="calendar_date",
        columns="exchange",
        values="is_open",
    ).reindex(columns=exchanges)
    open_dates = [
        trading_date
        for trading_date, row in pivot.iterrows()
        if row.notna().all() and bool(row.all())
    ]
    warmup_dates = [day for day in open_dates if day < request.membership_start]
    analysis_dates = [day for day in open_dates if day >= request.membership_start]
    if len(open_dates) < request.minimum_open_days:
        raise ResearchSampleError(
            "INSUFFICIENT_OPEN_DAYS",
            f"Observed {len(open_dates)} common open days, required {request.minimum_open_days}.",
        )
    if len(warmup_dates) < request.minimum_warmup_open_days:
        raise ResearchSampleError(
            "INSUFFICIENT_WARMUP_DAYS",
            f"Observed {len(warmup_dates)} warmup days, "
            f"required {request.minimum_warmup_open_days}.",
        )

    definitions = universe_frames["universes"].loc[
        universe_frames["universes"]["universe_id"] == request.universe_id
    ]
    expected_members = int(definitions.iloc[0]["expected_member_count"])
    memberships = universe_frames["universe_memberships"].loc[
        (universe_frames["universe_memberships"]["universe_id"] == request.universe_id)
        & (universe_frames["universe_memberships"]["effective_to"] >= request.membership_start)
        & (universe_frames["universe_memberships"]["effective_from"] <= request.analysis_end)
    ]
    events: dict[date, int] = {}
    for row in memberships.itertuples(index=False):
        interval_start = max(row.effective_from, request.membership_start)
        interval_end = min(row.effective_to, request.analysis_end)
        events[interval_start] = events.get(interval_start, 0) + 1
        if interval_end < request.analysis_end:
            next_date = interval_end + timedelta(days=1)
            events[next_date] = events.get(next_date, 0) - 1
    active = 0
    boundaries = iter(sorted(events.items()))
    boundary = next(boundaries, None)
    invalid_counts: list[tuple[date, int]] = []
    daily_member_counts: list[int] = []
    for trading_date in analysis_dates:
        while boundary is not None and boundary[0] <= trading_date:
            active += boundary[1]
            boundary = next(boundaries, None)
        daily_member_counts.append(active)
        if not request.minimum_member_count <= active <= expected_members:
            invalid_counts.append((trading_date, active))
    if invalid_counts:
        raise ResearchSampleError(
            "HISTORICAL_MEMBER_COUNT_MISMATCH",
            f"Expected {request.minimum_member_count}..{expected_members} members on each "
            "analysis date; "
            f"observed {invalid_counts[:5]}.",
        )

    instrument_index = instruments.set_index("listing_id")
    open_dates = sorted(open_dates)
    bounded_status = status.loc[
        status["listing_id"].isin(selected_ids) & status["trading_date"].isin(open_dates)
    ]
    observed_counts = bounded_status.groupby("listing_id", sort=False).size().to_dict()
    expected_status_rows = 0
    missing_status: list[tuple[str, date]] = []
    for listing_id in selected_ids:
        row = instrument_index.loc[listing_id]
        start_index = bisect_left(open_dates, row["list_date"])
        end_index = (
            len(open_dates)
            if pd.isna(row["delist_date"])
            else bisect_right(open_dates, row["delist_date"])
        )
        expected_dates = open_dates[start_index:end_index]
        expected_status_rows += len(expected_dates)
        if observed_counts.get(listing_id, 0) != len(expected_dates):
            observed_dates = set(
                bounded_status.loc[
                    bounded_status["listing_id"] == listing_id,
                    "trading_date",
                ]
            )
            missing_status.extend(
                (listing_id, trading_date)
                for trading_date in expected_dates
                if trading_date not in observed_dates
            )
            missing_status = missing_status[:5]
    if missing_status:
        raise ResearchSampleError(
            "INCOMPLETE_DAILY_STATUS",
            f"Missing historical status rows such as {missing_status}.",
        )
    return HistoricalResearchSampleMetrics(
        selected_instruments=len(selected_ids),
        market_instruments=len(market_ids),
        membership_intervals=len(memberships),
        expected_members_per_date=expected_members,
        minimum_members_per_date=min(daily_member_counts),
        maximum_members_per_date=max(daily_member_counts),
        underfilled_open_days=sum(count < expected_members for count in daily_member_counts),
        open_trading_days=len(open_dates),
        warmup_open_days=len(warmup_dates),
        analysis_open_days=len(analysis_dates),
        complete_status_rows=expected_status_rows,
        membership_start=request.membership_start,
        membership_end=request.analysis_end,
    )


def _select_members(
    *,
    request: ResearchSampleRequest,
    frames: dict[str, pd.DataFrame],
) -> pd.DataFrame:
    repository = UniverseRepository(
        instruments=frames["instruments"],
        universes=frames["universes"],
        memberships=frames["universe_memberships"],
    )
    selection_as_of = datetime.combine(request.selection_date, time.max, tzinfo=UTC)
    members = repository.members(
        universe_id=request.universe_id,
        on_date=request.selection_date,
        data_version=request.universe_data_version,
        as_of=selection_as_of,
    )
    if request.sample_size > len(members):
        raise ResearchSampleError(
            "SAMPLE_TOO_LARGE",
            f"Requested {request.sample_size} members from a universe of {len(members)}.",
        )

    ranked = members.copy()
    ranked["selection_hash"] = ranked["listing_id"].map(
        lambda listing_id: _selection_hash(
            seed=request.selection_seed,
            universe_id=request.universe_id,
            selection_date=request.selection_date,
            listing_id=listing_id,
        )
    )
    ranked = ranked.sort_values(["selection_hash", "listing_id"], kind="stable").head(
        request.sample_size
    )
    ranked.insert(0, "selection_rank", range(1, len(ranked) + 1))
    ranked["universe_id"] = request.universe_id
    ranked["selection_date"] = request.selection_date
    ranked["universe_data_version"] = request.universe_data_version
    selected = ranked.loc[:, _SELECTED_COLUMNS].reset_index(drop=True)
    _validate_selected_frame(selected, expected_count=request.sample_size)
    return selected


def _validate_market_coverage(
    *,
    request: ResearchSampleRequest,
    selected: pd.DataFrame,
    market_frames: dict[str, pd.DataFrame],
) -> ResearchSampleMetrics:
    instruments = market_frames["instruments"]
    calendar = market_frames["trading_calendar"]
    bars = market_frames["bars_daily"]
    status = market_frames["daily_status"]

    selected_ids = set(selected["listing_id"])
    market_ids = set(instruments["listing_id"])
    if market_ids != selected_ids:
        missing = sorted(selected_ids - market_ids)
        extra = sorted(market_ids - selected_ids)
        raise ResearchSampleError(
            "MARKET_SAMPLE_MISMATCH",
            f"Market instruments differ from the selected sample; "
            f"missing={missing[:5]}, extra={extra[:5]}.",
        )
    selected_symbols = selected.set_index("listing_id")["source_symbol"].to_dict()
    market_symbols = instruments.set_index("listing_id")["source_symbol"].to_dict()
    if market_symbols != selected_symbols:
        raise ResearchSampleError(
            "MARKET_SYMBOL_MISMATCH",
            "Market and Universe versions disagree on source_symbol mapping.",
        )

    exchanges = sorted(set(selected["exchange"]))
    bounded_calendar = calendar.loc[
        calendar["exchange"].isin(exchanges)
        & (calendar["calendar_date"] >= request.warmup_start)
        & (calendar["calendar_date"] <= request.analysis_end)
    ]
    pivot = bounded_calendar.pivot(
        index="calendar_date",
        columns="exchange",
        values="is_open",
    ).reindex(columns=exchanges)
    open_dates = [
        trading_date
        for trading_date, row in pivot.iterrows()
        if row.notna().all() and bool(row.all())
    ]
    if len(open_dates) < request.minimum_open_days:
        raise ResearchSampleError(
            "INSUFFICIENT_OPEN_DAYS",
            f"Observed {len(open_dates)} common open days, required {request.minimum_open_days}.",
        )
    if request.selection_date not in open_dates:
        raise ResearchSampleError(
            "SELECTION_DATE_NOT_OPEN",
            f"{request.selection_date} is not an open day for all selected exchanges.",
        )
    history_open_days = sum(day <= request.selection_date for day in open_dates)
    future_open_days = sum(day > request.selection_date for day in open_dates)
    if future_open_days < request.minimum_future_bars:
        raise ResearchSampleError(
            "INSUFFICIENT_FUTURE_DAYS",
            f"Observed {future_open_days} future open days, "
            f"required {request.minimum_future_bars}.",
        )

    status_keys = set(zip(status["listing_id"], status["trading_date"], strict=True))
    instrument_index = instruments.set_index("listing_id")
    expected_status: set[tuple[str, date]] = set()
    for listing_id in selected_ids:
        row = instrument_index.loc[listing_id]
        for trading_date in open_dates:
            if row["list_date"] <= trading_date and (
                pd.isna(row["delist_date"]) or trading_date <= row["delist_date"]
            ):
                expected_status.add((listing_id, trading_date))
    missing_status = sorted(expected_status - status_keys, key=lambda item: (item[1], item[0]))
    if missing_status:
        raise ResearchSampleError(
            "INCOMPLETE_DAILY_STATUS",
            f"Missing status rows such as {missing_status[:5]}.",
        )

    history_counts = (
        bars.loc[bars["trading_date"] <= request.selection_date]
        .groupby("listing_id")
        .size()
        .reindex(sorted(selected_ids), fill_value=0)
    )
    future_counts = (
        bars.loc[bars["trading_date"] > request.selection_date]
        .groupby("listing_id")
        .size()
        .reindex(sorted(selected_ids), fill_value=0)
    )
    minimum_history = int(history_counts.min())
    minimum_future = int(future_counts.min())
    if minimum_history < request.minimum_history_bars:
        raise ResearchSampleError(
            "INSUFFICIENT_HISTORY_BARS",
            f"Least-covered instrument has {minimum_history} history bars, "
            f"required {request.minimum_history_bars}.",
        )
    if minimum_future < request.minimum_future_bars:
        raise ResearchSampleError(
            "INSUFFICIENT_FUTURE_BARS",
            f"Least-covered instrument has {minimum_future} future bars, "
            f"required {request.minimum_future_bars}.",
        )

    return ResearchSampleMetrics(
        selected_instruments=len(selected_ids),
        market_instruments=len(market_ids),
        open_trading_days=len(open_dates),
        history_open_days=history_open_days,
        future_open_days=future_open_days,
        minimum_observed_history_bars=minimum_history,
        minimum_observed_future_bars=minimum_future,
        complete_status_rows=len(expected_status),
    )


def _selection_hash(
    *,
    seed: str,
    universe_id: str,
    selection_date: date,
    listing_id: str,
) -> str:
    payload = f"{_SELECTION_METHOD}:{seed}:{universe_id}:{selection_date}:{listing_id}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validate_selected_file(path: Path, expected: pd.DataFrame) -> None:
    restored = pd.read_parquet(path, engine="pyarrow")
    _validate_selected_frame(restored, expected_count=len(expected))
    if restored.to_dict("records") != expected.to_dict("records"):
        raise ResearchSampleError(
            "SELECTED_SAMPLE_ROUND_TRIP_FAILED",
            "Selected instruments changed during Parquet round trip.",
        )


def _validate_historical_selected_file(path: Path, expected: pd.DataFrame) -> None:
    restored = pd.read_parquet(path, engine="pyarrow")
    _validate_historical_selected_frame(restored, expected_count=len(expected))
    if restored.to_dict("records") != expected.to_dict("records"):
        raise ResearchSampleError(
            "HISTORICAL_SELECTED_ROUND_TRIP_FAILED",
            "Historical selected instruments changed during Parquet round trip.",
        )


def _validate_selected_frame(frame: pd.DataFrame, *, expected_count: int) -> None:
    if tuple(frame.columns) != _SELECTED_COLUMNS:
        raise ResearchSampleError(
            "INVALID_SELECTED_SAMPLE_COLUMNS",
            f"Expected {_SELECTED_COLUMNS}, observed {tuple(frame.columns)}.",
        )
    if len(frame) != expected_count:
        raise ResearchSampleError(
            "INVALID_SELECTED_SAMPLE_SIZE",
            f"Expected {expected_count} selected rows, observed {len(frame)}.",
        )
    if frame["listing_id"].duplicated().any() or frame["selection_hash"].duplicated().any():
        raise ResearchSampleError(
            "DUPLICATE_SELECTED_INSTRUMENT",
            "Selected sample contains duplicate listing or rank identities.",
        )
    if list(frame["selection_rank"]) != list(range(1, expected_count + 1)):
        raise ResearchSampleError(
            "INVALID_SELECTION_RANK",
            "selection_rank must be consecutive and start at one.",
        )
    valid_hash = frame["selection_hash"].map(
        lambda value: bool(re.fullmatch(r"[0-9a-f]{64}", value))
    )
    if not valid_hash.all():
        raise ResearchSampleError(
            "INVALID_SELECTION_HASH",
            "selection_hash must contain lowercase SHA-256 values.",
        )


def _validate_historical_selected_frame(frame: pd.DataFrame, *, expected_count: int) -> None:
    if tuple(frame.columns) != _HISTORICAL_SELECTED_COLUMNS:
        raise ResearchSampleError(
            "INVALID_HISTORICAL_SELECTED_COLUMNS",
            f"Expected {_HISTORICAL_SELECTED_COLUMNS}, observed {tuple(frame.columns)}.",
        )
    if len(frame) != expected_count:
        raise ResearchSampleError(
            "INVALID_HISTORICAL_SELECTED_SIZE",
            f"Expected {expected_count} historical rows, observed {len(frame)}.",
        )
    if frame["listing_id"].duplicated().any() or frame["source_symbol"].duplicated().any():
        raise ResearchSampleError(
            "DUPLICATE_HISTORICAL_SELECTED_INSTRUMENT",
            "Historical selected sample contains duplicate listing or source identities.",
        )
    if list(frame["history_rank"]) != list(range(1, expected_count + 1)):
        raise ResearchSampleError(
            "INVALID_HISTORICAL_RANK",
            "history_rank must be consecutive and start at one.",
        )
    if (frame["membership_start"] > frame["membership_end"]).any():
        raise ResearchSampleError(
            "INVALID_HISTORICAL_MEMBERSHIP_RANGE",
            "Every historical member must have a non-empty membership range.",
        )
    if (frame["membership_interval_count"] <= 0).any():
        raise ResearchSampleError(
            "INVALID_HISTORICAL_INTERVAL_COUNT",
            "Every historical member must reference at least one membership interval.",
        )


def _validation_report_json(
    *,
    request: ResearchSampleRequest,
    universe_reference: ParentDataVersionReference,
    market_reference: ParentDataVersionReference,
    metrics: ResearchSampleMetrics,
) -> str:
    payload = {
        "market_version": market_reference.model_dump(mode="json"),
        "metrics": metrics.model_dump(mode="json"),
        "request_hash": request.content_hash(),
        "sample_id": request.sample_id,
        "status": "PASSED",
        "universe_version": universe_reference.model_dump(mode="json"),
    }
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _historical_validation_report_json(
    *,
    request: HistoricalResearchSampleRequest,
    universe_reference: ParentDataVersionReference,
    market_reference: ParentDataVersionReference,
    metrics: HistoricalResearchSampleMetrics,
) -> str:
    payload = {
        "market_version": market_reference.model_dump(mode="json"),
        "metrics": metrics.model_dump(mode="json"),
        "request_hash": request.content_hash(),
        "sample_id": request.sample_id,
        "selection_method": _HISTORICAL_SELECTION_METHOD,
        "status": "PASSED",
        "universe_version": universe_reference.model_dump(mode="json"),
    }
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _verify_file_entry(root: Path, entry: FileManifest) -> None:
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
        raise ResearchSampleError(
            "PARENT_FILE_MISSING",
            f"Cannot verify {entry.relative_path}.",
        ) from exc
    if actual != entry:
        raise ResearchSampleError(
            "PARENT_FILE_CHANGED",
            f"Published file changed after its manifest was created: {entry.relative_path}",
        )


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware UTC.")
    if value.utcoffset() != timedelta(0):
        raise ValueError("Timestamp must use UTC.")
