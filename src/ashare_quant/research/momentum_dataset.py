"""Build a point-in-time 20-session momentum factor and forward-return label."""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator, model_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.data.research_sample import (
    BoundResearchSample,
    HistoricalResearchSampleManifest,
    ResearchSampleManifest,
    ResearchSampleManifestLike,
    load_bound_research_sample,
)
from ashare_quant.research.factor_definitions import (
    FactorDefinition,
    MomentumFactor,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_PRICE_MODE = "BACK_ADJUSTED_CLOSE"
_FACTOR_COLUMNS = (
    "dataset_id",
    "sample_id",
    "factor_date",
    "listing_id",
    "symbol",
    "universe_id",
    "factor_name",
    "lookback_sessions",
    "price_mode",
    "current_close",
    "current_adj_factor",
    "current_adjusted_close",
    "lag_date",
    "lag_adjusted_close",
    "factor_value",
    "factor_available_at",
    "universe_member",
    "is_suspended",
    "is_st",
    "eligible",
)
_FACTOR_WINDOW_AUDIT_COLUMNS = (
    "window_start_date",
    "window_end_date",
    "window_observation_count",
)
_FACTOR_COLUMNS_V3 = (
    "dataset_id",
    "sample_id",
    "factor_date",
    "listing_id",
    "symbol",
    "universe_id",
    "factor_name",
    "lookback_sessions",
    "price_mode",
    "current_close",
    "current_adj_factor",
    "current_adjusted_close",
    "lag_date",
    "lag_adjusted_close",
    *_FACTOR_WINDOW_AUDIT_COLUMNS,
    "factor_value",
    "factor_available_at",
    "universe_member",
    "is_suspended",
    "is_st",
    "eligible",
)
_LABEL_COLUMNS = (
    "dataset_id",
    "sample_id",
    "factor_date",
    "listing_id",
    "label_name",
    "start_offset_sessions",
    "end_offset_sessions",
    "label_start_date",
    "label_end_date",
    "start_adjusted_close",
    "end_adjusted_close",
    "label_value",
    "label_available_at",
)
_OBSERVATION_COLUMNS = (
    "dataset_id",
    "sample_id",
    "factor_date",
    "listing_id",
    "symbol",
    "factor_name",
    "factor_value",
    "factor_available_at",
    "label_name",
    "label_value",
    "label_start_date",
    "label_end_date",
    "label_available_at",
)


class MomentumDatasetError(RuntimeError):
    """Stable failure raised when factor or label time semantics are invalid."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class MomentumDatasetRequest(BaseModel):
    """Configuration identity for one momentum-and-label research artifact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_id: str = Field(pattern=_SAFE_ID)
    sample_id: str = Field(pattern=_SAFE_ID)
    analysis_start: date
    analysis_end: date
    momentum_lookback_sessions: PositiveInt = 20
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
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class _DatasetRequestLike(Protocol):
    dataset_id: str
    sample_id: str
    analysis_start: date
    analysis_end: date
    label_start_offset_sessions: int
    label_end_offset_sessions: int
    exclude_suspended: bool
    exclude_st: bool
    code_commit: str


class ParentResearchSampleReference(BaseModel):
    """Exact M1J input identity used to derive this research dataset."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sample_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    universe_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    market_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class MomentumDatasetMetrics(BaseModel):
    """Counts that make factor and label coverage auditable."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    selected_instruments: PositiveInt
    common_open_days: PositiveInt
    analysis_open_days: PositiveInt
    factor_rows: PositiveInt
    valid_factor_rows: PositiveInt
    universe_member_rows: PositiveInt
    eligible_factor_rows: PositiveInt
    non_member_rows: int = Field(ge=0)
    label_rows: PositiveInt
    observation_rows: PositiveInt
    factor_start: date
    factor_end: date
    last_labeled_factor_date: date


class MomentumDatasetManifest(BaseModel):
    """Immutable identity and files for one derived M2A dataset."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    research_schema_version: str = "1"
    created_at: datetime
    request: MomentumDatasetRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_sample: ParentResearchSampleReference
    factor_values_file: FileManifest
    labels_file: FileManifest
    observations_file: FileManifest
    validation_report_file: FileManifest
    metrics: MomentumDatasetMetrics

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
class MomentumDatasetResult:
    """Published M2A files and whether an existing artifact was reused."""

    manifest: MomentumDatasetManifest
    manifest_path: Path
    factor_values_path: Path
    labels_path: Path
    observations_path: Path
    validation_report_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundMomentumDataset:
    """A verified M2A dataset and its aligned research observations."""

    manifest: MomentumDatasetManifest
    manifest_path: Path
    observations_path: Path
    observations: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _ComputedDataset:
    factors: pd.DataFrame
    labels: pd.DataFrame
    observations: pd.DataFrame
    metrics: MomentumDatasetMetrics


class MomentumDatasetBuilder:
    """Load an M1J sample, compute point-in-time values, and publish them once."""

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

    def build(self, request: MomentumDatasetRequest) -> MomentumDatasetResult:
        """Compute and create one immutable research dataset."""

        bound = load_bound_research_sample(
            sample_root=self.sample_root,
            sample_id=request.sample_id,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
        )
        _validate_request_against_sample(request=request, sample=bound.manifest)
        parent = _parent_reference(bound)
        dataset_dir = self.output_root / "research_datasets" / request.dataset_id
        manifest_path = dataset_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                manifest_path=manifest_path,
                request=request,
                parent=parent,
            )
        if dataset_dir.exists():
            raise MomentumDatasetError(
                "PARTIAL_RESEARCH_DATASET_EXISTS",
                f"Dataset directory exists without a manifest: {dataset_dir}",
            )

        computed = _compute_dataset(request=request, bound=bound)
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="momentum-dataset-", dir=staging_root) as temporary:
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
            )
            report_path.write_text(
                _report_json(
                    request=request,
                    parent=parent,
                    metrics=computed.metrics,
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
        manifest = MomentumDatasetManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_sample=parent,
            factor_values_file=_file_manifest(
                root=self.output_root,
                path=factor_path,
                frame=computed.factors,
                date_column="factor_date",
            ),
            labels_file=_file_manifest(
                root=self.output_root,
                path=labels_path,
                frame=computed.labels,
                date_column="factor_date",
            ),
            observations_file=_file_manifest(
                root=self.output_root,
                path=observations_path,
                frame=computed.observations,
                date_column="factor_date",
            ),
            validation_report_file=build_file_manifest(
                root=self.output_root,
                file_path=report_path,
                row_count=1,
                schema_version="1",
            ),
            metrics=computed.metrics,
        )
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return MomentumDatasetResult(
            manifest=manifest,
            manifest_path=manifest_path,
            factor_values_path=factor_path,
            labels_path=labels_path,
            observations_path=observations_path,
            validation_report_path=report_path,
            idempotent_reuse=False,
        )

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: MomentumDatasetRequest,
        parent: ParentResearchSampleReference,
    ) -> MomentumDatasetResult:
        manifest = read_momentum_dataset_manifest(manifest_path)
        if manifest.request != request or manifest.parent_sample != parent:
            raise MomentumDatasetError(
                "RESEARCH_DATASET_ID_CONFLICT",
                "dataset_id already belongs to different inputs or parameters.",
            )
        for entry in (
            manifest.factor_values_file,
            manifest.labels_file,
            manifest.observations_file,
            manifest.validation_report_file,
        ):
            _verify_file(self.output_root, entry)
        factor_path = self.output_root / manifest.factor_values_file.relative_path
        labels_path = self.output_root / manifest.labels_file.relative_path
        observations_path = self.output_root / manifest.observations_file.relative_path
        _validate_factor_frame(
            pd.read_parquet(factor_path),
            expected_rows=manifest.metrics.factor_rows,
        )
        _validate_label_frame(
            pd.read_parquet(labels_path),
            expected_rows=manifest.metrics.label_rows,
        )
        _validate_observation_frame(
            pd.read_parquet(observations_path),
            expected_rows=manifest.metrics.observation_rows,
        )
        return MomentumDatasetResult(
            manifest=manifest,
            manifest_path=manifest_path,
            factor_values_path=factor_path,
            labels_path=labels_path,
            observations_path=observations_path,
            validation_report_path=self.output_root / manifest.validation_report_file.relative_path,
            idempotent_reuse=True,
        )


def read_momentum_dataset_manifest(source: Path) -> MomentumDatasetManifest:
    """Load a strict M2A manifest."""

    return MomentumDatasetManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_momentum_dataset(
    *,
    dataset_root: Path,
    dataset_id: str,
) -> BoundMomentumDataset:
    """Verify an M2A manifest and every published file before analysis."""

    if not re.fullmatch(_SAFE_ID, dataset_id):
        raise MomentumDatasetError("INVALID_DATASET_ID", f"Unsafe dataset_id: {dataset_id}")
    resolved_root = dataset_root.resolve()
    manifest_path = resolved_root / "research_datasets" / dataset_id / "manifest.json"
    if not manifest_path.is_file():
        raise MomentumDatasetError(
            "RESEARCH_MANIFEST_NOT_FOUND",
            f"Momentum dataset manifest does not exist: {manifest_path}",
        )
    manifest = read_momentum_dataset_manifest(manifest_path)
    if manifest.request.dataset_id != dataset_id:
        raise MomentumDatasetError(
            "RESEARCH_DATASET_ID_MISMATCH",
            f"Manifest contains {manifest.request.dataset_id}, expected {dataset_id}.",
        )
    for entry in (
        manifest.factor_values_file,
        manifest.labels_file,
        manifest.observations_file,
        manifest.validation_report_file,
    ):
        _verify_file(resolved_root, entry)
    observations_path = resolved_root / manifest.observations_file.relative_path
    observations = pd.read_parquet(observations_path, engine="pyarrow")
    _validate_observation_frame(
        observations,
        expected_rows=manifest.metrics.observation_rows,
    )
    return BoundMomentumDataset(
        manifest=manifest,
        manifest_path=manifest_path,
        observations_path=observations_path,
        observations=observations,
    )


def _compute_dataset(
    *,
    request: MomentumDatasetRequest,
    bound: BoundResearchSample,
) -> _ComputedDataset:
    factor = MomentumFactor(request.momentum_lookback_sessions)
    return _compute_factor_dataset(request=request, bound=bound, factor=factor)


def _compute_factor_dataset(
    *,
    request: _DatasetRequestLike,
    bound: BoundResearchSample,
    factor: FactorDefinition,
    include_window_audit: bool = False,
) -> _ComputedDataset:
    panel, common_dates = _build_price_panel(bound)
    panel = panel.sort_values(["listing_id", "trading_date"], kind="stable").reset_index(drop=True)
    factor_values = factor.compute(panel)
    grouped = panel.groupby("listing_id", sort=False)
    panel["lag_date"] = factor_values.reference_dates
    panel["lag_adjusted_close"] = factor_values.reference_adjusted_close
    panel["window_start_date"] = factor_values.window_start_dates
    panel["window_end_date"] = factor_values.window_end_dates
    panel["window_observation_count"] = factor_values.window_observation_counts
    panel["factor_value"] = factor_values.values
    panel["label_start_date"] = grouped["trading_date"].shift(-request.label_start_offset_sessions)
    panel["label_end_date"] = grouped["trading_date"].shift(-request.label_end_offset_sessions)
    panel["start_adjusted_close"] = grouped["adjusted_close"].shift(
        -request.label_start_offset_sessions
    )
    panel["end_adjusted_close"] = grouped["adjusted_close"].shift(
        -request.label_end_offset_sessions
    )
    panel["label_available_at"] = grouped["factor_available_at"].shift(
        -request.label_end_offset_sessions
    )
    panel["label_value"] = panel["end_adjusted_close"] / panel["start_adjusted_close"] - 1.0
    panel["universe_member"] = _membership_mask(
        panel=panel,
        memberships=bound.universe_version.frames["universe_memberships"],
        universe_id=bound.manifest.request.universe_id,
    )
    factor_valid = (
        panel["adjusted_close"].notna()
        & panel["lag_adjusted_close"].notna()
        & np.isfinite(panel["factor_value"])
    )
    eligible = factor_valid & panel["universe_member"]
    if request.exclude_suspended:
        eligible &= ~panel["is_suspended"]
    if request.exclude_st:
        eligible &= ~panel["is_st"]
    panel["eligible"] = eligible

    analysis = panel.loc[
        (panel["trading_date"] >= request.analysis_start)
        & (panel["trading_date"] <= request.analysis_end)
    ].copy()
    if analysis.empty:
        raise MomentumDatasetError(
            "EMPTY_ANALYSIS_RANGE",
            "No common trading dates fall inside the requested analysis range.",
        )
    factors = _factor_frame(
        request=request,
        analysis=analysis,
        universe_id=bound.manifest.request.universe_id,
        factor=factor,
        include_window_audit=include_window_audit,
    )
    labels = _label_frame(request=request, analysis=analysis)
    observations = _observation_frame(factors=factors, labels=labels)
    _validate_factor_frame(
        factors,
        expected_rows=len(factors),
        include_window_audit=include_window_audit,
    )
    _validate_label_frame(labels, expected_rows=len(labels))
    _validate_observation_frame(observations, expected_rows=len(observations))

    valid_factor_rows = int(factors["factor_value"].notna().sum())
    member_rows = int(factors["universe_member"].sum())
    eligible_rows = int(factors["eligible"].sum())
    metrics = MomentumDatasetMetrics(
        selected_instruments=len(bound.selected_instruments),
        common_open_days=len(common_dates),
        analysis_open_days=factors["factor_date"].nunique(),
        factor_rows=len(factors),
        valid_factor_rows=valid_factor_rows,
        universe_member_rows=member_rows,
        eligible_factor_rows=eligible_rows,
        non_member_rows=len(factors) - member_rows,
        label_rows=len(labels),
        observation_rows=len(observations),
        factor_start=min(factors["factor_date"]),
        factor_end=max(factors["factor_date"]),
        last_labeled_factor_date=max(labels["factor_date"]),
    )
    return _ComputedDataset(
        factors=factors,
        labels=labels,
        observations=observations,
        metrics=metrics,
    )


def _build_price_panel(
    bound: BoundResearchSample,
) -> tuple[pd.DataFrame, tuple[date, ...]]:
    market = bound.market_version.frames
    selected = bound.selected_instruments
    selected_ids = tuple(selected["listing_id"])
    exchanges = tuple(sorted(set(selected["exchange"])))
    calendar = market["trading_calendar"]
    sample_request = bound.manifest.request
    bounded_calendar = calendar.loc[
        calendar["exchange"].isin(exchanges)
        & calendar["calendar_date"].between(
            sample_request.warmup_start,
            sample_request.analysis_end,
        )
    ]
    pivot = (
        bounded_calendar
        .pivot(
            index="calendar_date",
            columns="exchange",
            values="is_open",
        )
        .reindex(columns=exchanges)
    )
    common_dates = tuple(
        trading_date
        for trading_date, row in pivot.sort_index().iterrows()
        if row.notna().all() and bool(row.all())
    )
    if not common_dates:
        raise MomentumDatasetError(
            "NO_COMMON_TRADING_DAYS",
            "Selected exchanges have no complete common trading calendar.",
        )

    bars = (
        market["bars_daily"]
        .loc[
            :,
            ["listing_id", "trading_date", "close", "market_available_at"],
        ]
        .rename(columns={"market_available_at": "bar_available_at"})
    )
    status = (
        market["daily_status"]
        .loc[
            :,
            [
                "listing_id",
                "trading_date",
                "is_suspended",
                "is_st",
                "market_available_at",
            ],
        ]
        .rename(columns={"market_available_at": "status_available_at"})
    )
    if isinstance(bound.manifest, HistoricalResearchSampleManifest):
        panel = _historical_status_panel(
            selected=selected,
            status=status,
            common_dates=common_dates,
        )
    else:
        grid = pd.MultiIndex.from_product(
            [selected_ids, common_dates],
            names=["listing_id", "trading_date"],
        ).to_frame(index=False)
        panel = grid.merge(
            status,
            how="left",
            on=["listing_id", "trading_date"],
            validate="one_to_one",
        )
        if panel[["is_suspended", "is_st"]].isna().any().any():
            raise MomentumDatasetError(
                "MISSING_STATUS_IN_PRICE_PANEL",
                "Every selected instrument and common open day requires a status row.",
            )
    panel = panel.merge(
        bars,
        how="left",
        on=["listing_id", "trading_date"],
        validate="one_to_one",
    )
    panel["is_suspended"] = panel["is_suspended"].astype(bool)
    panel["is_st"] = panel["is_st"].astype(bool)
    unexpected_missing_bar = panel["close"].isna() & ~panel["is_suspended"]
    if unexpected_missing_bar.any():
        examples = panel.loc[
            unexpected_missing_bar,
            ["listing_id", "trading_date"],
        ].head(5)
        raise MomentumDatasetError(
            "MISSING_TRADABLE_BAR",
            f"Non-suspended sessions lack bars: {examples.to_dict('records')}",
        )

    factor_parts: list[pd.DataFrame] = []
    adjustment = market["adjustment_factors"]
    for listing_id, group in panel.groupby("listing_id", sort=False):
        factors = adjustment.loc[
            adjustment["listing_id"] == listing_id,
            ["effective_date", "adj_factor", "market_available_at"],
        ].sort_values("effective_date", kind="stable")
        if factors.empty:
            raise MomentumDatasetError(
                "MISSING_ADJUSTMENT_FACTOR",
                f"No adjustment factor exists for {listing_id}.",
            )
        left = group.sort_values("trading_date", kind="stable").copy()
        right = factors.copy()
        left["_date_key"] = left["trading_date"].map(date.toordinal)
        right["_date_key"] = right["effective_date"].map(date.toordinal)
        merged = pd.merge_asof(
            left,
            right,
            on="_date_key",
            direction="backward",
            allow_exact_matches=True,
        ).drop(columns="_date_key")
        if merged["adj_factor"].isna().any():
            raise MomentumDatasetError(
                "ADJUSTMENT_FACTOR_NOT_EFFECTIVE",
                f"No effective adjustment factor exists for early rows of {listing_id}.",
            )
        factor_parts.append(merged)
    panel = pd.concat(factor_parts, ignore_index=True)
    panel["adjusted_close"] = panel["close"] * panel["adj_factor"]
    panel["factor_available_at"] = panel[
        ["bar_available_at", "market_available_at", "status_available_at"]
    ].max(axis=1)
    symbols = selected.set_index("listing_id")["symbol"].to_dict()
    panel["symbol"] = panel["listing_id"].map(symbols)
    return panel, common_dates


def _historical_status_panel(
    *,
    selected: pd.DataFrame,
    status: pd.DataFrame,
    common_dates: tuple[date, ...],
) -> pd.DataFrame:
    """Use real status rows while requiring complete listed-life coverage."""

    selected_ids = set(selected["listing_id"])
    common_date_set = set(common_dates)
    lifetimes = selected.loc[:, ["listing_id", "list_date", "delist_date"]]
    panel = status.loc[
        status["listing_id"].isin(selected_ids)
        & status["trading_date"].isin(common_date_set)
    ].merge(
        lifetimes,
        how="inner",
        on="listing_id",
        validate="many_to_one",
    )
    within_lifetime = (panel["trading_date"] >= panel["list_date"]) & (
        panel["delist_date"].isna() | (panel["trading_date"] <= panel["delist_date"])
    )
    panel = panel.loc[within_lifetime].drop(columns=["list_date", "delist_date"])

    missing_examples: list[dict[str, object]] = []
    observed_counts = panel.groupby("listing_id", sort=False).size().to_dict()
    expected_rows = 0
    for instrument in lifetimes.itertuples(index=False):
        start_index = bisect_left(common_dates, instrument.list_date)
        end_index = (
            len(common_dates)
            if pd.isna(instrument.delist_date)
            else bisect_right(common_dates, instrument.delist_date)
        )
        instrument_dates = common_dates[start_index:end_index]
        expected_rows += len(instrument_dates)
        if observed_counts.get(instrument.listing_id, 0) != len(instrument_dates):
            instrument_observed_dates = set(
                panel.loc[
                    panel["listing_id"] == instrument.listing_id,
                    "trading_date",
                ]
            )
            missing_examples.extend(
                {
                    "listing_id": instrument.listing_id,
                    "trading_date": trading_date,
                }
                for trading_date in instrument_dates
                if trading_date not in instrument_observed_dates
            )
            missing_examples = missing_examples[:5]
    if len(panel) != expected_rows:
        raise MomentumDatasetError(
            "MISSING_STATUS_IN_PRICE_PANEL",
            "Historical instruments require one status row for every common open day "
            f"inside their listed life; missing examples: {missing_examples}.",
        )
    return panel.reset_index(drop=True)


def _membership_mask(
    *,
    panel: pd.DataFrame,
    memberships: pd.DataFrame,
    universe_id: str,
) -> pd.Series:
    relevant = memberships.loc[memberships["universe_id"] == universe_id]
    intervals = {
        listing_id: tuple(group.itertuples(index=False))
        for listing_id, group in relevant.groupby("listing_id", sort=False)
    }
    values: list[bool] = []
    for row in panel.itertuples(index=False):
        active = any(
            interval.effective_from <= row.trading_date <= interval.effective_to
            and interval.market_available_at <= row.factor_available_at
            for interval in intervals.get(row.listing_id, ())
        )
        values.append(active)
    return pd.Series(values, index=panel.index, dtype=bool)


def _factor_frame(
    *,
    request: _DatasetRequestLike,
    analysis: pd.DataFrame,
    universe_id: str,
    factor: FactorDefinition,
    include_window_audit: bool = False,
) -> pd.DataFrame:
    metadata = factor.metadata
    frame = pd.DataFrame(
        {
            "dataset_id": request.dataset_id,
            "sample_id": request.sample_id,
            "factor_date": analysis["trading_date"],
            "listing_id": analysis["listing_id"],
            "symbol": analysis["symbol"],
            "universe_id": universe_id,
            "factor_name": metadata.name,
            "lookback_sessions": metadata.lookback_sessions,
            "price_mode": _PRICE_MODE,
            "current_close": analysis["close"],
            "current_adj_factor": analysis["adj_factor"],
            "current_adjusted_close": analysis["adjusted_close"],
            "lag_date": analysis["lag_date"],
            "lag_adjusted_close": analysis["lag_adjusted_close"],
            "window_start_date": analysis["window_start_date"],
            "window_end_date": analysis["window_end_date"],
            "window_observation_count": analysis["window_observation_count"],
            "factor_value": analysis["factor_value"],
            "factor_available_at": analysis["factor_available_at"],
            "universe_member": analysis["universe_member"],
            "is_suspended": analysis["is_suspended"],
            "is_st": analysis["is_st"],
            "eligible": analysis["eligible"],
        }
    )
    return (
        frame.loc[:, _FACTOR_COLUMNS_V3 if include_window_audit else _FACTOR_COLUMNS]
        .sort_values(
            ["factor_date", "listing_id"],
            kind="stable",
        )
        .reset_index(drop=True)
    )


def _label_frame(
    *,
    request: _DatasetRequestLike,
    analysis: pd.DataFrame,
) -> pd.DataFrame:
    complete = (
        analysis["label_start_date"].notna()
        & analysis["label_end_date"].notna()
        & analysis["start_adjusted_close"].notna()
        & analysis["end_adjusted_close"].notna()
        & analysis["label_available_at"].notna()
        & np.isfinite(analysis["label_value"])
    )
    selected = analysis.loc[complete]
    frame = pd.DataFrame(
        {
            "dataset_id": request.dataset_id,
            "sample_id": request.sample_id,
            "factor_date": selected["trading_date"],
            "listing_id": selected["listing_id"],
            "label_name": (
                "forward_return_"
                f"t{request.label_start_offset_sessions}_"
                f"t{request.label_end_offset_sessions}"
            ),
            "start_offset_sessions": request.label_start_offset_sessions,
            "end_offset_sessions": request.label_end_offset_sessions,
            "label_start_date": selected["label_start_date"],
            "label_end_date": selected["label_end_date"],
            "start_adjusted_close": selected["start_adjusted_close"],
            "end_adjusted_close": selected["end_adjusted_close"],
            "label_value": selected["label_value"],
            "label_available_at": selected["label_available_at"],
        }
    )
    return (
        frame.loc[:, _LABEL_COLUMNS]
        .sort_values(
            ["factor_date", "listing_id"],
            kind="stable",
        )
        .reset_index(drop=True)
    )


def _observation_frame(
    *,
    factors: pd.DataFrame,
    labels: pd.DataFrame,
) -> pd.DataFrame:
    eligible = factors.loc[
        factors["eligible"],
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
    ]
    observations = eligible.merge(
        labels.loc[
            :,
            [
                "dataset_id",
                "sample_id",
                "factor_date",
                "listing_id",
                "label_name",
                "label_value",
                "label_start_date",
                "label_end_date",
                "label_available_at",
            ],
        ],
        how="inner",
        on=["dataset_id", "sample_id", "factor_date", "listing_id"],
        validate="one_to_one",
    )
    return (
        observations.loc[:, _OBSERVATION_COLUMNS]
        .sort_values(
            ["factor_date", "listing_id"],
            kind="stable",
        )
        .reset_index(drop=True)
    )


def _validate_request_against_sample(
    *,
    request: MomentumDatasetRequest,
    sample: ResearchSampleManifestLike,
) -> None:
    sample_request = sample.request
    earliest_analysis = (
        sample_request.membership_start
        if isinstance(sample, HistoricalResearchSampleManifest)
        else sample_request.selection_date
    )
    if request.analysis_start < earliest_analysis:
        raise MomentumDatasetError(
            "ANALYSIS_PRECEDES_SAMPLE_SELECTION",
            "analysis_start cannot precede the sample's point-in-time coverage.",
        )
    if request.analysis_end > sample_request.analysis_end:
        raise MomentumDatasetError(
            "ANALYSIS_EXCEEDS_SAMPLE_COVERAGE",
            "analysis_end exceeds the bound market-data coverage.",
        )
    warmup_open_days = (
        sample.metrics.warmup_open_days
        if isinstance(sample, HistoricalResearchSampleManifest)
        else sample.metrics.history_open_days
    )
    if request.momentum_lookback_sessions + 1 > warmup_open_days:
        raise MomentumDatasetError(
            "INSUFFICIENT_SAMPLE_WARMUP",
            "The bound sample does not contain enough history for this lookback.",
        )
    if isinstance(sample, ResearchSampleManifest) and (
        request.label_end_offset_sessions > sample.metrics.future_open_days
    ):
        raise MomentumDatasetError(
            "INSUFFICIENT_SAMPLE_FUTURE",
            "The bound sample does not contain enough future sessions for this label.",
        )


def _parent_reference(bound: BoundResearchSample) -> ParentResearchSampleReference:
    return ParentResearchSampleReference(
        sample_id=bound.manifest.request.sample_id,
        manifest_sha256=_sha256_file(bound.manifest_path),
        manifest_content_hash=bound.manifest.content_hash(),
        request_hash=bound.manifest.request_hash,
        universe_manifest_content_hash=bound.manifest.universe_version.manifest_content_hash,
        market_manifest_content_hash=bound.manifest.market_version.manifest_content_hash,
    )


def _validate_factor_frame(
    frame: pd.DataFrame,
    *,
    expected_rows: int,
    include_window_audit: bool = False,
) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_FACTOR_COLUMNS_V3 if include_window_audit else _FACTOR_COLUMNS,
        expected_rows=expected_rows,
        name="factor_values",
    )
    if frame.duplicated(["dataset_id", "factor_date", "listing_id"]).any():
        raise MomentumDatasetError(
            "DUPLICATE_FACTOR_KEY",
            "Factor rows must be unique by dataset, date, and listing.",
        )
    finite = frame["factor_value"].dropna().map(np.isfinite)
    if not finite.all():
        raise MomentumDatasetError("NON_FINITE_FACTOR", "Factor values must be finite.")
    if include_window_audit:
        if not frame["window_end_date"].eq(frame["factor_date"]).all():
            raise MomentumDatasetError(
                "INVALID_FACTOR_WINDOW_END",
                "Factor window end must equal the factor date.",
            )
        if (frame["window_observation_count"] < 0).any():
            raise MomentumDatasetError(
                "INVALID_FACTOR_WINDOW_COUNT",
                "Factor window observation counts cannot be negative.",
            )
        valid = frame["factor_value"].notna()
        if (
            frame.loc[valid, "window_start_date"].isna().any()
            or frame.loc[valid, "window_observation_count"].eq(0).any()
        ):
            raise MomentumDatasetError(
                "INCOMPLETE_VALID_FACTOR_WINDOW",
                "Every valid factor value requires a non-empty audited window.",
            )
    available = frame["factor_available_at"].dropna()
    factor_dates = pd.to_datetime(frame.loc[available.index, "factor_date"], utc=True)
    if (available.reset_index(drop=True) < factor_dates.reset_index(drop=True)).any():
        raise MomentumDatasetError(
            "FACTOR_AVAILABLE_BEFORE_EVENT",
            "Factor availability cannot precede its factor date.",
        )


def _validate_label_frame(frame: pd.DataFrame, *, expected_rows: int) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_LABEL_COLUMNS,
        expected_rows=expected_rows,
        name="forward_return_labels",
    )
    if frame.duplicated(["dataset_id", "factor_date", "listing_id"]).any():
        raise MomentumDatasetError(
            "DUPLICATE_LABEL_KEY",
            "Label rows must be unique by dataset, date, and listing.",
        )
    if not frame["label_value"].map(np.isfinite).all():
        raise MomentumDatasetError("NON_FINITE_LABEL", "Label values must be finite.")
    if not (
        (frame["label_start_date"] > frame["factor_date"])
        & (frame["label_end_date"] > frame["label_start_date"])
    ).all():
        raise MomentumDatasetError(
            "LABEL_DATE_LEAKAGE",
            "Every label must start after the factor date and end after its start.",
        )
    label_end = pd.to_datetime(frame["label_end_date"], utc=True)
    if (frame["label_available_at"].reset_index(drop=True) < label_end).any():
        raise MomentumDatasetError(
            "LABEL_AVAILABLE_BEFORE_END",
            "A label cannot be available before its ending market date.",
        )


def _validate_observation_frame(frame: pd.DataFrame, *, expected_rows: int) -> None:
    _validate_columns_and_rows(
        frame=frame,
        columns=_OBSERVATION_COLUMNS,
        expected_rows=expected_rows,
        name="aligned_observations",
    )
    if frame.duplicated(["dataset_id", "factor_date", "listing_id"]).any():
        raise MomentumDatasetError(
            "DUPLICATE_OBSERVATION_KEY",
            "Observation rows must be unique by dataset, date, and listing.",
        )
    if not (frame["label_available_at"] > frame["factor_available_at"]).all():
        raise MomentumDatasetError(
            "LABEL_NOT_STRICTLY_FUTURE",
            "Label availability must be strictly later than factor availability.",
        )


def _validate_columns_and_rows(
    *,
    frame: pd.DataFrame,
    columns: tuple[str, ...],
    expected_rows: int,
    name: str,
) -> None:
    if tuple(frame.columns) != columns:
        raise MomentumDatasetError(
            "INVALID_RESEARCH_COLUMNS",
            f"{name} expected {columns}, observed {tuple(frame.columns)}.",
        )
    if len(frame) != expected_rows:
        raise MomentumDatasetError(
            "INVALID_RESEARCH_ROW_COUNT",
            f"{name} expected {expected_rows} rows, observed {len(frame)}.",
        )
    if frame.empty:
        raise MomentumDatasetError("EMPTY_RESEARCH_OUTPUT", f"{name} cannot be empty.")


def _validate_round_trip(
    *,
    factor_path: Path,
    labels_path: Path,
    observations_path: Path,
    expected: _ComputedDataset,
    include_window_audit: bool = False,
) -> None:
    factors = pd.read_parquet(factor_path, engine="pyarrow")
    labels = pd.read_parquet(labels_path, engine="pyarrow")
    observations = pd.read_parquet(observations_path, engine="pyarrow")
    _validate_factor_frame(
        factors,
        expected_rows=len(expected.factors),
        include_window_audit=include_window_audit,
    )
    _validate_label_frame(labels, expected_rows=len(expected.labels))
    _validate_observation_frame(observations, expected_rows=len(expected.observations))
    for observed, source, name in (
        (factors, expected.factors, "factor_values"),
        (labels, expected.labels, "forward_return_labels"),
        (observations, expected.observations, "aligned_observations"),
    ):
        if not observed.equals(source):
            raise MomentumDatasetError(
                "RESEARCH_ROUND_TRIP_FAILED",
                f"{name} changed during Parquet round trip.",
            )


def _file_manifest(
    *,
    root: Path,
    path: Path,
    frame: pd.DataFrame,
    date_column: str,
    schema_version: str = "1",
) -> FileManifest:
    return build_file_manifest(
        root=root,
        file_path=path,
        row_count=len(frame),
        schema_version=schema_version,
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
        raise MomentumDatasetError(
            "RESEARCH_FILE_MISSING",
            f"Cannot verify {entry.relative_path}.",
        ) from exc
    if actual != entry:
        raise MomentumDatasetError(
            "RESEARCH_FILE_CHANGED",
            f"Published research file changed: {entry.relative_path}",
        )


def _report_json(
    *,
    request: _DatasetRequestLike,
    parent: ParentResearchSampleReference,
    metrics: MomentumDatasetMetrics,
) -> str:
    payload = {
        "metrics": metrics.model_dump(mode="json"),
        "parent_sample": parent.model_dump(mode="json"),
        "request_hash": request.content_hash(),
        "status": "PASSED",
    }
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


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
