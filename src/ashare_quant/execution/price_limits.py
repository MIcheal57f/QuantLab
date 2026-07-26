"""Derive audited execution price limits for the bounded 2024 A-share sample."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Self

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.data.research_sample import BoundResearchSample, load_bound_research_sample

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_RULE_VERSION = "CN_A_SHARE_2024_V1"
_SUPPORTED_START = date(2024, 1, 1)
_SUPPORTED_END = date(2024, 12, 31)
_LONG_LISTED_CUTOFF = date(2023, 1, 1)
_LIMIT_COLUMNS = (
    "price_limit_id",
    "rule_version",
    "listing_id",
    "symbol",
    "exchange",
    "trading_date",
    "board_rule",
    "board_source",
    "is_st",
    "is_suspended",
    "prev_close",
    "price_tick",
    "limit_rate",
    "limit_up",
    "limit_down",
    "observed_high",
    "observed_low",
    "status",
    "reason",
)


class PriceLimitError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class PriceLimitStatus(StrEnum):
    SUPPORTED = "SUPPORTED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNSUPPORTED = "UNSUPPORTED"


class PriceLimitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    price_limit_id: str = Field(pattern=_SAFE_ID)
    parent_sample_id: str = Field(pattern=_SAFE_ID)
    start_date: date
    end_date: date
    rule_version: Literal["CN_A_SHARE_2024_V1"] = _RULE_VERSION
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end_date < self.start_date:
            raise ValueError("end_date cannot precede start_date.")
        if self.start_date < _SUPPORTED_START or self.end_date > _SUPPORTED_END:
            raise ValueError("CN_A_SHARE_2024_V1 only supports dates within calendar year 2024.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class ParentSampleReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sample_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    market_manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class PriceLimitMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rows: PositiveInt
    supported_rows: NonNegativeInt
    suspended_rows: NonNegativeInt
    unsupported_rows: NonNegativeInt
    main_board_rows: NonNegativeInt
    chinext_rows: NonNegativeInt
    st_rows: NonNegativeInt
    observed_range_violations: NonNegativeInt
    start_date: date
    end_date: date


class PriceLimitManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    price_limit_schema_version: str = "1"
    created_at: datetime
    request: PriceLimitRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_sample: ParentSampleReference
    derivation_method: str = "PREV_CLOSE_RATE_ROUND_HALF_UP_TO_TICK"
    price_limits_file: FileManifest
    metrics: PriceLimitMetrics

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_utc(self.created_at)
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the embedded request.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class PriceLimitResult:
    manifest: PriceLimitManifest
    manifest_path: Path
    price_limits_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundPriceLimits:
    manifest: PriceLimitManifest
    manifest_path: Path
    price_limits: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _ComputedPriceLimits:
    frame: pd.DataFrame
    metrics: PriceLimitMetrics


class PriceLimitBuilder:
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

    def build(self, request: PriceLimitRequest) -> PriceLimitResult:
        sample = load_bound_research_sample(
            sample_root=self.sample_root,
            sample_id=request.parent_sample_id,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
        )
        computed = _compute_price_limits(request=request, sample=sample)
        parent = _sample_reference(sample)
        artifact_dir = self.output_root / "execution_price_limits" / request.price_limit_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(manifest_path=manifest_path, request=request, parent=parent)
        if artifact_dir.exists():
            raise PriceLimitError(
                "PARTIAL_PRICE_LIMIT_ARTIFACT_EXISTS",
                f"Price-limit directory exists without a manifest: {artifact_dir}",
            )
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="price-limits-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.price_limit_id
            staged.mkdir()
            limits_path = staged / "price_limits.parquet"
            computed.frame.to_parquet(limits_path, engine="pyarrow", index=False)
            observed = pd.read_parquet(limits_path, engine="pyarrow")
            _validate_price_limits(observed, expected_rows=len(computed.frame))
            if not observed.equals(computed.frame):
                raise PriceLimitError(
                    "PRICE_LIMIT_ROUND_TRIP_FAILED", "Price limits changed during round trip."
                )
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)
        limits_path = artifact_dir / "price_limits.parquet"
        manifest = PriceLimitManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_sample=parent,
            price_limits_file=build_file_manifest(
                root=self.output_root,
                file_path=limits_path,
                row_count=len(computed.frame),
                schema_version="1",
                min_date=request.start_date,
                max_date=request.end_date,
            ),
            metrics=computed.metrics,
        )
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return PriceLimitResult(manifest, manifest_path, limits_path, False)

    def _reuse(
        self,
        *,
        manifest_path: Path,
        request: PriceLimitRequest,
        parent: ParentSampleReference,
    ) -> PriceLimitResult:
        manifest = read_price_limit_manifest(manifest_path)
        if manifest.request != request or manifest.parent_sample != parent:
            raise PriceLimitError(
                "PRICE_LIMIT_ID_CONFLICT", "price_limit_id already belongs to different inputs."
            )
        limits_path = self.output_root / manifest.price_limits_file.relative_path
        _verify_file(self.output_root, manifest.price_limits_file)
        _validate_price_limits(
            pd.read_parquet(limits_path, engine="pyarrow"),
            expected_rows=manifest.price_limits_file.row_count,
        )
        return PriceLimitResult(manifest, manifest_path, limits_path, True)


def read_price_limit_manifest(source: Path) -> PriceLimitManifest:
    return PriceLimitManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_price_limits(*, price_limit_root: Path, price_limit_id: str) -> BoundPriceLimits:
    root = price_limit_root.resolve()
    manifest_path = root / "execution_price_limits" / price_limit_id / "manifest.json"
    if not manifest_path.is_file():
        raise PriceLimitError(
            "PRICE_LIMIT_MANIFEST_NOT_FOUND",
            f"Price-limit manifest does not exist: {manifest_path}",
        )
    manifest = read_price_limit_manifest(manifest_path)
    if manifest.request.price_limit_id != price_limit_id:
        raise PriceLimitError(
            "PRICE_LIMIT_ID_MISMATCH",
            f"Manifest contains {manifest.request.price_limit_id}, expected {price_limit_id}.",
        )
    _verify_file(root, manifest.price_limits_file)
    path = root / manifest.price_limits_file.relative_path
    frame = pd.read_parquet(path, engine="pyarrow")
    _validate_price_limits(frame, expected_rows=manifest.price_limits_file.row_count)
    return BoundPriceLimits(manifest=manifest, manifest_path=manifest_path, price_limits=frame)


def _compute_price_limits(
    *, request: PriceLimitRequest, sample: BoundResearchSample
) -> _ComputedPriceLimits:
    selected_ids = set(sample.selected_instruments["listing_id"])
    frames = sample.market_version.frames
    instruments = frames["instruments"].loc[
        frames["instruments"]["listing_id"].isin(selected_ids),
        [
            "listing_id",
            "symbol",
            "ticker",
            "exchange",
            "asset_type",
            "list_date",
            "price_tick",
        ],
    ]
    status = frames["daily_status"].loc[
        frames["daily_status"]["listing_id"].isin(selected_ids)
        & frames["daily_status"]["trading_date"].between(request.start_date, request.end_date),
        ["listing_id", "trading_date", "is_suspended", "is_st"],
    ]
    bars = frames["bars_daily"].loc[
        frames["bars_daily"]["listing_id"].isin(selected_ids)
        & frames["bars_daily"]["trading_date"].between(request.start_date, request.end_date),
        ["listing_id", "trading_date", "prev_close", "high", "low"],
    ]
    if status.empty:
        raise PriceLimitError("NO_STATUS_ROWS", "No daily status rows exist in the request range.")
    try:
        merged = status.merge(
            instruments, on="listing_id", how="left", validate="many_to_one"
        ).merge(bars, on=["listing_id", "trading_date"], how="left", validate="one_to_one")
    except pd.errors.MergeError as exc:
        raise PriceLimitError("DUPLICATE_PRICE_LIMIT_INPUT", str(exc)) from exc
    rows = [_derive_row(request=request, row=row) for row in merged.itertuples(index=False)]
    frame = pd.DataFrame(rows, columns=_LIMIT_COLUMNS).sort_values(
        ["trading_date", "listing_id"], kind="stable", ignore_index=True
    )
    _validate_price_limits(frame, expected_rows=len(frame))
    supported = frame["status"] == PriceLimitStatus.SUPPORTED
    suspended = frame["status"] == PriceLimitStatus.NOT_APPLICABLE
    unsupported = frame["status"] == PriceLimitStatus.UNSUPPORTED
    metrics = PriceLimitMetrics(
        rows=len(frame),
        supported_rows=int(supported.sum()),
        suspended_rows=int(suspended.sum()),
        unsupported_rows=int(unsupported.sum()),
        main_board_rows=int(frame["board_rule"].isin(["SSE_MAIN", "SZSE_MAIN"]).sum()),
        chinext_rows=int(frame["board_rule"].eq("CHINEXT").sum()),
        st_rows=int(frame["is_st"].sum()),
        observed_range_violations=int(frame["reason"].eq("OBSERVED_PRICE_OUTSIDE_LIMIT").sum()),
        start_date=request.start_date,
        end_date=request.end_date,
    )
    return _ComputedPriceLimits(frame=frame, metrics=metrics)


def _derive_row(*, request: PriceLimitRequest, row: object) -> dict[str, object]:
    board = _board_rule(exchange=str(row.exchange), ticker=str(row.ticker))
    base: dict[str, object] = {
        "price_limit_id": request.price_limit_id,
        "rule_version": request.rule_version,
        "listing_id": row.listing_id,
        "symbol": row.symbol,
        "exchange": row.exchange,
        "trading_date": row.trading_date,
        "board_rule": board,
        "board_source": "VALIDATED_EXCHANGE_TICKER_PREFIX" if board else None,
        "is_st": bool(row.is_st),
        "is_suspended": bool(row.is_suspended),
        "prev_close": float(row.prev_close) if pd.notna(row.prev_close) else None,
        "price_tick": float(row.price_tick) if pd.notna(row.price_tick) else None,
        "limit_rate": None,
        "limit_up": None,
        "limit_down": None,
        "observed_high": float(row.high) if pd.notna(row.high) else None,
        "observed_low": float(row.low) if pd.notna(row.low) else None,
        "status": PriceLimitStatus.UNSUPPORTED,
        "reason": None,
    }
    if row.asset_type != "COMMON_STOCK":
        return _reject(base, "UNSUPPORTED_ASSET_TYPE")
    if board is None:
        return _reject(base, "UNSUPPORTED_EXCHANGE_TICKER_PREFIX")
    if row.list_date >= _LONG_LISTED_CUTOFF:
        return _reject(base, "NEW_LISTING_RULE_NOT_SUPPORTED")
    if bool(row.is_suspended):
        base["status"] = PriceLimitStatus.NOT_APPLICABLE
        base["reason"] = "SUSPENDED"
        return base
    if pd.isna(row.prev_close) or Decimal(str(row.prev_close)) <= 0:
        return _reject(base, "MISSING_PREV_CLOSE")
    if pd.isna(row.price_tick) or Decimal(str(row.price_tick)) <= 0:
        return _reject(base, "INVALID_PRICE_TICK")
    if pd.isna(row.high) or pd.isna(row.low):
        return _reject(base, "MISSING_DAILY_BAR")
    rate = _limit_rate(board=board, is_st=bool(row.is_st))
    previous_close = Decimal(str(row.prev_close))
    tick = Decimal(str(row.price_tick))
    limit_up = _round_to_tick(previous_close * (Decimal(1) + rate), tick)
    limit_down = _round_to_tick(previous_close * (Decimal(1) - rate), tick)
    base.update(
        {
            "limit_rate": float(rate),
            "limit_up": float(limit_up),
            "limit_down": float(limit_down),
        }
    )
    high = Decimal(str(row.high))
    low = Decimal(str(row.low))
    if high > limit_up or low < limit_down:
        return _reject(base, "OBSERVED_PRICE_OUTSIDE_LIMIT")
    base["status"] = PriceLimitStatus.SUPPORTED
    return base


def _reject(row: dict[str, object], reason: str) -> dict[str, object]:
    row["status"] = PriceLimitStatus.UNSUPPORTED
    row["reason"] = reason
    return row


def _board_rule(*, exchange: str, ticker: str) -> str | None:
    if exchange == "SSE" and ticker.startswith(("600", "601", "603", "605")):
        return "SSE_MAIN"
    if exchange == "SZSE" and ticker.startswith(("000", "001", "002", "003")):
        return "SZSE_MAIN"
    if exchange == "SZSE" and ticker.startswith(("300", "301")):
        return "CHINEXT"
    return None


def _limit_rate(*, board: str, is_st: bool) -> Decimal:
    if board == "CHINEXT":
        return Decimal("0.20")
    if is_st:
        return Decimal("0.05")
    return Decimal("0.10")


def _round_to_tick(value: Decimal, tick: Decimal) -> Decimal:
    return (value / tick).quantize(Decimal(1), rounding=ROUND_HALF_UP) * tick


def _validate_price_limits(frame: pd.DataFrame, *, expected_rows: int) -> None:
    if tuple(frame.columns) != _LIMIT_COLUMNS:
        raise PriceLimitError("PRICE_LIMIT_SCHEMA_MISMATCH", "Price-limit columns are invalid.")
    if len(frame) != expected_rows or frame.empty:
        raise PriceLimitError("PRICE_LIMIT_ROW_COUNT_MISMATCH", "Price-limit row count is invalid.")
    if frame.duplicated(["listing_id", "trading_date"]).any():
        raise PriceLimitError("DUPLICATE_PRICE_LIMIT", "Price-limit keys must be unique.")
    supported = frame["status"] == PriceLimitStatus.SUPPORTED
    required = ["board_rule", "prev_close", "price_tick", "limit_rate", "limit_up", "limit_down"]
    if frame.loc[supported, required].isna().any().any():
        raise PriceLimitError("INCOMPLETE_SUPPORTED_LIMIT", "Supported rows require all limits.")
    if frame.loc[supported, "reason"].notna().any():
        raise PriceLimitError("INVALID_SUPPORTED_REASON", "Supported rows cannot have reasons.")
    if frame.loc[~supported, "reason"].isna().any():
        raise PriceLimitError("MISSING_LIMIT_REASON", "Non-supported rows require reasons.")
    if (frame.loc[supported, "limit_up"] <= frame.loc[supported, "limit_down"]).any():
        raise PriceLimitError("INVALID_LIMIT_ORDER", "limit_up must exceed limit_down.")


def _sample_reference(sample: BoundResearchSample) -> ParentSampleReference:
    manifest = sample.manifest
    return ParentSampleReference(
        sample_id=manifest.request.sample_id,
        manifest_sha256=_sha256_file(sample.manifest_path),
        manifest_content_hash=manifest.content_hash(),
        request_hash=manifest.request_hash,
        market_manifest_content_hash=manifest.market_version.manifest_content_hash,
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
        raise PriceLimitError(
            "PRICE_LIMIT_FILE_MISSING", f"Cannot verify {entry.relative_path}."
        ) from exc
    if actual != entry:
        raise PriceLimitError(
            "PRICE_LIMIT_FILE_CHANGED", f"Price-limit file changed: {entry.relative_path}"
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
