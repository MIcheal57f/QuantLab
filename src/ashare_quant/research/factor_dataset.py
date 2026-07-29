"""Build generic point-in-time factor datasets while preserving legacy M2A inputs."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Self

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator, model_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.data.research_sample import (
    HistoricalResearchSampleManifest,
    ResearchSampleManifest,
    ResearchSampleManifestLike,
    load_bound_research_sample,
)
from ashare_quant.research.factor_definitions import (
    FactorMetadata,
    FactorSpec,
    create_factor,
)
from ashare_quant.research.momentum_dataset import (
    BoundMomentumDataset,
    MomentumDatasetError,
    MomentumDatasetManifest,
    MomentumDatasetMetrics,
    ParentResearchSampleReference,
    _compute_factor_dataset,
    _file_manifest,
    _parent_reference,
    _report_json,
    _require_utc,
    _validate_factor_frame,
    _validate_label_frame,
    _validate_observation_frame,
    _validate_round_trip,
    _verify_file,
    load_bound_momentum_dataset,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"

FactorDatasetError = MomentumDatasetError


class FactorDatasetRequest(BaseModel):
    """Configuration identity for one generic factor-and-label artifact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_id: str = Field(pattern=_SAFE_ID)
    sample_id: str = Field(pattern=_SAFE_ID)
    analysis_start: date
    analysis_end: date
    factor: FactorSpec
    label_start_offset_sessions: PositiveInt = 1
    label_end_offset_sessions: PositiveInt = 5
    exclude_suspended: bool = True
    exclude_st: bool = True
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @model_validator(mode="after")
    def validate_ranges(self) -> Self:
        if self.analysis_end < self.analysis_start:
            raise ValueError("analysis_end cannot precede analysis_start.")
        if self.label_end_offset_sessions <= self.label_start_offset_sessions:
            raise ValueError("label_end_offset_sessions must exceed the start offset.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    def content_hash(self) -> str:
        import hashlib

        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class FactorDatasetMetrics(MomentumDatasetMetrics):
    """Generic name for the M2A-compatible coverage metrics."""


class FactorDatasetManifest(BaseModel):
    """Immutable identity and files for one generic factor dataset."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    research_schema_version: Literal["2", "3"] = "3"
    created_at: datetime
    request: FactorDatasetRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    factor_metadata: FactorMetadata
    parent_sample: ParentResearchSampleReference
    factor_values_file: FileManifest
    labels_file: FileManifest
    observations_file: FileManifest
    validation_report_file: FileManifest
    metrics: FactorDatasetMetrics

    @field_validator("created_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        _require_utc(value)
        return value

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
        expected = create_factor(self.request.factor).metadata
        if self.factor_metadata != expected:
            raise ValueError("factor_metadata does not match the registered factor.")
        return self

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        payload["factor_metadata"] = self.factor_metadata.model_dump(
            mode="json",
            exclude_none=True,
        )
        return json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    def content_hash(self) -> str:
        import hashlib

        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class FactorDatasetResult:
    """Published generic factor files and whether an artifact was reused."""

    manifest: FactorDatasetManifest
    manifest_path: Path
    factor_values_path: Path
    labels_path: Path
    observations_path: Path
    validation_report_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundFactorDataset:
    """A verified legacy or generic factor dataset used by later stages."""

    manifest: MomentumDatasetManifest | FactorDatasetManifest
    manifest_path: Path
    observations_path: Path
    observations: pd.DataFrame


@dataclass(frozen=True, slots=True)
class BoundFactorSignals:
    """Verified factor dataset identity and label-free eligible signals."""

    manifest: MomentumDatasetManifest | FactorDatasetManifest
    manifest_path: Path
    signals_path: Path
    signals: pd.DataFrame


class FactorDatasetBuilder:
    """Compute a registered factor and publish an M2A-compatible dataset."""

    def __init__(
        self,
        *,
        sample_root: Path,
        universe_data_root: Path,
        market_data_root: Path,
        output_root: Path,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.sample_root = sample_root.resolve()
        self.universe_data_root = universe_data_root.resolve()
        self.market_data_root = market_data_root.resolve()
        self.output_root = output_root.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def build(self, request: FactorDatasetRequest) -> FactorDatasetResult:
        """Compute and create one immutable generic research dataset."""

        bound = load_bound_research_sample(
            sample_root=self.sample_root,
            sample_id=request.sample_id,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
        )
        _validate_request_against_sample(request=request, sample=bound.manifest)
        factor = create_factor(request.factor)
        parent = _parent_reference(bound)
        dataset_dir = self.output_root / "research_datasets" / request.dataset_id
        manifest_path = dataset_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                manifest_path=manifest_path,
                request=request,
                parent=parent,
                factor_metadata=factor.metadata,
            )
        if dataset_dir.exists():
            raise FactorDatasetError(
                "PARTIAL_RESEARCH_DATASET_EXISTS",
                f"Dataset directory exists without a manifest: {dataset_dir}",
            )

        computed = _compute_factor_dataset(
            request=request,
            bound=bound,
            factor=factor,
            include_window_audit=True,
        )
        metrics = FactorDatasetMetrics.model_validate(computed.metrics.model_dump(mode="python"))
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="factor-dataset-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.dataset_id
            staged.mkdir()
            factor_path = staged / "factor_values.parquet"
            labels_path = staged / "forward_return_labels.parquet"
            observations_path = staged / "aligned_observations.parquet"
            report_path = staged / "validation_report.json"
            computed.factors.to_parquet(factor_path, engine="pyarrow", index=False)
            computed.labels.to_parquet(labels_path, engine="pyarrow", index=False)
            computed.observations.to_parquet(observations_path, engine="pyarrow", index=False)
            _validate_round_trip(
                factor_path=factor_path,
                labels_path=labels_path,
                observations_path=observations_path,
                expected=computed,
                include_window_audit=True,
            )
            report_path.write_text(
                _report_json(
                    request=request,
                    parent=parent,
                    metrics=metrics,
                )
                + "\n",
                encoding="utf-8",
                newline="\n",
            )
            dataset_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(dataset_dir)

        factor_path = dataset_dir / "factor_values.parquet"
        labels_path = dataset_dir / "forward_return_labels.parquet"
        observations_path = dataset_dir / "aligned_observations.parquet"
        report_path = dataset_dir / "validation_report.json"
        manifest = FactorDatasetManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            factor_metadata=factor.metadata,
            parent_sample=parent,
            factor_values_file=_file_manifest(
                root=self.output_root,
                path=factor_path,
                frame=computed.factors,
                date_column="factor_date",
                schema_version="3",
            ),
            labels_file=_file_manifest(
                root=self.output_root,
                path=labels_path,
                frame=computed.labels,
                date_column="factor_date",
                schema_version="3",
            ),
            observations_file=_file_manifest(
                root=self.output_root,
                path=observations_path,
                frame=computed.observations,
                date_column="factor_date",
                schema_version="3",
            ),
            validation_report_file=build_file_manifest(
                root=self.output_root,
                file_path=report_path,
                row_count=1,
                schema_version="3",
            ),
            metrics=metrics,
        )
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return _result(
            manifest=manifest,
            manifest_path=manifest_path,
            idempotent_reuse=False,
            root=self.output_root,
        )

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: FactorDatasetRequest,
        parent: ParentResearchSampleReference,
        factor_metadata: FactorMetadata,
    ) -> FactorDatasetResult:
        manifest = read_factor_dataset_manifest(manifest_path)
        if (
            manifest.request != request
            or manifest.parent_sample != parent
            or manifest.factor_metadata != factor_metadata
        ):
            raise FactorDatasetError(
                "RESEARCH_DATASET_ID_CONFLICT",
                "dataset_id already belongs to different inputs, factor, or parameters.",
            )
        _verify_generic_manifest_files(root=self.output_root, manifest=manifest)
        return _result(
            manifest=manifest,
            manifest_path=manifest_path,
            idempotent_reuse=True,
            root=self.output_root,
        )


def read_factor_dataset_manifest(source: Path) -> FactorDatasetManifest:
    """Load a strict generic factor dataset manifest."""

    return FactorDatasetManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_factor_dataset(
    *,
    dataset_root: Path,
    dataset_id: str,
) -> BoundFactorDataset:
    """Load legacy V1, generic V2, or window-audited generic V3 data."""

    if not re.fullmatch(_SAFE_ID, dataset_id):
        raise FactorDatasetError("INVALID_DATASET_ID", f"Unsafe dataset_id: {dataset_id}")
    resolved_root = dataset_root.resolve()
    manifest_path = resolved_root / "research_datasets" / dataset_id / "manifest.json"
    if not manifest_path.is_file():
        raise FactorDatasetError(
            "RESEARCH_MANIFEST_NOT_FOUND",
            f"Factor dataset manifest does not exist: {manifest_path}",
        )
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    schema_version = str(raw.get("research_schema_version", "1"))
    if schema_version == "1":
        legacy: BoundMomentumDataset = load_bound_momentum_dataset(
            dataset_root=resolved_root,
            dataset_id=dataset_id,
        )
        return BoundFactorDataset(
            manifest=legacy.manifest,
            manifest_path=legacy.manifest_path,
            observations_path=legacy.observations_path,
            observations=legacy.observations,
        )
    if schema_version not in {"2", "3"}:
        raise FactorDatasetError(
            "UNSUPPORTED_RESEARCH_SCHEMA",
            f"Unsupported research_schema_version: {schema_version}",
        )

    manifest = read_factor_dataset_manifest(manifest_path)
    if manifest.request.dataset_id != dataset_id:
        raise FactorDatasetError(
            "RESEARCH_DATASET_ID_MISMATCH",
            f"Manifest contains {manifest.request.dataset_id}, expected {dataset_id}.",
        )
    _verify_generic_manifest_files(root=resolved_root, manifest=manifest)
    observations_path = resolved_root / manifest.observations_file.relative_path
    observations = pd.read_parquet(observations_path, engine="pyarrow")
    _validate_observation_frame(
        observations,
        expected_rows=manifest.metrics.observation_rows,
    )
    return BoundFactorDataset(
        manifest=manifest,
        manifest_path=manifest_path,
        observations_path=observations_path,
        observations=observations,
    )


def bound_factor_metadata(bound: BoundFactorDataset) -> FactorMetadata | None:
    """Return registered metadata for generic V2/V3, or None for legacy V1."""

    if isinstance(bound.manifest, FactorDatasetManifest):
        return bound.manifest.factor_metadata
    return None


def load_bound_factor_signals(
    *,
    dataset_root: Path,
    dataset_id: str,
) -> BoundFactorSignals:
    """Verify one factor dataset and expose eligible signals without labels."""

    bound = load_bound_factor_dataset(dataset_root=dataset_root, dataset_id=dataset_id)
    resolved_root = dataset_root.resolve()
    signals_path = resolved_root / bound.manifest.factor_values_file.relative_path
    signals = pd.read_parquet(signals_path, engine="pyarrow")
    include_window_audit = (
        isinstance(bound.manifest, FactorDatasetManifest)
        and bound.manifest.research_schema_version == "3"
    )
    _validate_factor_frame(
        signals,
        expected_rows=bound.manifest.metrics.factor_rows,
        include_window_audit=include_window_audit,
    )
    signals = signals.loc[
        signals["eligible"] & signals["factor_value"].notna(),
        [
            "dataset_id",
            "sample_id",
            "factor_date",
            "listing_id",
            "symbol",
            "factor_name",
            "factor_value",
            "factor_available_at",
        ],
    ].reset_index(drop=True)
    if signals.empty:
        raise FactorDatasetError(
            "EMPTY_ELIGIBLE_FACTOR_SIGNALS",
            "Factor dataset contains no eligible label-free signals.",
        )
    return BoundFactorSignals(
        manifest=bound.manifest,
        manifest_path=bound.manifest_path,
        signals_path=signals_path,
        signals=signals,
    )


def _validate_request_against_sample(
    *,
    request: FactorDatasetRequest,
    sample: ResearchSampleManifestLike,
) -> None:
    sample_request = sample.request
    earliest_analysis = (
        sample_request.membership_start
        if isinstance(sample, HistoricalResearchSampleManifest)
        else sample_request.selection_date
    )
    if request.analysis_start < earliest_analysis:
        raise FactorDatasetError(
            "ANALYSIS_PRECEDES_SAMPLE_SELECTION",
            "analysis_start cannot precede the sample's point-in-time coverage.",
        )
    if request.analysis_end > sample_request.analysis_end:
        raise FactorDatasetError(
            "ANALYSIS_EXCEEDS_SAMPLE_COVERAGE",
            "analysis_end exceeds the bound market-data coverage.",
        )
    warmup_open_days = (
        sample.metrics.warmup_open_days
        if isinstance(sample, HistoricalResearchSampleManifest)
        else sample.metrics.history_open_days
    )
    if request.factor.lookback_sessions + 1 > warmup_open_days:
        raise FactorDatasetError(
            "INSUFFICIENT_SAMPLE_WARMUP",
            "The bound sample does not contain enough history for this factor.",
        )
    if isinstance(sample, ResearchSampleManifest) and (
        request.label_end_offset_sessions > sample.metrics.future_open_days
    ):
        raise FactorDatasetError(
            "INSUFFICIENT_SAMPLE_FUTURE",
            "The bound sample does not contain enough future sessions for this label.",
        )


def _verify_generic_manifest_files(
    *,
    root: Path,
    manifest: FactorDatasetManifest,
) -> None:
    for entry in (
        manifest.factor_values_file,
        manifest.labels_file,
        manifest.observations_file,
        manifest.validation_report_file,
    ):
        _verify_file(root, entry)
    factor_path = root / manifest.factor_values_file.relative_path
    labels_path = root / manifest.labels_file.relative_path
    observations_path = root / manifest.observations_file.relative_path
    factors = pd.read_parquet(factor_path, engine="pyarrow")
    labels = pd.read_parquet(labels_path, engine="pyarrow")
    observations = pd.read_parquet(observations_path, engine="pyarrow")
    _validate_factor_frame(
        factors,
        expected_rows=manifest.metrics.factor_rows,
        include_window_audit=manifest.research_schema_version == "3",
    )
    _validate_label_frame(
        labels,
        expected_rows=manifest.metrics.label_rows,
    )
    _validate_observation_frame(
        observations,
        expected_rows=manifest.metrics.observation_rows,
    )
    factor_names = tuple(sorted(factors["factor_name"].unique()))
    observation_names = tuple(sorted(observations["factor_name"].unique()))
    expected_name = (manifest.factor_metadata.name,)
    if factor_names != expected_name or observation_names != expected_name:
        raise FactorDatasetError(
            "FACTOR_METADATA_NAME_MISMATCH",
            "Published factor names do not match factor_metadata.",
        )
    lookbacks = tuple(sorted(factors["lookback_sessions"].unique()))
    if lookbacks != (manifest.factor_metadata.lookback_sessions,):
        raise FactorDatasetError(
            "FACTOR_METADATA_LOOKBACK_MISMATCH",
            "Published lookback does not match factor_metadata.",
        )
    if manifest.research_schema_version == "3":
        valid = factors["factor_value"].notna()
        expected_count = manifest.factor_metadata.return_observation_count
        if (
            expected_count is not None
            and not factors.loc[
                valid,
                "window_observation_count",
            ]
            .eq(expected_count)
            .all()
        ):
            raise FactorDatasetError(
                "FACTOR_WINDOW_COUNT_MISMATCH",
                "Valid factor rows do not match the registered return observation count.",
            )


def _result(
    *,
    manifest: FactorDatasetManifest,
    manifest_path: Path,
    idempotent_reuse: bool,
    root: Path,
) -> FactorDatasetResult:
    return FactorDatasetResult(
        manifest=manifest,
        manifest_path=manifest_path,
        factor_values_path=root / manifest.factor_values_file.relative_path,
        labels_path=root / manifest.labels_file.relative_path,
        observations_path=root / manifest.observations_file.relative_path,
        validation_report_path=root / manifest.validation_report_file.relative_path,
        idempotent_reuse=idempotent_reuse,
    )
