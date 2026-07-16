"""Publish auditable cross-sectional MAD winsorization and Z-score results."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

import numpy as np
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

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.research.factor_analysis import (
    FactorAnalysisRequest,
    FactorAnalysisSummary,
    ParentFactorDatasetReference,
    build_parent_factor_reference,
    compute_factor_evaluation,
)
from ashare_quant.research.factor_dataset import (
    BoundFactorDataset,
    bound_factor_metadata,
    load_bound_factor_dataset,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_MAD_NORMAL_CONSISTENCY_SCALE = 1.4826
_ZSCORE_DDOF = 1
_PROCESSED_COLUMNS = (
    "preprocessing_id",
    "parent_dataset_id",
    "dataset_id",
    "sample_id",
    "factor_date",
    "listing_id",
    "symbol",
    "factor_name",
    "raw_factor_value",
    "factor_available_at",
    "cross_section_median",
    "mad",
    "robust_scale",
    "lower_bound",
    "upper_bound",
    "winsorized_factor_value",
    "was_clipped",
    "winsorized_mean",
    "winsorized_std",
    "processed_factor_name",
    "processed_factor_value",
    "label_name",
    "label_value",
    "label_start_date",
    "label_end_date",
    "label_available_at",
    "status",
    "reason",
)
_DAILY_STATS_COLUMNS = (
    "preprocessing_id",
    "parent_dataset_id",
    "factor_date",
    "observation_count",
    "cross_section_median",
    "mad",
    "robust_scale",
    "lower_bound",
    "upper_bound",
    "clipped_count",
    "clipped_ratio",
    "winsorized_mean",
    "winsorized_std",
    "processed_mean",
    "processed_std",
    "status",
    "reason",
)
_COMPARISON_COLUMNS = (
    "preprocessing_id",
    "parent_dataset_id",
    "factor_date",
    "observation_count",
    "raw_rank_ic",
    "processed_rank_ic",
    "rank_ic_delta",
    "raw_high_minus_low_return",
    "processed_high_minus_low_return",
    "high_minus_low_delta",
    "raw_preferred_minus_avoided_return",
    "processed_preferred_minus_avoided_return",
    "preferred_minus_avoided_delta",
)


class FactorPreprocessingError(RuntimeError):
    """Stable failure raised when preprocessing cannot be trusted."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class DailyPreprocessingStatus(StrEnum):
    """Whether one daily cross-section produced a standardized factor."""

    PROCESSED = "PROCESSED"
    SKIPPED = "SKIPPED"


class FactorPreprocessingRequest(BaseModel):
    """Configuration identity for one immutable preprocessing artifact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    preprocessing_id: str = Field(pattern=_SAFE_ID)
    parent_dataset_id: str = Field(pattern=_SAFE_ID)
    mad_multiplier: float = Field(default=3.0, gt=0.0, le=20.0)
    epsilon: float = Field(default=1e-12, gt=0.0, le=1e-3)
    quantiles: int = Field(default=5, ge=2, le=20)
    minimum_cross_section_size: PositiveInt = 10
    minimum_evaluated_dates: PositiveInt = 2
    factor_higher_is_better: bool = True
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @model_validator(mode="after")
    def validate_sizes(self) -> Self:
        if self.minimum_cross_section_size < self.quantiles * 2:
            raise ValueError(
                "minimum_cross_section_size must allow at least two observations per quantile."
            )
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


class FactorPreprocessingMetrics(BaseModel):
    """Coverage facts recorded for one preprocessing publication."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_observation_rows: PositiveInt
    source_dates: PositiveInt
    published_observation_rows: PositiveInt
    usable_processed_rows: PositiveInt
    preprocessed_dates: PositiveInt
    skipped_preprocessing_dates: NonNegativeInt
    comparison_dates: PositiveInt
    clipped_rows: NonNegativeInt
    dates_with_clipping: NonNegativeInt
    raw_factor_name: str
    processed_factor_name: str
    label_name: str
    analysis_start: date
    analysis_end: date


class FactorPreprocessingSummary(BaseModel):
    """Compact raw-versus-processed comparison."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    preprocessing_id: str = Field(pattern=_SAFE_ID)
    parent_dataset_id: str = Field(pattern=_SAFE_ID)
    clipped_rows: NonNegativeInt
    clipped_ratio: float = Field(ge=0.0, le=1.0)
    dates_with_clipping: NonNegativeInt
    raw_analysis: FactorAnalysisSummary
    processed_analysis: FactorAnalysisSummary
    rank_ic_mean_delta: float
    rank_icir_unannualized_delta: float | None
    high_minus_low_mean_return_delta: float

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )


class FactorPreprocessingManifest(BaseModel):
    """Immutable M2C identity and all published preprocessing files."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    preprocessing_schema_version: str = "1"
    created_at: datetime
    request: FactorPreprocessingRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_dataset: ParentFactorDatasetReference
    mad_normal_consistency_scale: float = _MAD_NORMAL_CONSISTENCY_SCALE
    zscore_ddof: int = _ZSCORE_DDOF
    processed_observations_file: FileManifest
    daily_preprocessing_stats_file: FileManifest
    daily_evaluation_comparison_file: FileManifest
    summary_file: FileManifest
    metrics: FactorPreprocessingMetrics

    @field_validator("created_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        _require_utc(value)
        return value

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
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


@dataclass(frozen=True, slots=True)
class FactorPreprocessingResult:
    """Published M2C files and whether an existing artifact was reused."""

    manifest: FactorPreprocessingManifest
    manifest_path: Path
    processed_observations_path: Path
    daily_stats_path: Path
    daily_comparison_path: Path
    summary_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class _ComputedPreprocessing:
    processed_observations: pd.DataFrame
    daily_stats: pd.DataFrame
    daily_comparison: pd.DataFrame
    summary: FactorPreprocessingSummary
    metrics: FactorPreprocessingMetrics


class FactorPreprocessingBuilder:
    """Verify M2A, preprocess each date, compare M2B metrics, and publish."""

    def __init__(
        self,
        *,
        dataset_root: Path,
        output_root: Path,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.dataset_root = dataset_root.resolve()
        self.output_root = output_root.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def build(self, request: FactorPreprocessingRequest) -> FactorPreprocessingResult:
        """Compute or safely reuse one factor preprocessing artifact."""

        bound = load_bound_factor_dataset(
            dataset_root=self.dataset_root,
            dataset_id=request.parent_dataset_id,
        )
        metadata = bound_factor_metadata(bound)
        if metadata is not None and request.factor_higher_is_better != metadata.higher_is_better:
            raise FactorPreprocessingError(
                "FACTOR_DIRECTION_MISMATCH",
                "Preprocessing direction does not match the registered factor metadata.",
            )
        parent = build_parent_factor_reference(bound)
        artifact_dir = self.output_root / "factor_preprocessing" / request.preprocessing_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                manifest_path=manifest_path,
                request=request,
                parent=parent,
            )
        if artifact_dir.exists():
            raise FactorPreprocessingError(
                "PARTIAL_PREPROCESSING_EXISTS",
                f"Preprocessing directory exists without a manifest: {artifact_dir}",
            )

        computed = _compute_preprocessing(request=request, bound=bound)
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="factor-preprocessing-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.preprocessing_id
            staged.mkdir()
            observations_path = staged / "processed_observations.parquet"
            stats_path = staged / "daily_preprocessing_stats.parquet"
            comparison_path = staged / "daily_evaluation_comparison.parquet"
            summary_path = staged / "preprocessing_summary.json"
            computed.processed_observations.to_parquet(
                observations_path,
                engine="pyarrow",
                index=False,
            )
            computed.daily_stats.to_parquet(stats_path, engine="pyarrow", index=False)
            computed.daily_comparison.to_parquet(
                comparison_path,
                engine="pyarrow",
                index=False,
            )
            summary_path.write_text(
                computed.summary.canonical_json() + "\n",
                encoding="utf-8",
                newline="\n",
            )
            _validate_round_trip(
                observations_path=observations_path,
                stats_path=stats_path,
                comparison_path=comparison_path,
                summary_path=summary_path,
                expected=computed,
            )
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)

        paths = _artifact_paths(artifact_dir)
        manifest = FactorPreprocessingManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_dataset=parent,
            processed_observations_file=_frame_manifest(
                root=self.output_root,
                path=paths["observations"],
                frame=computed.processed_observations,
                date_column="factor_date",
            ),
            daily_preprocessing_stats_file=_frame_manifest(
                root=self.output_root,
                path=paths["stats"],
                frame=computed.daily_stats,
                date_column="factor_date",
            ),
            daily_evaluation_comparison_file=_frame_manifest(
                root=self.output_root,
                path=paths["comparison"],
                frame=computed.daily_comparison,
                date_column="factor_date",
            ),
            summary_file=build_file_manifest(
                root=self.output_root,
                file_path=paths["summary"],
                row_count=1,
                schema_version="1",
            ),
            metrics=computed.metrics,
        )
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return _result(
            manifest=manifest,
            manifest_path=manifest_path,
            output_root=self.output_root,
            idempotent_reuse=False,
        )

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: FactorPreprocessingRequest,
        parent: ParentFactorDatasetReference,
    ) -> FactorPreprocessingResult:
        manifest = read_factor_preprocessing_manifest(manifest_path)
        if manifest.request != request or manifest.parent_dataset != parent:
            raise FactorPreprocessingError(
                "PREPROCESSING_ID_CONFLICT",
                "preprocessing_id already belongs to different inputs or parameters.",
            )
        for entry in _manifest_files(manifest):
            _verify_file(self.output_root, entry)
        paths = _manifest_paths(self.output_root, manifest)
        _validate_processed_frame(
            pd.read_parquet(paths["observations"]),
            expected_rows=manifest.metrics.published_observation_rows,
        )
        _validate_daily_stats_frame(
            pd.read_parquet(paths["stats"]),
            expected_rows=manifest.metrics.source_dates,
        )
        _validate_comparison_frame(
            pd.read_parquet(paths["comparison"]),
            expected_rows=manifest.metrics.comparison_dates,
        )
        FactorPreprocessingSummary.model_validate_json(paths["summary"].read_text(encoding="utf-8"))
        return _result(
            manifest=manifest,
            manifest_path=manifest_path,
            output_root=self.output_root,
            idempotent_reuse=True,
        )


def read_factor_preprocessing_manifest(source: Path) -> FactorPreprocessingManifest:
    """Load a strict M2C manifest."""

    return FactorPreprocessingManifest.model_validate_json(source.read_text(encoding="utf-8"))


def _compute_preprocessing(
    *,
    request: FactorPreprocessingRequest,
    bound: BoundFactorDataset,
) -> _ComputedPreprocessing:
    observations = bound.observations.copy()
    dataset_ids = tuple(sorted(observations["dataset_id"].unique()))
    if dataset_ids != (request.parent_dataset_id,):
        raise FactorPreprocessingError(
            "PARENT_DATASET_ID_MISMATCH",
            f"Observations contain {dataset_ids}, expected {request.parent_dataset_id}.",
        )
    factor_names = tuple(sorted(observations["factor_name"].unique()))
    label_names = tuple(sorted(observations["label_name"].unique()))
    if len(factor_names) != 1 or len(label_names) != 1:
        raise FactorPreprocessingError(
            "MULTIPLE_FACTOR_OR_LABEL_NAMES",
            "M2C expects exactly one factor and one label in the parent dataset.",
        )
    if not observations["factor_value"].map(np.isfinite).all():
        raise FactorPreprocessingError("NON_FINITE_FACTOR_INPUT", "Factor values must be finite.")
    if not observations["label_value"].map(np.isfinite).all():
        raise FactorPreprocessingError("NON_FINITE_LABEL_INPUT", "Label values must be finite.")

    processed_factor_name = f"{factor_names[0]}__mad{_format_number(request.mad_multiplier)}_zscore"
    observation_parts: list[pd.DataFrame] = []
    stats_rows: list[dict[str, object]] = []
    successful_dates: list[date] = []
    for factor_date, group in observations.groupby("factor_date", sort=True):
        processed, stats = _preprocess_cross_section(
            request=request,
            group=group,
            processed_factor_name=processed_factor_name,
        )
        observation_parts.append(processed)
        stats_rows.append(stats)
        if stats["status"] == DailyPreprocessingStatus.PROCESSED:
            successful_dates.append(factor_date)

    processed_observations = pd.concat(observation_parts, ignore_index=True).loc[
        :,
        _PROCESSED_COLUMNS,
    ]
    daily_stats = pd.DataFrame(stats_rows, columns=_DAILY_STATS_COLUMNS)
    processed_observations = _normalize_processed_dtypes(processed_observations)
    daily_stats = _normalize_daily_stats_dtypes(daily_stats)
    if len(successful_dates) < request.minimum_evaluated_dates:
        raise FactorPreprocessingError(
            "INSUFFICIENT_PREPROCESSED_DATES",
            f"Only {len(successful_dates)} dates were preprocessed; "
            f"{request.minimum_evaluated_dates} are required.",
        )

    raw_evaluation_observations = observations.loc[
        observations["factor_date"].isin(successful_dates)
    ].copy()
    processed_values = processed_observations.loc[
        processed_observations["status"] == DailyPreprocessingStatus.PROCESSED,
        ["factor_date", "listing_id", "processed_factor_name", "processed_factor_value"],
    ]
    processed_evaluation_observations = raw_evaluation_observations.merge(
        processed_values,
        how="inner",
        on=["factor_date", "listing_id"],
        validate="one_to_one",
    )
    processed_evaluation_observations["factor_name"] = processed_evaluation_observations[
        "processed_factor_name"
    ]
    processed_evaluation_observations["factor_value"] = processed_evaluation_observations[
        "processed_factor_value"
    ]
    processed_evaluation_observations = processed_evaluation_observations.loc[
        :,
        observations.columns,
    ]

    identity = request.content_hash()[:16]
    raw_evaluation = compute_factor_evaluation(
        request=_analysis_request(
            request=request,
            analysis_id=f"raw-{identity}",
        ),
        bound=_derived_bound(bound, raw_evaluation_observations),
    )
    processed_evaluation = compute_factor_evaluation(
        request=_analysis_request(
            request=request,
            analysis_id=f"processed-{identity}",
        ),
        bound=_derived_bound(bound, processed_evaluation_observations),
    )
    daily_comparison = _comparison_frame(
        request=request,
        raw=raw_evaluation.daily_metrics,
        processed=processed_evaluation.daily_metrics,
    )

    clipped_rows = int(processed_observations["was_clipped"].sum())
    dates_with_clipping = int(
        (
            (daily_stats["clipped_count"] > 0)
            & (daily_stats["status"] == DailyPreprocessingStatus.PROCESSED)
        ).sum()
    )
    raw_summary = raw_evaluation.summary
    processed_summary = processed_evaluation.summary
    raw_icir = raw_summary.rank_icir_unannualized
    processed_icir = processed_summary.rank_icir_unannualized
    summary = FactorPreprocessingSummary(
        preprocessing_id=request.preprocessing_id,
        parent_dataset_id=request.parent_dataset_id,
        clipped_rows=clipped_rows,
        clipped_ratio=clipped_rows / len(processed_observations),
        dates_with_clipping=dates_with_clipping,
        raw_analysis=raw_summary,
        processed_analysis=processed_summary,
        rank_ic_mean_delta=processed_summary.rank_ic_mean - raw_summary.rank_ic_mean,
        rank_icir_unannualized_delta=(
            None if raw_icir is None or processed_icir is None else processed_icir - raw_icir
        ),
        high_minus_low_mean_return_delta=(
            processed_summary.high_minus_low_mean_return - raw_summary.high_minus_low_mean_return
        ),
    )
    metrics = FactorPreprocessingMetrics(
        source_observation_rows=len(observations),
        source_dates=observations["factor_date"].nunique(),
        published_observation_rows=len(processed_observations),
        usable_processed_rows=int(
            (processed_observations["status"] == DailyPreprocessingStatus.PROCESSED).sum()
        ),
        preprocessed_dates=len(successful_dates),
        skipped_preprocessing_dates=len(daily_stats) - len(successful_dates),
        comparison_dates=len(daily_comparison),
        clipped_rows=clipped_rows,
        dates_with_clipping=dates_with_clipping,
        raw_factor_name=factor_names[0],
        processed_factor_name=processed_factor_name,
        label_name=label_names[0],
        analysis_start=min(observations["factor_date"]),
        analysis_end=max(observations["factor_date"]),
    )
    computed = _ComputedPreprocessing(
        processed_observations=processed_observations,
        daily_stats=daily_stats,
        daily_comparison=daily_comparison,
        summary=summary,
        metrics=metrics,
    )
    _validate_computed(computed)
    return computed


def _preprocess_cross_section(
    *,
    request: FactorPreprocessingRequest,
    group: pd.DataFrame,
    processed_factor_name: str,
) -> tuple[pd.DataFrame, dict[str, object]]:
    factor_date = group["factor_date"].iloc[0]
    observation_count = len(group)
    reason: str | None = None
    median: float | None = None
    mad: float | None = None
    robust_scale: float | None = None
    lower_bound: float | None = None
    upper_bound: float | None = None
    clipped_count = 0
    winsorized_mean: float | None = None
    winsorized_std: float | None = None
    processed_mean: float | None = None
    processed_std: float | None = None
    winsorized = pd.Series(np.nan, index=group.index, dtype=float)
    standardized = pd.Series(np.nan, index=group.index, dtype=float)
    was_clipped = pd.Series(False, index=group.index, dtype=bool)

    if observation_count < request.minimum_cross_section_size:
        reason = "INSUFFICIENT_CROSS_SECTION"
    else:
        raw = group["factor_value"].astype(float)
        median = float(raw.median())
        mad = float((raw - median).abs().median())
        robust_scale = mad * _MAD_NORMAL_CONSISTENCY_SCALE
        if not np.isfinite(robust_scale) or robust_scale <= request.epsilon:
            reason = "ZERO_MAD"
        else:
            lower_bound = median - request.mad_multiplier * robust_scale
            upper_bound = median + request.mad_multiplier * robust_scale
            winsorized = raw.clip(lower=lower_bound, upper=upper_bound)
            was_clipped = ~np.isclose(
                raw,
                winsorized,
                rtol=0.0,
                atol=request.epsilon,
            )
            clipped_count = int(was_clipped.sum())
            winsorized_mean = float(winsorized.mean())
            winsorized_std = float(winsorized.std(ddof=_ZSCORE_DDOF))
            if not np.isfinite(winsorized_std) or winsorized_std <= request.epsilon:
                reason = "ZERO_WINSORIZED_STD"
            else:
                standardized = (winsorized - winsorized_mean) / winsorized_std
                processed_mean = float(standardized.mean())
                processed_std = float(standardized.std(ddof=_ZSCORE_DDOF))

    status = (
        DailyPreprocessingStatus.SKIPPED
        if reason is not None
        else DailyPreprocessingStatus.PROCESSED
    )
    frame = pd.DataFrame(
        {
            "preprocessing_id": request.preprocessing_id,
            "parent_dataset_id": request.parent_dataset_id,
            "dataset_id": group["dataset_id"],
            "sample_id": group["sample_id"],
            "factor_date": group["factor_date"],
            "listing_id": group["listing_id"],
            "symbol": group["symbol"],
            "factor_name": group["factor_name"],
            "raw_factor_value": group["factor_value"],
            "factor_available_at": group["factor_available_at"],
            "cross_section_median": median,
            "mad": mad,
            "robust_scale": robust_scale,
            "lower_bound": lower_bound,
            "upper_bound": upper_bound,
            "winsorized_factor_value": winsorized,
            "was_clipped": was_clipped,
            "winsorized_mean": winsorized_mean,
            "winsorized_std": winsorized_std,
            "processed_factor_name": processed_factor_name,
            "processed_factor_value": standardized,
            "label_name": group["label_name"],
            "label_value": group["label_value"],
            "label_start_date": group["label_start_date"],
            "label_end_date": group["label_end_date"],
            "label_available_at": group["label_available_at"],
            "status": status,
            "reason": reason,
        }
    )
    stats = {
        "preprocessing_id": request.preprocessing_id,
        "parent_dataset_id": request.parent_dataset_id,
        "factor_date": factor_date,
        "observation_count": observation_count,
        "cross_section_median": median,
        "mad": mad,
        "robust_scale": robust_scale,
        "lower_bound": lower_bound,
        "upper_bound": upper_bound,
        "clipped_count": clipped_count,
        "clipped_ratio": clipped_count / observation_count,
        "winsorized_mean": winsorized_mean,
        "winsorized_std": winsorized_std,
        "processed_mean": processed_mean,
        "processed_std": processed_std,
        "status": status,
        "reason": reason,
    }
    return frame, stats


def _analysis_request(
    *,
    request: FactorPreprocessingRequest,
    analysis_id: str,
) -> FactorAnalysisRequest:
    return FactorAnalysisRequest(
        analysis_id=analysis_id,
        parent_dataset_id=request.parent_dataset_id,
        quantiles=request.quantiles,
        minimum_cross_section_size=request.minimum_cross_section_size,
        minimum_evaluated_dates=request.minimum_evaluated_dates,
        factor_higher_is_better=request.factor_higher_is_better,
        code_commit=request.code_commit,
    )


def _derived_bound(
    source: BoundFactorDataset,
    observations: pd.DataFrame,
) -> BoundFactorDataset:
    return BoundFactorDataset(
        manifest=source.manifest,
        manifest_path=source.manifest_path,
        observations_path=source.observations_path,
        observations=observations,
    )


def _comparison_frame(
    *,
    request: FactorPreprocessingRequest,
    raw: pd.DataFrame,
    processed: pd.DataFrame,
) -> pd.DataFrame:
    raw_columns = raw.loc[
        :,
        [
            "factor_date",
            "observation_count",
            "rank_ic",
            "high_minus_low_return",
            "preferred_minus_avoided_return",
        ],
    ].rename(
        columns={
            "rank_ic": "raw_rank_ic",
            "high_minus_low_return": "raw_high_minus_low_return",
            "preferred_minus_avoided_return": "raw_preferred_minus_avoided_return",
        }
    )
    processed_columns = processed.loc[
        :,
        [
            "factor_date",
            "observation_count",
            "rank_ic",
            "high_minus_low_return",
            "preferred_minus_avoided_return",
        ],
    ].rename(
        columns={
            "observation_count": "processed_observation_count",
            "rank_ic": "processed_rank_ic",
            "high_minus_low_return": "processed_high_minus_low_return",
            "preferred_minus_avoided_return": ("processed_preferred_minus_avoided_return"),
        }
    )
    comparison = raw_columns.merge(
        processed_columns,
        how="inner",
        on="factor_date",
        validate="one_to_one",
    )
    if not (comparison["observation_count"] == comparison["processed_observation_count"]).all():
        raise FactorPreprocessingError(
            "EVALUATION_CROSS_SECTION_MISMATCH",
            "Raw and processed evaluations used different daily observation counts.",
        )
    comparison = comparison.drop(columns="processed_observation_count")
    comparison.insert(0, "parent_dataset_id", request.parent_dataset_id)
    comparison.insert(0, "preprocessing_id", request.preprocessing_id)
    comparison["rank_ic_delta"] = comparison["processed_rank_ic"] - comparison["raw_rank_ic"]
    comparison["high_minus_low_delta"] = (
        comparison["processed_high_minus_low_return"] - comparison["raw_high_minus_low_return"]
    )
    comparison["preferred_minus_avoided_delta"] = (
        comparison["processed_preferred_minus_avoided_return"]
        - comparison["raw_preferred_minus_avoided_return"]
    )
    return comparison.loc[:, _COMPARISON_COLUMNS].sort_values(
        "factor_date",
        kind="stable",
    )


def _validate_computed(computed: _ComputedPreprocessing) -> None:
    _validate_processed_frame(
        computed.processed_observations,
        expected_rows=len(computed.processed_observations),
    )
    _validate_daily_stats_frame(
        computed.daily_stats,
        expected_rows=len(computed.daily_stats),
    )
    _validate_comparison_frame(
        computed.daily_comparison,
        expected_rows=len(computed.daily_comparison),
    )
    if computed.metrics.clipped_rows != int(computed.processed_observations["was_clipped"].sum()):
        raise FactorPreprocessingError(
            "CLIPPED_COUNT_MISMATCH",
            "Metrics clipped_rows does not match processed observations.",
        )


def _normalize_processed_dtypes(frame: pd.DataFrame) -> pd.DataFrame:
    normalized = frame.copy()
    float_columns = (
        "cross_section_median",
        "mad",
        "robust_scale",
        "lower_bound",
        "upper_bound",
        "winsorized_factor_value",
        "winsorized_mean",
        "winsorized_std",
        "processed_factor_value",
    )
    normalized = normalized.astype({column: "float64" for column in float_columns})
    normalized["status"] = normalized["status"].astype("string")
    normalized["reason"] = normalized["reason"].astype("string")
    return normalized


def _normalize_daily_stats_dtypes(frame: pd.DataFrame) -> pd.DataFrame:
    normalized = frame.copy()
    normalized["status"] = normalized["status"].astype("string")
    normalized["reason"] = normalized["reason"].astype("string")
    return normalized


def _validate_processed_frame(frame: pd.DataFrame, *, expected_rows: int) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_PROCESSED_COLUMNS,
        expected_rows=expected_rows,
        name="processed_observations",
    )
    if frame.duplicated(["preprocessing_id", "factor_date", "listing_id"]).any():
        raise FactorPreprocessingError(
            "DUPLICATE_PREPROCESSED_KEY",
            "Rows must be unique by preprocessing, date, and listing.",
        )
    processed = frame["status"] == DailyPreprocessingStatus.PROCESSED
    skipped = ~processed
    numeric = frame.loc[
        processed,
        [
            "winsorized_factor_value",
            "processed_factor_value",
            "winsorized_mean",
            "winsorized_std",
        ],
    ]
    if not numeric.map(np.isfinite).all().all():
        raise FactorPreprocessingError(
            "NON_FINITE_PREPROCESSED_VALUE",
            "Successful preprocessing rows must contain finite values.",
        )
    if frame.loc[skipped, "processed_factor_value"].notna().any():
        raise FactorPreprocessingError(
            "SKIPPED_DATE_HAS_PROCESSED_VALUE",
            "Skipped dates cannot contain standardized factor values.",
        )
    if frame.loc[processed, "reason"].notna().any() or frame.loc[skipped, "reason"].isna().any():
        raise FactorPreprocessingError(
            "INVALID_PREPROCESSING_REASON",
            "Processed rows need no reason and skipped rows require one.",
        )
    if (
        frame.loc[processed, "winsorized_factor_value"]
        < frame.loc[processed, "lower_bound"] - 1e-12
    ).any() or (
        frame.loc[processed, "winsorized_factor_value"]
        > frame.loc[processed, "upper_bound"] + 1e-12
    ).any():
        raise FactorPreprocessingError(
            "WINSORIZED_VALUE_OUTSIDE_BOUNDS",
            "Winsorized values must stay inside their daily bounds.",
        )


def _validate_daily_stats_frame(frame: pd.DataFrame, *, expected_rows: int) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_DAILY_STATS_COLUMNS,
        expected_rows=expected_rows,
        name="daily_preprocessing_stats",
    )
    if frame.duplicated(["preprocessing_id", "factor_date"]).any():
        raise FactorPreprocessingError(
            "DUPLICATE_PREPROCESSING_DATE",
            "Daily preprocessing statistics must be unique by date.",
        )
    processed = frame["status"] == DailyPreprocessingStatus.PROCESSED
    if not np.allclose(
        frame.loc[processed, "processed_mean"],
        0.0,
        atol=1e-10,
        rtol=0.0,
    ):
        raise FactorPreprocessingError(
            "PROCESSED_MEAN_NOT_ZERO",
            "Daily standardized means must be zero.",
        )
    if not np.allclose(
        frame.loc[processed, "processed_std"],
        1.0,
        atol=1e-10,
        rtol=0.0,
    ):
        raise FactorPreprocessingError(
            "PROCESSED_STD_NOT_ONE",
            "Daily standardized sample standard deviations must be one.",
        )
    if not frame["clipped_ratio"].between(0.0, 1.0).all():
        raise FactorPreprocessingError(
            "INVALID_CLIPPED_RATIO",
            "Daily clipped ratios must stay inside [0, 1].",
        )


def _validate_comparison_frame(frame: pd.DataFrame, *, expected_rows: int) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_COMPARISON_COLUMNS,
        expected_rows=expected_rows,
        name="daily_evaluation_comparison",
    )
    if frame.duplicated(["preprocessing_id", "factor_date"]).any():
        raise FactorPreprocessingError(
            "DUPLICATE_COMPARISON_DATE",
            "Daily comparison rows must be unique by date.",
        )
    numeric = frame.drop(columns=["preprocessing_id", "parent_dataset_id", "factor_date"])
    if not numeric.map(np.isfinite).all().all():
        raise FactorPreprocessingError(
            "NON_FINITE_COMPARISON",
            "Daily evaluation comparison must contain finite values.",
        )


def _validate_columns_and_rows(
    *,
    frame: pd.DataFrame,
    columns: tuple[str, ...],
    expected_rows: int,
    name: str,
) -> None:
    if tuple(frame.columns) != columns:
        raise FactorPreprocessingError(
            "INVALID_PREPROCESSING_COLUMNS",
            f"{name} expected {columns}, observed {tuple(frame.columns)}.",
        )
    if len(frame) != expected_rows:
        raise FactorPreprocessingError(
            "INVALID_PREPROCESSING_ROW_COUNT",
            f"{name} expected {expected_rows} rows, observed {len(frame)}.",
        )
    if frame.empty:
        raise FactorPreprocessingError(
            "EMPTY_PREPROCESSING_OUTPUT",
            f"{name} cannot be empty.",
        )


def _validate_round_trip(
    *,
    observations_path: Path,
    stats_path: Path,
    comparison_path: Path,
    summary_path: Path,
    expected: _ComputedPreprocessing,
) -> None:
    observed_frames = (
        (
            pd.read_parquet(observations_path, engine="pyarrow"),
            expected.processed_observations,
            "processed_observations",
        ),
        (
            pd.read_parquet(stats_path, engine="pyarrow"),
            expected.daily_stats,
            "daily_preprocessing_stats",
        ),
        (
            pd.read_parquet(comparison_path, engine="pyarrow"),
            expected.daily_comparison,
            "daily_evaluation_comparison",
        ),
    )
    for observed, source, name in observed_frames:
        if not observed.equals(source):
            raise FactorPreprocessingError(
                "PREPROCESSING_ROUND_TRIP_FAILED",
                f"{name} changed during Parquet round trip.",
            )
    observed_summary = FactorPreprocessingSummary.model_validate_json(
        summary_path.read_text(encoding="utf-8")
    )
    if observed_summary != expected.summary:
        raise FactorPreprocessingError(
            "PREPROCESSING_SUMMARY_ROUND_TRIP_FAILED",
            "Preprocessing summary changed during JSON round trip.",
        )


def _frame_manifest(
    *,
    root: Path,
    path: Path,
    frame: pd.DataFrame,
    date_column: str,
) -> FileManifest:
    return build_file_manifest(
        root=root,
        file_path=path,
        row_count=len(frame),
        schema_version="1",
        min_date=min(frame[date_column]),
        max_date=max(frame[date_column]),
    )


def _verify_file(root: Path, entry: FileManifest) -> None:
    try:
        actual = build_file_manifest(
            root=root,
            file_path=root / entry.relative_path,
            row_count=entry.row_count,
            schema_version=entry.schema_version,
            min_date=entry.min_date,
            max_date=entry.max_date,
        )
    except (FileNotFoundError, ValueError) as exc:
        raise FactorPreprocessingError(
            "PREPROCESSING_FILE_MISSING",
            f"Cannot verify {entry.relative_path}.",
        ) from exc
    if actual != entry:
        raise FactorPreprocessingError(
            "PREPROCESSING_FILE_CHANGED",
            f"Published preprocessing file changed: {entry.relative_path}",
        )


def _manifest_files(
    manifest: FactorPreprocessingManifest,
) -> tuple[FileManifest, ...]:
    return (
        manifest.processed_observations_file,
        manifest.daily_preprocessing_stats_file,
        manifest.daily_evaluation_comparison_file,
        manifest.summary_file,
    )


def _artifact_paths(artifact_dir: Path) -> dict[str, Path]:
    return {
        "observations": artifact_dir / "processed_observations.parquet",
        "stats": artifact_dir / "daily_preprocessing_stats.parquet",
        "comparison": artifact_dir / "daily_evaluation_comparison.parquet",
        "summary": artifact_dir / "preprocessing_summary.json",
    }


def _manifest_paths(
    output_root: Path,
    manifest: FactorPreprocessingManifest,
) -> dict[str, Path]:
    return {
        "observations": output_root / manifest.processed_observations_file.relative_path,
        "stats": output_root / manifest.daily_preprocessing_stats_file.relative_path,
        "comparison": output_root / manifest.daily_evaluation_comparison_file.relative_path,
        "summary": output_root / manifest.summary_file.relative_path,
    }


def _result(
    *,
    manifest: FactorPreprocessingManifest,
    manifest_path: Path,
    output_root: Path,
    idempotent_reuse: bool,
) -> FactorPreprocessingResult:
    paths = _manifest_paths(output_root, manifest)
    return FactorPreprocessingResult(
        manifest=manifest,
        manifest_path=manifest_path,
        processed_observations_path=paths["observations"],
        daily_stats_path=paths["stats"],
        daily_comparison_path=paths["comparison"],
        summary_path=paths["summary"],
        idempotent_reuse=idempotent_reuse,
    )


def _format_number(value: float) -> str:
    return f"{value:g}".replace(".", "p")


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware UTC.")
    if value.utcoffset() != timedelta(0):
        raise ValueError("Timestamp must use UTC.")
