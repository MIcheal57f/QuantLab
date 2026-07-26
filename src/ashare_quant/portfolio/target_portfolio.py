"""Build immutable multi-factor scores and target portfolio weights."""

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
from typing import Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.research.factor_dataset import (
    BoundFactorSignals,
    FactorDatasetManifest,
    load_bound_factor_signals,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_MAD_SCALE = 1.4826
_ZSCORE_DDOF = 1
_COMPONENT_COLUMNS = (
    "target_portfolio_id",
    "factor_date",
    "listing_id",
    "symbol",
    "sample_id",
    "dataset_id",
    "factor_name",
    "raw_factor_value",
    "winsorized_factor_value",
    "standardized_factor_value",
    "higher_is_better",
    "direction_multiplier",
    "input_weight",
    "normalized_weight",
    "directed_factor_value",
    "weighted_score_component",
    "factor_available_at",
)
_SCORE_COLUMNS = (
    "target_portfolio_id",
    "factor_date",
    "listing_id",
    "symbol",
    "sample_id",
    "factor_count",
    "composite_score",
    "score_rank",
    "is_rebalance_date",
    "selected",
    "score_available_at",
)
_TARGET_COLUMNS = (
    "target_portfolio_id",
    "rebalance_date",
    "listing_id",
    "symbol",
    "score_rank",
    "composite_score",
    "target_weight",
    "score_available_at",
)
_SUMMARY_COLUMNS = (
    "target_portfolio_id",
    "factor_date",
    "common_instrument_count",
    "is_rebalance_date",
    "selected_count",
    "invested_weight",
    "cash_reserve_weight",
    "status",
    "reason",
)


class TargetPortfolioError(RuntimeError):
    """Stable failure raised when a target portfolio cannot be trusted."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class RebalanceStatus(StrEnum):
    GENERATED = "GENERATED"
    NOT_SCHEDULED = "NOT_SCHEDULED"
    SKIPPED = "SKIPPED"


class FactorScoreInput(BaseModel):
    """One verified factor dataset, score direction, and relative weight."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_id: str = Field(pattern=_SAFE_ID)
    weight: float = Field(gt=0.0, le=1_000_000.0)
    higher_is_better: bool


class TargetPortfolioRequest(BaseModel):
    """Configuration identity for label-free scoring and target weights."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target_portfolio_id: str = Field(pattern=_SAFE_ID)
    factor_inputs: tuple[FactorScoreInput, ...] = Field(min_length=2, max_length=20)
    analysis_start: date
    analysis_end: date
    mad_multiplier: float = Field(default=3.0, gt=0.0, le=20.0)
    epsilon: float = Field(default=1e-12, gt=0.0, le=1e-3)
    top_n: PositiveInt
    minimum_aligned_instruments: PositiveInt
    rebalance_interval_sessions: PositiveInt = 5
    cash_reserve_weight: float = Field(default=0.05, ge=0.0, lt=1.0)
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.analysis_end < self.analysis_start:
            raise ValueError("analysis_end cannot precede analysis_start.")
        identifiers = [item.dataset_id for item in self.factor_inputs]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("factor_inputs must use unique dataset_id values.")
        if self.top_n > self.minimum_aligned_instruments:
            raise ValueError("top_n cannot exceed minimum_aligned_instruments.")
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


class ParentFactorSignalReference(BaseModel):
    """Immutable identity of one label-free factor input."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    factor_values_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    factor_name: str
    higher_is_better: bool
    input_weight: float = Field(gt=0.0)
    normalized_weight: float = Field(gt=0.0, le=1.0)


class TargetPortfolioMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    factor_sources: PositiveInt
    source_signal_rows: PositiveInt
    aligned_component_rows: PositiveInt
    scored_rows: PositiveInt
    common_factor_dates: PositiveInt
    generated_rebalance_dates: PositiveInt
    skipped_rebalance_dates: NonNegativeInt
    target_position_rows: PositiveInt
    top_n: PositiveInt
    analysis_start: date
    analysis_end: date


class TargetPortfolioManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_portfolio_schema_version: str = "1"
    created_at: datetime
    request: TargetPortfolioRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_factor_datasets: tuple[ParentFactorSignalReference, ...] = Field(min_length=2)
    preprocessing_method: str = "DAILY_MAD_WINSORIZE_ZSCORE_DDOF1"
    score_method: str = "DIRECTION_ADJUSTED_WEIGHTED_ZSCORE"
    selection_method: str = "COMPOSITE_DESC_LISTING_ID_ASC"
    weighting_method: str = "EQUAL_SELECTED_WITH_CASH_RESERVE"
    factor_score_components_file: FileManifest
    composite_scores_file: FileManifest
    target_positions_file: FileManifest
    rebalance_summary_file: FileManifest
    metrics: TargetPortfolioMetrics

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_utc(self.created_at)
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
        expected = tuple(item.dataset_id for item in self.request.factor_inputs)
        observed = tuple(item.dataset_id for item in self.parent_factor_datasets)
        if observed != expected:
            raise ValueError("parent_factor_datasets order does not match factor_inputs.")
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
class TargetPortfolioResult:
    manifest: TargetPortfolioManifest
    manifest_path: Path
    factor_score_components_path: Path
    composite_scores_path: Path
    target_positions_path: Path
    rebalance_summary_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundTargetPortfolio:
    """Verified M3A target positions and their label-free score rows."""

    manifest: TargetPortfolioManifest
    manifest_path: Path
    target_positions_path: Path
    target_positions: pd.DataFrame
    composite_scores_path: Path
    composite_scores: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _ComputedTargetPortfolio:
    components: pd.DataFrame
    scores: pd.DataFrame
    targets: pd.DataFrame
    summary: pd.DataFrame
    metrics: TargetPortfolioMetrics


class TargetPortfolioBuilder:
    """Load verified label-free factor signals and publish target weights."""

    def __init__(
        self,
        *,
        dataset_roots: tuple[Path, ...],
        output_root: Path,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not dataset_roots:
            raise ValueError("At least one factor dataset root is required.")
        self.dataset_roots = tuple(root.resolve() for root in dataset_roots)
        self.output_root = output_root.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def build(self, request: TargetPortfolioRequest) -> TargetPortfolioResult:
        sources = tuple(self._load_source(item.dataset_id) for item in request.factor_inputs)
        _validate_requested_directions(request=request, sources=sources)
        normalized_weights = _normalized_weights(request.factor_inputs)
        parents = tuple(
            _parent_reference(source, item, normalized_weights[item.dataset_id])
            for item, source in zip(request.factor_inputs, sources, strict=True)
        )
        artifact_dir = self.output_root / "target_portfolios" / request.target_portfolio_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(manifest_path=manifest_path, request=request, parents=parents)
        if artifact_dir.exists():
            raise TargetPortfolioError(
                "PARTIAL_TARGET_PORTFOLIO_EXISTS",
                f"Target portfolio directory exists without a manifest: {artifact_dir}",
            )
        computed = _compute_target_portfolio(
            request=request,
            sources=sources,
            normalized_weights=normalized_weights,
        )
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="target-portfolio-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.target_portfolio_id
            staged.mkdir()
            paths = _artifact_paths(staged)
            computed.components.to_parquet(paths["components"], engine="pyarrow", index=False)
            computed.scores.to_parquet(paths["scores"], engine="pyarrow", index=False)
            computed.targets.to_parquet(paths["targets"], engine="pyarrow", index=False)
            computed.summary.to_parquet(paths["summary"], engine="pyarrow", index=False)
            _validate_round_trip(paths=paths, expected=computed, request=request)
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)
        paths = _artifact_paths(artifact_dir)
        manifest = TargetPortfolioManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_factor_datasets=parents,
            factor_score_components_file=_frame_manifest(
                root=self.output_root,
                path=paths["components"],
                frame=computed.components,
                date_column="factor_date",
            ),
            composite_scores_file=_frame_manifest(
                root=self.output_root,
                path=paths["scores"],
                frame=computed.scores,
                date_column="factor_date",
            ),
            target_positions_file=_frame_manifest(
                root=self.output_root,
                path=paths["targets"],
                frame=computed.targets,
                date_column="rebalance_date",
            ),
            rebalance_summary_file=_frame_manifest(
                root=self.output_root,
                path=paths["summary"],
                frame=computed.summary,
                date_column="factor_date",
            ),
            metrics=computed.metrics,
        )
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return _result(manifest, manifest_path, self.output_root, False)

    def _load_source(self, dataset_id: str) -> BoundFactorSignals:
        matches = tuple(
            root
            for root in self.dataset_roots
            if (root / "research_datasets" / dataset_id / "manifest.json").is_file()
        )
        if not matches:
            raise TargetPortfolioError(
                "FACTOR_SOURCE_NOT_FOUND",
                f"No configured root contains dataset_id {dataset_id}.",
            )
        if len(matches) > 1:
            raise TargetPortfolioError(
                "AMBIGUOUS_FACTOR_SOURCE",
                f"Multiple configured roots contain dataset_id {dataset_id}.",
            )
        return load_bound_factor_signals(dataset_root=matches[0], dataset_id=dataset_id)

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: TargetPortfolioRequest,
        parents: tuple[ParentFactorSignalReference, ...],
    ) -> TargetPortfolioResult:
        manifest = read_target_portfolio_manifest(manifest_path)
        if manifest.request != request or manifest.parent_factor_datasets != parents:
            raise TargetPortfolioError(
                "TARGET_PORTFOLIO_ID_CONFLICT",
                "target_portfolio_id already belongs to different inputs or parameters.",
            )
        _verify_manifest_files(root=self.output_root, manifest=manifest)
        return _result(manifest, manifest_path, self.output_root, True)


def read_target_portfolio_manifest(source: Path) -> TargetPortfolioManifest:
    return TargetPortfolioManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_target_portfolio(
    *,
    target_root: Path,
    target_portfolio_id: str,
) -> BoundTargetPortfolio:
    """Verify an M3A artifact before order planning or backtest use."""

    if not re.fullmatch(_SAFE_ID, target_portfolio_id):
        raise TargetPortfolioError(
            "INVALID_TARGET_PORTFOLIO_ID",
            f"Unsafe target_portfolio_id: {target_portfolio_id}",
        )
    root = target_root.resolve()
    manifest_path = root / "target_portfolios" / target_portfolio_id / "manifest.json"
    if not manifest_path.is_file():
        raise TargetPortfolioError(
            "TARGET_PORTFOLIO_MANIFEST_NOT_FOUND",
            f"Target portfolio manifest does not exist: {manifest_path}",
        )
    manifest = read_target_portfolio_manifest(manifest_path)
    if manifest.request.target_portfolio_id != target_portfolio_id:
        raise TargetPortfolioError(
            "TARGET_PORTFOLIO_ID_MISMATCH",
            "Manifest contains "
            f"{manifest.request.target_portfolio_id}, expected {target_portfolio_id}.",
        )
    _verify_manifest_files(root=root, manifest=manifest)
    paths = _manifest_paths(root, manifest)
    return BoundTargetPortfolio(
        manifest=manifest,
        manifest_path=manifest_path,
        target_positions_path=paths["targets"],
        target_positions=pd.read_parquet(paths["targets"], engine="pyarrow"),
        composite_scores_path=paths["scores"],
        composite_scores=pd.read_parquet(paths["scores"], engine="pyarrow"),
    )


def _compute_target_portfolio(
    *,
    request: TargetPortfolioRequest,
    sources: tuple[BoundFactorSignals, ...],
    normalized_weights: dict[str, float],
) -> _ComputedTargetPortfolio:
    component_parts: list[pd.DataFrame] = []
    source_date_sets: list[set[date]] = []
    sample_ids: set[str] = set()
    factor_names: set[str] = set()
    source_rows = 0
    for item, source in zip(request.factor_inputs, sources, strict=True):
        signals = source.signals.loc[
            (source.signals["factor_date"] >= request.analysis_start)
            & (source.signals["factor_date"] <= request.analysis_end)
        ].copy()
        if signals.empty:
            raise TargetPortfolioError(
                "EMPTY_FACTOR_SOURCE_RANGE",
                f"No eligible signals for {item.dataset_id} in the requested range.",
            )
        names = tuple(sorted(signals["factor_name"].unique()))
        if len(names) != 1 or names[0] in factor_names:
            raise TargetPortfolioError(
                "DUPLICATE_OR_INVALID_FACTOR_NAME",
                f"Each source must contribute one distinct factor, observed {names}.",
            )
        factor_names.add(names[0])
        standardized = _standardize_signals(
            signals=signals,
            mad_multiplier=request.mad_multiplier,
            epsilon=request.epsilon,
        )
        direction = 1.0 if item.higher_is_better else -1.0
        standardized["target_portfolio_id"] = request.target_portfolio_id
        standardized["higher_is_better"] = item.higher_is_better
        standardized["direction_multiplier"] = direction
        standardized["input_weight"] = item.weight
        standardized["normalized_weight"] = normalized_weights[item.dataset_id]
        standardized["directed_factor_value"] = (
            standardized["standardized_factor_value"] * direction
        )
        standardized["weighted_score_component"] = (
            standardized["directed_factor_value"] * standardized["normalized_weight"]
        )
        component_parts.append(standardized.loc[:, _COMPONENT_COLUMNS])
        source_date_sets.append(set(standardized["factor_date"].unique()))
        sample_ids.update(standardized["sample_id"].unique())
        source_rows += len(signals)
    if len(sample_ids) != 1:
        raise TargetPortfolioError(
            "MULTIPLE_RESEARCH_SAMPLES",
            f"Factor sources must share one sample_id, observed {sorted(sample_ids)}.",
        )
    common_dates = tuple(sorted(set.intersection(*source_date_sets)))
    if not common_dates:
        raise TargetPortfolioError("NO_COMMON_FACTOR_DATES", "Factor sources have no common dates.")
    components = pd.concat(component_parts, ignore_index=True)
    components = components.loc[components["factor_date"].isin(common_dates)].copy()
    counts = components.groupby(["factor_date", "listing_id"])["dataset_id"].nunique()
    complete_keys = counts.loc[counts == len(sources)].index
    keyed = components.set_index(["factor_date", "listing_id"])
    components = keyed.loc[keyed.index.isin(complete_keys)].reset_index()
    components = (
        components.loc[:, _COMPONENT_COLUMNS]
        .sort_values(["factor_date", "listing_id", "dataset_id"], kind="stable")
        .reset_index(drop=True)
    )
    if components.empty:
        raise TargetPortfolioError(
            "NO_ALIGNED_FACTOR_SIGNALS", "No date/listing rows contain every factor."
        )
    identity = components.groupby(["factor_date", "listing_id"]).agg(
        symbol_count=("symbol", "nunique"), sample_count=("sample_id", "nunique")
    )
    if (identity != 1).any().any():
        raise TargetPortfolioError(
            "ALIGNED_SIGNAL_IDENTITY_MISMATCH", "Aligned signals disagree on identity."
        )
    scores = (
        components.groupby(["factor_date", "listing_id"], sort=True)
        .agg(
            symbol=("symbol", "first"),
            sample_id=("sample_id", "first"),
            factor_count=("dataset_id", "nunique"),
            composite_score=("weighted_score_component", "sum"),
            score_available_at=("factor_available_at", "max"),
        )
        .reset_index()
    )
    rebalance_dates = set(common_dates[:: request.rebalance_interval_sessions])
    ranked_parts: list[pd.DataFrame] = []
    for factor_date, group in scores.groupby("factor_date", sort=True):
        ranked = group.sort_values(
            ["composite_score", "listing_id"], ascending=[False, True], kind="stable"
        ).reset_index(drop=True)
        ranked["score_rank"] = np.arange(1, len(ranked) + 1, dtype=np.int64)
        ranked["is_rebalance_date"] = factor_date in rebalance_dates
        ranked["selected"] = False
        if factor_date in rebalance_dates and len(ranked) >= request.minimum_aligned_instruments:
            ranked.loc[ranked["score_rank"] <= request.top_n, "selected"] = True
        ranked_parts.append(ranked)
    scores = pd.concat(ranked_parts, ignore_index=True)
    scores.insert(0, "target_portfolio_id", request.target_portfolio_id)
    scores = scores.loc[:, _SCORE_COLUMNS]
    summary = _summary_frame(request=request, scores=scores, common_dates=common_dates)
    selected = scores.loc[scores["selected"]].copy()
    selected["target_weight"] = (1.0 - request.cash_reserve_weight) / request.top_n
    selected = selected.rename(columns={"factor_date": "rebalance_date"})
    targets = selected.loc[:, _TARGET_COLUMNS].reset_index(drop=True)
    generated = int((summary["status"] == RebalanceStatus.GENERATED).sum())
    skipped = int((summary["status"] == RebalanceStatus.SKIPPED).sum())
    if generated == 0:
        raise TargetPortfolioError(
            "NO_TARGET_PORTFOLIOS_GENERATED", "No scheduled date met the universe requirement."
        )
    computed = _ComputedTargetPortfolio(
        components=components,
        scores=scores,
        targets=targets,
        summary=summary,
        metrics=TargetPortfolioMetrics(
            factor_sources=len(sources),
            source_signal_rows=source_rows,
            aligned_component_rows=len(components),
            scored_rows=len(scores),
            common_factor_dates=len(common_dates),
            generated_rebalance_dates=generated,
            skipped_rebalance_dates=skipped,
            target_position_rows=len(targets),
            top_n=request.top_n,
            analysis_start=min(common_dates),
            analysis_end=max(common_dates),
        ),
    )
    _validate_computed(computed, request=request)
    return computed


def _standardize_signals(
    *, signals: pd.DataFrame, mad_multiplier: float, epsilon: float
) -> pd.DataFrame:
    parts: list[pd.DataFrame] = []
    for _, group in signals.groupby("factor_date", sort=True):
        raw = group["factor_value"].astype(float)
        median = float(raw.median())
        robust_scale = float((raw - median).abs().median()) * _MAD_SCALE
        if not np.isfinite(robust_scale) or robust_scale <= epsilon:
            continue
        winsorized = raw.clip(
            lower=median - mad_multiplier * robust_scale,
            upper=median + mad_multiplier * robust_scale,
        )
        standard_deviation = float(winsorized.std(ddof=_ZSCORE_DDOF))
        if not np.isfinite(standard_deviation) or standard_deviation <= epsilon:
            continue
        frame = group.loc[
            :,
            [
                "factor_date",
                "listing_id",
                "symbol",
                "sample_id",
                "dataset_id",
                "factor_name",
                "factor_available_at",
            ],
        ].copy()
        frame["raw_factor_value"] = raw
        frame["winsorized_factor_value"] = winsorized
        frame["standardized_factor_value"] = (
            winsorized - float(winsorized.mean())
        ) / standard_deviation
        parts.append(frame)
    if not parts:
        raise TargetPortfolioError(
            "NO_STANDARDIZED_FACTOR_DATES", "No factor date produced a usable cross-section."
        )
    return pd.concat(parts, ignore_index=True)


def _summary_frame(
    *, request: TargetPortfolioRequest, scores: pd.DataFrame, common_dates: tuple[date, ...]
) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    rebalance_dates = set(common_dates[:: request.rebalance_interval_sessions])
    for factor_date in common_dates:
        daily = scores.loc[scores["factor_date"] == factor_date]
        scheduled = factor_date in rebalance_dates
        selected_count = int(daily["selected"].sum())
        if not scheduled:
            status, reason = RebalanceStatus.NOT_SCHEDULED, None
        elif len(daily) < request.minimum_aligned_instruments:
            status, reason = RebalanceStatus.SKIPPED, "INSUFFICIENT_ALIGNED_INSTRUMENTS"
        else:
            status, reason = RebalanceStatus.GENERATED, None
        invested = 0.0 if selected_count == 0 else 1.0 - request.cash_reserve_weight
        rows.append(
            {
                "target_portfolio_id": request.target_portfolio_id,
                "factor_date": factor_date,
                "common_instrument_count": len(daily),
                "is_rebalance_date": scheduled,
                "selected_count": selected_count,
                "invested_weight": invested,
                "cash_reserve_weight": 1.0 - invested,
                "status": status,
                "reason": reason,
            }
        )
    return pd.DataFrame(rows, columns=_SUMMARY_COLUMNS)


def _validate_requested_directions(
    *, request: TargetPortfolioRequest, sources: tuple[BoundFactorSignals, ...]
) -> None:
    for item, source in zip(request.factor_inputs, sources, strict=True):
        if isinstance(source.manifest, FactorDatasetManifest):
            expected = source.manifest.factor_metadata.higher_is_better
            if item.higher_is_better != expected:
                raise TargetPortfolioError(
                    "FACTOR_DIRECTION_MISMATCH",
                    f"Direction for {item.dataset_id} does not match registered metadata.",
                )


def _validate_computed(
    computed: _ComputedTargetPortfolio, *, request: TargetPortfolioRequest
) -> None:
    for frame, columns, name in (
        (computed.components, _COMPONENT_COLUMNS, "factor_score_components"),
        (computed.scores, _SCORE_COLUMNS, "composite_scores"),
        (computed.targets, _TARGET_COLUMNS, "target_positions"),
        (computed.summary, _SUMMARY_COLUMNS, "rebalance_summary"),
    ):
        if tuple(frame.columns) != columns or frame.empty:
            raise TargetPortfolioError(
                "INVALID_TARGET_PORTFOLIO_OUTPUT", f"{name} has invalid columns or no rows."
            )
    if computed.components.duplicated(
        ["target_portfolio_id", "factor_date", "listing_id", "dataset_id"]
    ).any():
        raise TargetPortfolioError("DUPLICATE_SCORE_COMPONENT", "Score components are duplicated.")
    numeric = computed.components.loc[
        :,
        [
            "raw_factor_value",
            "winsorized_factor_value",
            "standardized_factor_value",
            "weighted_score_component",
        ],
    ]
    if not numeric.map(np.isfinite).all().all():
        raise TargetPortfolioError("NON_FINITE_SCORE_COMPONENT", "Score components must be finite.")
    counts = computed.targets.groupby("rebalance_date").size()
    if not counts.eq(request.top_n).all():
        raise TargetPortfolioError(
            "TARGET_POSITION_COUNT_MISMATCH", "Each target must contain exactly top_n positions."
        )
    sums = computed.targets.groupby("rebalance_date")["target_weight"].sum()
    if not np.allclose(sums, 1.0 - request.cash_reserve_weight, rtol=0.0, atol=1e-12):
        raise TargetPortfolioError(
            "TARGET_WEIGHT_SUM_MISMATCH", "Target weights do not preserve the cash reserve."
        )


def _normalized_weights(inputs: tuple[FactorScoreInput, ...]) -> dict[str, float]:
    total = float(sum(item.weight for item in inputs))
    if not np.isfinite(total) or total <= 0.0:
        raise TargetPortfolioError("INVALID_FACTOR_WEIGHT_SUM", "Weights must sum positively.")
    return {item.dataset_id: item.weight / total for item in inputs}


def _parent_reference(
    source: BoundFactorSignals, item: FactorScoreInput, normalized_weight: float
) -> ParentFactorSignalReference:
    manifest = source.manifest
    return ParentFactorSignalReference(
        dataset_id=item.dataset_id,
        manifest_sha256=_sha256_file(source.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        factor_values_sha256=manifest.factor_values_file.sha256,
        factor_name=manifest.metrics.factor_name
        if hasattr(manifest.metrics, "factor_name")
        else source.signals["factor_name"].iloc[0],
        higher_is_better=item.higher_is_better,
        input_weight=item.weight,
        normalized_weight=normalized_weight,
    )


def _verify_manifest_files(*, root: Path, manifest: TargetPortfolioManifest) -> None:
    for entry in _manifest_files(manifest):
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
            raise TargetPortfolioError(
                "TARGET_PORTFOLIO_FILE_MISSING", f"Cannot verify {entry.relative_path}."
            ) from exc
        if actual != entry:
            raise TargetPortfolioError(
                "TARGET_PORTFOLIO_FILE_CHANGED",
                f"Published target portfolio file changed: {entry.relative_path}",
            )
    paths = _manifest_paths(root, manifest)
    computed = _read_computed(paths=paths, metrics=manifest.metrics)
    _validate_computed(computed, request=manifest.request)
    expected_rows = (
        manifest.metrics.aligned_component_rows,
        manifest.metrics.scored_rows,
        manifest.metrics.target_position_rows,
        manifest.metrics.common_factor_dates,
    )
    observed_rows = tuple(
        len(frame)
        for frame in (computed.components, computed.scores, computed.targets, computed.summary)
    )
    if observed_rows != expected_rows:
        raise TargetPortfolioError(
            "TARGET_PORTFOLIO_ROW_COUNT_MISMATCH", "Published row counts do not match metrics."
        )


def _validate_round_trip(
    *, paths: dict[str, Path], expected: _ComputedTargetPortfolio, request: TargetPortfolioRequest
) -> None:
    observed = _read_computed(paths=paths, metrics=expected.metrics)
    _validate_computed(observed, request=request)
    for actual, source, name in (
        (observed.components, expected.components, "factor_score_components"),
        (observed.scores, expected.scores, "composite_scores"),
        (observed.targets, expected.targets, "target_positions"),
        (observed.summary, expected.summary, "rebalance_summary"),
    ):
        if not actual.equals(source):
            raise TargetPortfolioError(
                "TARGET_PORTFOLIO_ROUND_TRIP_FAILED", f"{name} changed during round trip."
            )


def _read_computed(
    *, paths: dict[str, Path], metrics: TargetPortfolioMetrics
) -> _ComputedTargetPortfolio:
    return _ComputedTargetPortfolio(
        components=pd.read_parquet(paths["components"], engine="pyarrow"),
        scores=pd.read_parquet(paths["scores"], engine="pyarrow"),
        targets=pd.read_parquet(paths["targets"], engine="pyarrow"),
        summary=pd.read_parquet(paths["summary"], engine="pyarrow"),
        metrics=metrics,
    )


def _frame_manifest(
    *, root: Path, path: Path, frame: pd.DataFrame, date_column: str
) -> FileManifest:
    return build_file_manifest(
        root=root,
        file_path=path,
        row_count=len(frame),
        schema_version="1",
        min_date=min(frame[date_column]),
        max_date=max(frame[date_column]),
    )


def _manifest_files(manifest: TargetPortfolioManifest) -> tuple[FileManifest, ...]:
    return (
        manifest.factor_score_components_file,
        manifest.composite_scores_file,
        manifest.target_positions_file,
        manifest.rebalance_summary_file,
    )


def _artifact_paths(root: Path) -> dict[str, Path]:
    return {
        "components": root / "factor_score_components.parquet",
        "scores": root / "composite_scores.parquet",
        "targets": root / "target_positions.parquet",
        "summary": root / "rebalance_summary.parquet",
    }


def _manifest_paths(root: Path, manifest: TargetPortfolioManifest) -> dict[str, Path]:
    return {
        "components": root / manifest.factor_score_components_file.relative_path,
        "scores": root / manifest.composite_scores_file.relative_path,
        "targets": root / manifest.target_positions_file.relative_path,
        "summary": root / manifest.rebalance_summary_file.relative_path,
    }


def _result(
    manifest: TargetPortfolioManifest,
    manifest_path: Path,
    output_root: Path,
    reused: bool,
) -> TargetPortfolioResult:
    paths = _manifest_paths(output_root, manifest)
    return TargetPortfolioResult(
        manifest=manifest,
        manifest_path=manifest_path,
        factor_score_components_path=paths["components"],
        composite_scores_path=paths["scores"],
        target_positions_path=paths["targets"],
        rebalance_summary_path=paths["summary"],
        idempotent_reuse=reused,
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
