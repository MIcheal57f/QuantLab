"""Evaluate one aligned factor with Rank IC and deterministic quantile returns."""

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
from ashare_quant.research.factor_dataset import (
    BoundFactorDataset,
    bound_factor_metadata,
    load_bound_factor_dataset,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_RANK_METHOD = "average"
_QUANTILE_TIE_BREAK = "factor_value_ascending_then_listing_id_ascending"
_RANKED_COLUMNS = (
    "analysis_id",
    "parent_dataset_id",
    "factor_date",
    "listing_id",
    "symbol",
    "factor_name",
    "factor_value",
    "factor_rank",
    "label_name",
    "label_value",
    "label_rank",
    "quantile",
)
_DAILY_METRIC_COLUMNS = (
    "analysis_id",
    "parent_dataset_id",
    "factor_date",
    "factor_name",
    "label_name",
    "observation_count",
    "distinct_factor_values",
    "distinct_label_values",
    "rank_ic",
    "low_quantile_mean_return",
    "high_quantile_mean_return",
    "high_minus_low_return",
    "preferred_minus_avoided_return",
)
_DAILY_QUANTILE_COLUMNS = (
    "analysis_id",
    "parent_dataset_id",
    "factor_date",
    "factor_name",
    "label_name",
    "quantile",
    "observation_count",
    "mean_return",
    "median_return",
    "std_return",
    "min_return",
    "max_return",
)
_QUANTILE_SUMMARY_COLUMNS = (
    "analysis_id",
    "parent_dataset_id",
    "factor_name",
    "label_name",
    "quantile",
    "evaluated_dates",
    "observation_rows",
    "mean_daily_return",
    "std_daily_return",
    "positive_day_ratio",
    "pooled_mean_return",
)
_DAILY_STATUS_COLUMNS = (
    "analysis_id",
    "parent_dataset_id",
    "factor_date",
    "observation_count",
    "distinct_factor_values",
    "distinct_label_values",
    "status",
    "reason",
)


class FactorAnalysisError(RuntimeError):
    """Stable failure raised when a factor evaluation cannot be trusted."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class DailyEvaluationStatus(StrEnum):
    """Whether one factor-date cross-section entered the evaluation."""

    EVALUATED = "EVALUATED"
    SKIPPED = "SKIPPED"


class FactorAnalysisRequest(BaseModel):
    """Configuration identity for one immutable factor-analysis artifact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    analysis_id: str = Field(pattern=_SAFE_ID)
    parent_dataset_id: str = Field(pattern=_SAFE_ID)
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


class ParentFactorDatasetReference(BaseModel):
    """Exact M2A identity used by one factor analysis."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    observations_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


ParentMomentumDatasetReference = ParentFactorDatasetReference


class FactorAnalysisMetrics(BaseModel):
    """Coverage facts recorded for one factor-analysis publication."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_observation_rows: PositiveInt
    source_dates: PositiveInt
    evaluated_dates: PositiveInt
    skipped_dates: NonNegativeInt
    ranked_observation_rows: PositiveInt
    daily_metric_rows: PositiveInt
    daily_quantile_rows: PositiveInt
    quantile_summary_rows: PositiveInt
    factor_name: str = Field(min_length=1, max_length=128)
    label_name: str = Field(min_length=1, max_length=128)
    analysis_start: date
    analysis_end: date


class FactorAnalysisSummary(BaseModel):
    """Compact signal-quality results, without annualization."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    analysis_id: str = Field(pattern=_SAFE_ID)
    parent_dataset_id: str = Field(pattern=_SAFE_ID)
    factor_name: str
    label_name: str
    evaluated_dates: PositiveInt
    skipped_dates: NonNegativeInt
    rank_ic_mean: float
    rank_ic_std: float
    rank_icir_unannualized: float | None
    rank_ic_positive_ratio: float = Field(ge=0.0, le=1.0)
    high_minus_low_mean_return: float
    preferred_minus_avoided_mean_return: float
    preferred_minus_avoided_positive_ratio: float = Field(ge=0.0, le=1.0)

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )


class FactorAnalysisManifest(BaseModel):
    """Immutable M2B identity and all published analysis files."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    analysis_schema_version: str = "1"
    created_at: datetime
    request: FactorAnalysisRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_dataset: ParentFactorDatasetReference
    rank_method: str = _RANK_METHOD
    quantile_tie_break: str = _QUANTILE_TIE_BREAK
    ranked_observations_file: FileManifest
    daily_metrics_file: FileManifest
    daily_quantile_returns_file: FileManifest
    quantile_summary_file: FileManifest
    daily_status_file: FileManifest
    summary_file: FileManifest
    metrics: FactorAnalysisMetrics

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
class FactorAnalysisResult:
    """Published M2B files and whether an existing artifact was reused."""

    manifest: FactorAnalysisManifest
    manifest_path: Path
    ranked_observations_path: Path
    daily_metrics_path: Path
    daily_quantile_returns_path: Path
    quantile_summary_path: Path
    daily_status_path: Path
    summary_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class FactorEvaluationTables:
    """In-memory factor evaluation shared by publication and preprocessing."""

    ranked_observations: pd.DataFrame
    daily_metrics: pd.DataFrame
    daily_quantile_returns: pd.DataFrame
    quantile_summary: pd.DataFrame
    daily_status: pd.DataFrame
    summary: FactorAnalysisSummary
    metrics: FactorAnalysisMetrics


class FactorAnalysisBuilder:
    """Verify one M2A dataset, evaluate it, and publish immutable M2B outputs."""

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

    def build(self, request: FactorAnalysisRequest) -> FactorAnalysisResult:
        """Compute or safely reuse one factor analysis."""

        bound = load_bound_factor_dataset(
            dataset_root=self.dataset_root,
            dataset_id=request.parent_dataset_id,
        )
        metadata = bound_factor_metadata(bound)
        if metadata is not None and request.factor_higher_is_better != metadata.higher_is_better:
            raise FactorAnalysisError(
                "FACTOR_DIRECTION_MISMATCH",
                "Analysis direction does not match the registered factor metadata.",
            )
        parent = build_parent_factor_reference(bound)
        analysis_dir = self.output_root / "factor_analyses" / request.analysis_id
        manifest_path = analysis_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                manifest_path=manifest_path,
                request=request,
                parent=parent,
            )
        if analysis_dir.exists():
            raise FactorAnalysisError(
                "PARTIAL_FACTOR_ANALYSIS_EXISTS",
                f"Analysis directory exists without a manifest: {analysis_dir}",
            )

        computed = compute_factor_evaluation(request=request, bound=bound)
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="factor-analysis-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.analysis_id
            staged.mkdir()
            ranked_path = staged / "ranked_observations.parquet"
            daily_metrics_path = staged / "daily_metrics.parquet"
            daily_quantile_path = staged / "daily_quantile_returns.parquet"
            quantile_summary_path = staged / "quantile_summary.parquet"
            daily_status_path = staged / "daily_status.parquet"
            summary_path = staged / "analysis_summary.json"
            computed.ranked_observations.to_parquet(ranked_path, engine="pyarrow", index=False)
            computed.daily_metrics.to_parquet(
                daily_metrics_path,
                engine="pyarrow",
                index=False,
            )
            computed.daily_quantile_returns.to_parquet(
                daily_quantile_path,
                engine="pyarrow",
                index=False,
            )
            computed.quantile_summary.to_parquet(
                quantile_summary_path,
                engine="pyarrow",
                index=False,
            )
            computed.daily_status.to_parquet(
                daily_status_path,
                engine="pyarrow",
                index=False,
            )
            summary_path.write_text(
                computed.summary.canonical_json() + "\n",
                encoding="utf-8",
                newline="\n",
            )
            _validate_round_trip(
                ranked_path=ranked_path,
                daily_metrics_path=daily_metrics_path,
                daily_quantile_path=daily_quantile_path,
                quantile_summary_path=quantile_summary_path,
                daily_status_path=daily_status_path,
                summary_path=summary_path,
                expected=computed,
            )
            analysis_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(analysis_dir)

        paths = _analysis_paths(analysis_dir)
        manifest = FactorAnalysisManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_dataset=parent,
            ranked_observations_file=_frame_manifest(
                root=self.output_root,
                path=paths["ranked"],
                frame=computed.ranked_observations,
            ),
            daily_metrics_file=_frame_manifest(
                root=self.output_root,
                path=paths["daily_metrics"],
                frame=computed.daily_metrics,
            ),
            daily_quantile_returns_file=_frame_manifest(
                root=self.output_root,
                path=paths["daily_quantile"],
                frame=computed.daily_quantile_returns,
            ),
            quantile_summary_file=build_file_manifest(
                root=self.output_root,
                file_path=paths["quantile_summary"],
                row_count=len(computed.quantile_summary),
                schema_version="1",
            ),
            daily_status_file=_frame_manifest(
                root=self.output_root,
                path=paths["daily_status"],
                frame=computed.daily_status,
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
        request: FactorAnalysisRequest,
        parent: ParentFactorDatasetReference,
    ) -> FactorAnalysisResult:
        manifest = read_factor_analysis_manifest(manifest_path)
        if manifest.request != request or manifest.parent_dataset != parent:
            raise FactorAnalysisError(
                "FACTOR_ANALYSIS_ID_CONFLICT",
                "analysis_id already belongs to different inputs or parameters.",
            )
        for entry in _manifest_files(manifest):
            _verify_file(self.output_root, entry)
        paths = _manifest_paths(self.output_root, manifest)
        _validate_ranked_frame(
            pd.read_parquet(paths["ranked"]),
            expected_rows=manifest.metrics.ranked_observation_rows,
            quantiles=request.quantiles,
        )
        _validate_daily_metrics_frame(
            pd.read_parquet(paths["daily_metrics"]),
            expected_rows=manifest.metrics.daily_metric_rows,
        )
        _validate_daily_quantile_frame(
            pd.read_parquet(paths["daily_quantile"]),
            expected_rows=manifest.metrics.daily_quantile_rows,
            quantiles=request.quantiles,
        )
        _validate_quantile_summary_frame(
            pd.read_parquet(paths["quantile_summary"]),
            expected_rows=manifest.metrics.quantile_summary_rows,
            quantiles=request.quantiles,
        )
        _validate_daily_status_frame(
            pd.read_parquet(paths["daily_status"]),
            expected_rows=manifest.metrics.source_dates,
        )
        FactorAnalysisSummary.model_validate_json(paths["summary"].read_text(encoding="utf-8"))
        return _result(
            manifest=manifest,
            manifest_path=manifest_path,
            output_root=self.output_root,
            idempotent_reuse=True,
        )


def read_factor_analysis_manifest(source: Path) -> FactorAnalysisManifest:
    """Load a strict M2B manifest."""

    return FactorAnalysisManifest.model_validate_json(source.read_text(encoding="utf-8"))


def compute_factor_evaluation(
    *,
    request: FactorAnalysisRequest,
    bound: BoundFactorDataset,
) -> FactorEvaluationTables:
    """Evaluate one verified or derived observation frame without publishing it."""

    observations = bound.observations.copy()
    dataset_ids = tuple(sorted(observations["dataset_id"].unique()))
    if dataset_ids != (request.parent_dataset_id,):
        raise FactorAnalysisError(
            "PARENT_DATASET_ID_MISMATCH",
            f"Observations contain {dataset_ids}, expected {request.parent_dataset_id}.",
        )
    factor_names = tuple(sorted(observations["factor_name"].unique()))
    label_names = tuple(sorted(observations["label_name"].unique()))
    if len(factor_names) != 1 or len(label_names) != 1:
        raise FactorAnalysisError(
            "MULTIPLE_FACTOR_OR_LABEL_NAMES",
            "M2B expects exactly one factor and one label in the parent dataset.",
        )
    if not observations["factor_value"].map(np.isfinite).all():
        raise FactorAnalysisError("NON_FINITE_FACTOR_INPUT", "Factor values must be finite.")
    if not observations["label_value"].map(np.isfinite).all():
        raise FactorAnalysisError("NON_FINITE_LABEL_INPUT", "Label values must be finite.")

    ranked_parts: list[pd.DataFrame] = []
    daily_metric_rows: list[dict[str, object]] = []
    daily_quantile_rows: list[dict[str, object]] = []
    status_rows: list[dict[str, object]] = []
    for factor_date, group in observations.groupby("factor_date", sort=True):
        observation_count = len(group)
        distinct_factor_values = int(group["factor_value"].nunique())
        distinct_label_values = int(group["label_value"].nunique())
        reason = _skip_reason(
            observation_count=observation_count,
            distinct_factor_values=distinct_factor_values,
            distinct_label_values=distinct_label_values,
            minimum_cross_section_size=request.minimum_cross_section_size,
        )
        status_rows.append(
            {
                "analysis_id": request.analysis_id,
                "parent_dataset_id": request.parent_dataset_id,
                "factor_date": factor_date,
                "observation_count": observation_count,
                "distinct_factor_values": distinct_factor_values,
                "distinct_label_values": distinct_label_values,
                "status": (
                    DailyEvaluationStatus.SKIPPED
                    if reason is not None
                    else DailyEvaluationStatus.EVALUATED
                ),
                "reason": reason,
            }
        )
        if reason is not None:
            continue

        ranked = _rank_and_quantize(
            request=request,
            group=group,
        )
        ranked_parts.append(ranked)
        rank_ic = float(ranked["factor_rank"].corr(ranked["label_rank"]))
        if not np.isfinite(rank_ic):
            raise FactorAnalysisError(
                "NON_FINITE_RANK_IC",
                f"Rank IC is not finite for {factor_date}.",
            )
        quantile_means: dict[int, float] = {}
        for quantile, quantile_group in ranked.groupby("quantile", sort=True):
            returns = quantile_group["label_value"]
            quantile_means[int(quantile)] = float(returns.mean())
            daily_quantile_rows.append(
                {
                    "analysis_id": request.analysis_id,
                    "parent_dataset_id": request.parent_dataset_id,
                    "factor_date": factor_date,
                    "factor_name": factor_names[0],
                    "label_name": label_names[0],
                    "quantile": int(quantile),
                    "observation_count": len(quantile_group),
                    "mean_return": float(returns.mean()),
                    "median_return": float(returns.median()),
                    "std_return": float(returns.std(ddof=1)),
                    "min_return": float(returns.min()),
                    "max_return": float(returns.max()),
                }
            )
        low_return = quantile_means[1]
        high_return = quantile_means[request.quantiles]
        high_minus_low = high_return - low_return
        preferred_spread = high_minus_low if request.factor_higher_is_better else -high_minus_low
        daily_metric_rows.append(
            {
                "analysis_id": request.analysis_id,
                "parent_dataset_id": request.parent_dataset_id,
                "factor_date": factor_date,
                "factor_name": factor_names[0],
                "label_name": label_names[0],
                "observation_count": observation_count,
                "distinct_factor_values": distinct_factor_values,
                "distinct_label_values": distinct_label_values,
                "rank_ic": rank_ic,
                "low_quantile_mean_return": low_return,
                "high_quantile_mean_return": high_return,
                "high_minus_low_return": high_minus_low,
                "preferred_minus_avoided_return": preferred_spread,
            }
        )

    daily_status = pd.DataFrame(status_rows, columns=_DAILY_STATUS_COLUMNS)
    if len(daily_metric_rows) < request.minimum_evaluated_dates:
        raise FactorAnalysisError(
            "INSUFFICIENT_EVALUATED_DATES",
            f"Only {len(daily_metric_rows)} dates passed; "
            f"{request.minimum_evaluated_dates} are required.",
        )
    ranked_observations = pd.concat(ranked_parts, ignore_index=True).loc[
        :,
        _RANKED_COLUMNS,
    ]
    daily_metrics = pd.DataFrame(daily_metric_rows, columns=_DAILY_METRIC_COLUMNS)
    daily_quantile_returns = pd.DataFrame(
        daily_quantile_rows,
        columns=_DAILY_QUANTILE_COLUMNS,
    )
    quantile_summary = _quantile_summary(
        request=request,
        ranked=ranked_observations,
        daily_quantiles=daily_quantile_returns,
    )
    summary = _analysis_summary(
        request=request,
        daily_metrics=daily_metrics,
        skipped_dates=int((daily_status["status"] == DailyEvaluationStatus.SKIPPED).sum()),
    )
    metrics = FactorAnalysisMetrics(
        source_observation_rows=len(observations),
        source_dates=observations["factor_date"].nunique(),
        evaluated_dates=len(daily_metrics),
        skipped_dates=len(daily_status) - len(daily_metrics),
        ranked_observation_rows=len(ranked_observations),
        daily_metric_rows=len(daily_metrics),
        daily_quantile_rows=len(daily_quantile_returns),
        quantile_summary_rows=len(quantile_summary),
        factor_name=factor_names[0],
        label_name=label_names[0],
        analysis_start=min(observations["factor_date"]),
        analysis_end=max(observations["factor_date"]),
    )
    computed = FactorEvaluationTables(
        ranked_observations=ranked_observations,
        daily_metrics=daily_metrics,
        daily_quantile_returns=daily_quantile_returns,
        quantile_summary=quantile_summary,
        daily_status=daily_status,
        summary=summary,
        metrics=metrics,
    )
    _validate_computed(computed, request=request)
    return computed


def _skip_reason(
    *,
    observation_count: int,
    distinct_factor_values: int,
    distinct_label_values: int,
    minimum_cross_section_size: int,
) -> str | None:
    if observation_count < minimum_cross_section_size:
        return "INSUFFICIENT_CROSS_SECTION"
    if distinct_factor_values < 2:
        return "CONSTANT_FACTOR"
    if distinct_label_values < 2:
        return "CONSTANT_LABEL"
    return None


def _rank_and_quantize(
    *,
    request: FactorAnalysisRequest,
    group: pd.DataFrame,
) -> pd.DataFrame:
    ranked = group.loc[
        :,
        [
            "factor_date",
            "listing_id",
            "symbol",
            "factor_name",
            "factor_value",
            "label_name",
            "label_value",
        ],
    ].copy()
    ranked["factor_rank"] = ranked["factor_value"].rank(method=_RANK_METHOD)
    ranked["label_rank"] = ranked["label_value"].rank(method=_RANK_METHOD)
    ranked = ranked.sort_values(
        ["factor_value", "listing_id"],
        kind="stable",
    ).reset_index(drop=True)
    ranked["quantile"] = (
        np.arange(len(ranked), dtype=np.int64) * request.quantiles // len(ranked)
    ) + 1
    ranked.insert(0, "parent_dataset_id", request.parent_dataset_id)
    ranked.insert(0, "analysis_id", request.analysis_id)
    return ranked.loc[:, _RANKED_COLUMNS]


def _quantile_summary(
    *,
    request: FactorAnalysisRequest,
    ranked: pd.DataFrame,
    daily_quantiles: pd.DataFrame,
) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for quantile in range(1, request.quantiles + 1):
        daily = daily_quantiles.loc[daily_quantiles["quantile"] == quantile]
        pooled = ranked.loc[ranked["quantile"] == quantile, "label_value"]
        rows.append(
            {
                "analysis_id": request.analysis_id,
                "parent_dataset_id": request.parent_dataset_id,
                "factor_name": ranked["factor_name"].iloc[0],
                "label_name": ranked["label_name"].iloc[0],
                "quantile": quantile,
                "evaluated_dates": len(daily),
                "observation_rows": len(pooled),
                "mean_daily_return": float(daily["mean_return"].mean()),
                "std_daily_return": float(daily["mean_return"].std(ddof=1)),
                "positive_day_ratio": float((daily["mean_return"] > 0).mean()),
                "pooled_mean_return": float(pooled.mean()),
            }
        )
    return pd.DataFrame(rows, columns=_QUANTILE_SUMMARY_COLUMNS)


def _analysis_summary(
    *,
    request: FactorAnalysisRequest,
    daily_metrics: pd.DataFrame,
    skipped_dates: int,
) -> FactorAnalysisSummary:
    rank_ic_mean = float(daily_metrics["rank_ic"].mean())
    rank_ic_std = float(daily_metrics["rank_ic"].std(ddof=1))
    rank_icir = None if rank_ic_std == 0.0 else rank_ic_mean / rank_ic_std
    preferred = daily_metrics["preferred_minus_avoided_return"]
    return FactorAnalysisSummary(
        analysis_id=request.analysis_id,
        parent_dataset_id=request.parent_dataset_id,
        factor_name=daily_metrics["factor_name"].iloc[0],
        label_name=daily_metrics["label_name"].iloc[0],
        evaluated_dates=len(daily_metrics),
        skipped_dates=skipped_dates,
        rank_ic_mean=rank_ic_mean,
        rank_ic_std=rank_ic_std,
        rank_icir_unannualized=rank_icir,
        rank_ic_positive_ratio=float((daily_metrics["rank_ic"] > 0).mean()),
        high_minus_low_mean_return=float(daily_metrics["high_minus_low_return"].mean()),
        preferred_minus_avoided_mean_return=float(preferred.mean()),
        preferred_minus_avoided_positive_ratio=float((preferred > 0).mean()),
    )


def _validate_computed(
    computed: FactorEvaluationTables,
    *,
    request: FactorAnalysisRequest,
) -> None:
    _validate_ranked_frame(
        computed.ranked_observations,
        expected_rows=len(computed.ranked_observations),
        quantiles=request.quantiles,
    )
    _validate_daily_metrics_frame(
        computed.daily_metrics,
        expected_rows=len(computed.daily_metrics),
    )
    _validate_daily_quantile_frame(
        computed.daily_quantile_returns,
        expected_rows=len(computed.daily_quantile_returns),
        quantiles=request.quantiles,
    )
    _validate_quantile_summary_frame(
        computed.quantile_summary,
        expected_rows=len(computed.quantile_summary),
        quantiles=request.quantiles,
    )
    _validate_daily_status_frame(
        computed.daily_status,
        expected_rows=len(computed.daily_status),
    )


def _validate_ranked_frame(
    frame: pd.DataFrame,
    *,
    expected_rows: int,
    quantiles: int,
) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_RANKED_COLUMNS,
        expected_rows=expected_rows,
        name="ranked_observations",
    )
    if frame.duplicated(["analysis_id", "factor_date", "listing_id"]).any():
        raise FactorAnalysisError(
            "DUPLICATE_RANKED_KEY",
            "Ranked observations must be unique by analysis, date, and listing.",
        )
    if (
        not frame[["factor_value", "factor_rank", "label_value", "label_rank"]]
        .map(np.isfinite)
        .all()
        .all()
    ):
        raise FactorAnalysisError(
            "NON_FINITE_RANKED_VALUE",
            "Ranked observations contain non-finite values.",
        )
    if set(frame["quantile"].unique()) != set(range(1, quantiles + 1)):
        raise FactorAnalysisError(
            "INCOMPLETE_QUANTILES",
            "Every configured quantile must appear in ranked observations.",
        )
    sizes = frame.groupby(["factor_date", "quantile"]).size()
    per_date_spread = sizes.groupby(level="factor_date").agg(
        lambda values: int(values.max() - values.min())
    )
    if (per_date_spread > 1).any():
        raise FactorAnalysisError(
            "UNBALANCED_QUANTILES",
            "Daily quantile sizes cannot differ by more than one observation.",
        )


def _validate_daily_metrics_frame(frame: pd.DataFrame, *, expected_rows: int) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_DAILY_METRIC_COLUMNS,
        expected_rows=expected_rows,
        name="daily_metrics",
    )
    if frame.duplicated(["analysis_id", "factor_date"]).any():
        raise FactorAnalysisError(
            "DUPLICATE_DAILY_METRIC_KEY",
            "Daily metrics must be unique by analysis and date.",
        )
    numeric = frame.select_dtypes(include=[np.number])
    if not numeric.map(np.isfinite).all().all():
        raise FactorAnalysisError(
            "NON_FINITE_DAILY_METRIC",
            "Daily metrics contain non-finite values.",
        )
    if not frame["rank_ic"].between(-1.0, 1.0).all():
        raise FactorAnalysisError("RANK_IC_OUT_OF_RANGE", "Rank IC must be within [-1, 1].")


def _validate_daily_quantile_frame(
    frame: pd.DataFrame,
    *,
    expected_rows: int,
    quantiles: int,
) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_DAILY_QUANTILE_COLUMNS,
        expected_rows=expected_rows,
        name="daily_quantile_returns",
    )
    if frame.duplicated(["analysis_id", "factor_date", "quantile"]).any():
        raise FactorAnalysisError(
            "DUPLICATE_DAILY_QUANTILE_KEY",
            "Daily quantile rows must be unique by analysis, date, and quantile.",
        )
    if not (frame.groupby("factor_date")["quantile"].nunique() == quantiles).all():
        raise FactorAnalysisError(
            "MISSING_DAILY_QUANTILE",
            "Every evaluated date must contain every configured quantile.",
        )
    numeric = frame.select_dtypes(include=[np.number])
    if not numeric.map(np.isfinite).all().all():
        raise FactorAnalysisError(
            "NON_FINITE_QUANTILE_RETURN",
            "Daily quantile returns contain non-finite values.",
        )


def _validate_quantile_summary_frame(
    frame: pd.DataFrame,
    *,
    expected_rows: int,
    quantiles: int,
) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_QUANTILE_SUMMARY_COLUMNS,
        expected_rows=expected_rows,
        name="quantile_summary",
    )
    if list(frame["quantile"]) != list(range(1, quantiles + 1)):
        raise FactorAnalysisError(
            "INVALID_QUANTILE_SUMMARY_ORDER",
            "Quantile summary must contain one ordered row per quantile.",
        )
    numeric = frame.select_dtypes(include=[np.number])
    if not numeric.map(np.isfinite).all().all():
        raise FactorAnalysisError(
            "NON_FINITE_QUANTILE_SUMMARY",
            "Quantile summary contains non-finite values.",
        )


def _validate_daily_status_frame(frame: pd.DataFrame, *, expected_rows: int) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_DAILY_STATUS_COLUMNS,
        expected_rows=expected_rows,
        name="daily_status",
    )
    if frame.duplicated(["analysis_id", "factor_date"]).any():
        raise FactorAnalysisError(
            "DUPLICATE_DAILY_STATUS_KEY",
            "Daily status must be unique by analysis and date.",
        )
    allowed = {status.value for status in DailyEvaluationStatus}
    if not set(frame["status"]).issubset(allowed):
        raise FactorAnalysisError(
            "INVALID_DAILY_STATUS",
            "Daily status contains an unsupported value.",
        )
    evaluated = frame["status"] == DailyEvaluationStatus.EVALUATED
    if frame.loc[evaluated, "reason"].notna().any() or frame.loc[~evaluated, "reason"].isna().any():
        raise FactorAnalysisError(
            "INVALID_DAILY_STATUS_REASON",
            "Evaluated dates require no reason; skipped dates require one reason.",
        )


def _validate_columns_and_rows(
    *,
    frame: pd.DataFrame,
    columns: tuple[str, ...],
    expected_rows: int,
    name: str,
) -> None:
    if tuple(frame.columns) != columns:
        raise FactorAnalysisError(
            "INVALID_FACTOR_ANALYSIS_COLUMNS",
            f"{name} expected {columns}, observed {tuple(frame.columns)}.",
        )
    if len(frame) != expected_rows:
        raise FactorAnalysisError(
            "INVALID_FACTOR_ANALYSIS_ROW_COUNT",
            f"{name} expected {expected_rows} rows, observed {len(frame)}.",
        )
    if frame.empty:
        raise FactorAnalysisError("EMPTY_FACTOR_ANALYSIS_OUTPUT", f"{name} cannot be empty.")


def _validate_round_trip(
    *,
    ranked_path: Path,
    daily_metrics_path: Path,
    daily_quantile_path: Path,
    quantile_summary_path: Path,
    daily_status_path: Path,
    summary_path: Path,
    expected: FactorEvaluationTables,
) -> None:
    observed_frames = (
        (
            pd.read_parquet(ranked_path),
            expected.ranked_observations,
            "ranked_observations",
        ),
        (
            pd.read_parquet(daily_metrics_path),
            expected.daily_metrics,
            "daily_metrics",
        ),
        (
            pd.read_parquet(daily_quantile_path),
            expected.daily_quantile_returns,
            "daily_quantile_returns",
        ),
        (
            pd.read_parquet(quantile_summary_path),
            expected.quantile_summary,
            "quantile_summary",
        ),
        (
            pd.read_parquet(daily_status_path),
            expected.daily_status,
            "daily_status",
        ),
    )
    for observed, source, name in observed_frames:
        if not observed.equals(source):
            raise FactorAnalysisError(
                "FACTOR_ANALYSIS_ROUND_TRIP_FAILED",
                f"{name} changed during Parquet round trip.",
            )
    observed_summary = FactorAnalysisSummary.model_validate_json(
        summary_path.read_text(encoding="utf-8")
    )
    if observed_summary != expected.summary:
        raise FactorAnalysisError(
            "FACTOR_ANALYSIS_ROUND_TRIP_FAILED",
            "analysis_summary changed during JSON round trip.",
        )


def build_parent_factor_reference(
    bound: BoundFactorDataset,
) -> ParentFactorDatasetReference:
    """Return the immutable identity of one verified factor dataset."""

    return ParentFactorDatasetReference(
        dataset_id=bound.manifest.request.dataset_id,
        manifest_sha256=_sha256_file(bound.manifest_path),
        manifest_content_hash=bound.manifest.content_hash(),
        request_hash=bound.manifest.request_hash,
        observations_sha256=bound.manifest.observations_file.sha256,
    )


build_parent_momentum_reference = build_parent_factor_reference


def _frame_manifest(
    *,
    root: Path,
    path: Path,
    frame: pd.DataFrame,
) -> FileManifest:
    return build_file_manifest(
        root=root,
        file_path=path,
        row_count=len(frame),
        schema_version="1",
        min_date=min(frame["factor_date"]),
        max_date=max(frame["factor_date"]),
    )


def _manifest_files(manifest: FactorAnalysisManifest) -> tuple[FileManifest, ...]:
    return (
        manifest.ranked_observations_file,
        manifest.daily_metrics_file,
        manifest.daily_quantile_returns_file,
        manifest.quantile_summary_file,
        manifest.daily_status_file,
        manifest.summary_file,
    )


def _analysis_paths(analysis_dir: Path) -> dict[str, Path]:
    return {
        "ranked": analysis_dir / "ranked_observations.parquet",
        "daily_metrics": analysis_dir / "daily_metrics.parquet",
        "daily_quantile": analysis_dir / "daily_quantile_returns.parquet",
        "quantile_summary": analysis_dir / "quantile_summary.parquet",
        "daily_status": analysis_dir / "daily_status.parquet",
        "summary": analysis_dir / "analysis_summary.json",
    }


def _manifest_paths(
    output_root: Path,
    manifest: FactorAnalysisManifest,
) -> dict[str, Path]:
    return {
        "ranked": output_root / manifest.ranked_observations_file.relative_path,
        "daily_metrics": output_root / manifest.daily_metrics_file.relative_path,
        "daily_quantile": output_root / manifest.daily_quantile_returns_file.relative_path,
        "quantile_summary": output_root / manifest.quantile_summary_file.relative_path,
        "daily_status": output_root / manifest.daily_status_file.relative_path,
        "summary": output_root / manifest.summary_file.relative_path,
    }


def _result(
    *,
    manifest: FactorAnalysisManifest,
    manifest_path: Path,
    output_root: Path,
    idempotent_reuse: bool,
) -> FactorAnalysisResult:
    paths = _manifest_paths(output_root, manifest)
    return FactorAnalysisResult(
        manifest=manifest,
        manifest_path=manifest_path,
        ranked_observations_path=paths["ranked"],
        daily_metrics_path=paths["daily_metrics"],
        daily_quantile_returns_path=paths["daily_quantile"],
        quantile_summary_path=paths["quantile_summary"],
        daily_status_path=paths["daily_status"],
        summary_path=paths["summary"],
        idempotent_reuse=idempotent_reuse,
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
        raise FactorAnalysisError(
            "FACTOR_ANALYSIS_FILE_MISSING",
            f"Cannot verify {entry.relative_path}.",
        ) from exc
    if actual != entry:
        raise FactorAnalysisError(
            "FACTOR_ANALYSIS_FILE_CHANGED",
            f"Published factor-analysis file changed: {entry.relative_path}",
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
