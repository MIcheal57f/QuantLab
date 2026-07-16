"""Deterministic research-sample selection and immutable parent-version binding."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator, model_validator

from ashare_quant.data.manifest import (
    DataVersionManifest,
    FileManifest,
    ValidationStatus,
    build_file_manifest,
    read_manifest,
)
from ashare_quant.data.publisher import PUBLISHED_MARKET_TABLES, PUBLISHED_UNIVERSE_TABLES
from ashare_quant.data.schema import get_schema
from ashare_quant.data.universe import UniverseRepository

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_SELECTION_METHOD = "sha256_seeded_rank_v1"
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


@dataclass(frozen=True, slots=True)
class ResearchSampleResult:
    """Published sample metadata and whether an existing binding was reused."""

    manifest: ResearchSampleManifest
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

    manifest: ResearchSampleManifest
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


def read_research_sample_manifest(source: Path) -> ResearchSampleManifest:
    """Load a strict research-sample manifest."""

    return ResearchSampleManifest.model_validate_json(source.read_text(encoding="utf-8"))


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
