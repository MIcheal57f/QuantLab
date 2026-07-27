"""Rebuild and verify the portfolio demo from a frozen real-data sample."""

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

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.data.research_sample import BoundResearchSample, load_bound_research_sample
from ashare_quant.execution.pretrade_risk import PreTradeRiskPolicy
from ashare_quant.execution.price_limits import (
    BoundPriceLimits,
    PriceLimitBuilder,
    PriceLimitRequest,
    load_bound_price_limits,
)
from ashare_quant.paper_trading import (
    BoundDailyOperations,
    DailyOperationsBuilder,
    DailyOperationsRequest,
    RiskPolicy,
    load_bound_daily_operations,
)
from ashare_quant.portfolio import (
    BoundTargetPortfolio,
    FactorScoreInput,
    TargetPortfolioBuilder,
    TargetPortfolioRequest,
    load_bound_target_portfolio,
)
from ashare_quant.research import (
    BoundFactorSignals,
    FactorDatasetBuilder,
    FactorDatasetRequest,
    FactorSpec,
    load_bound_factor_signals,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_CHECK_COLUMNS = (
    "demo_id",
    "sequence",
    "category",
    "check_name",
    "status",
    "expected",
    "observed",
    "evidence_artifact_id",
    "message",
)


class EndToEndDemoError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class AcceptanceStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"


class DemoFactorInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_id: str = Field(pattern=_SAFE_ID)
    factor: FactorSpec
    weight: float = Field(default=1.0, gt=0)
    higher_is_better: bool


class EndToEndDemoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    demo_id: str = Field(pattern=_SAFE_ID)
    sample_id: str = Field(pattern=_SAFE_ID)
    analysis_start: date
    analysis_end: date
    factors: tuple[DemoFactorInput, ...] = Field(min_length=3, max_length=3)
    target_portfolio_id: str = Field(pattern=_SAFE_ID)
    price_limit_id: str = Field(pattern=_SAFE_ID)
    trading_dates: tuple[date, ...] = Field(min_length=3)
    top_n: PositiveInt = 5
    minimum_aligned_instruments: PositiveInt = 15
    rebalance_interval_sessions: PositiveInt = 5
    cash_reserve_weight: float = Field(default=0.05, ge=0, lt=1)
    initial_cash_fen: PositiveInt = 100_000_000
    risk_policy: RiskPolicy = RiskPolicy()
    pretrade_risk_policy: PreTradeRiskPolicy = PreTradeRiskPolicy()
    strict_maximum_single_order_notional_fen: PositiveInt = 10_000_000
    expected_selected_instruments: PositiveInt = 20
    expected_factor_rows: PositiveInt = 480
    expected_target_position_rows: PositiveInt = 25
    expected_price_limit_rows: PositiveInt = 1_500
    expected_normal_approved_quantity: PositiveInt = 62_600
    expected_normal_final_equity_fen: PositiveInt = 100_208_496
    expected_strict_approved_quantity: PositiveInt = 32_800
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @model_validator(mode="after")
    def validate_demo(self) -> Self:
        if self.analysis_end < self.analysis_start:
            raise ValueError("analysis_end cannot precede analysis_start.")
        if tuple(sorted(set(self.trading_dates))) != self.trading_dates:
            raise ValueError("trading_dates must be unique and ascending.")
        if self.trading_dates[0] != self.analysis_start:
            raise ValueError("The first demo trading date must equal analysis_start.")
        dataset_ids = [item.dataset_id for item in self.factors]
        if len(dataset_ids) != len(set(dataset_ids)):
            raise ValueError("Demo factor dataset IDs must be unique.")
        if self.top_n > self.minimum_aligned_instruments:
            raise ValueError("top_n cannot exceed minimum_aligned_instruments.")
        if (
            self.strict_maximum_single_order_notional_fen
            >= self.pretrade_risk_policy.maximum_single_order_notional_fen
        ):
            raise ValueError("Strict order notional must be lower than the normal policy.")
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


class DemoArtifactReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    artifact_kind: str
    artifact_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class EndToEndDemoSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    summary_schema_version: str = "1"
    demo_id: str = Field(pattern=_SAFE_ID)
    status: AcceptanceStatus
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")
    sample_id: str = Field(pattern=_SAFE_ID)
    universe_source: str
    market_source: str
    selected_instruments: PositiveInt
    factor_dataset_ids: tuple[str, str, str]
    factor_names: tuple[str, str, str]
    factor_rows: tuple[PositiveInt, PositiveInt, PositiveInt]
    target_portfolio_id: str = Field(pattern=_SAFE_ID)
    target_position_rows: PositiveInt
    generated_rebalance_dates: PositiveInt
    price_limit_id: str = Field(pattern=_SAFE_ID)
    price_limit_rows: PositiveInt
    normal_operations_ids: tuple[str, ...]
    strict_operations_ids: tuple[str, str]
    normal_requested_quantity: PositiveInt
    normal_approved_quantity: PositiveInt
    normal_filled_quantity: PositiveInt
    normal_final_equity_fen: PositiveInt
    strict_requested_quantity: PositiveInt
    strict_approved_quantity: PositiveInt
    strict_filled_quantity: PositiveInt
    strict_target_deviations: PositiveInt
    passed_checks: NonNegativeInt
    failed_checks: NonNegativeInt

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        expected = AcceptanceStatus.FAIL if self.failed_checks else AcceptanceStatus.PASS
        if self.status is not expected:
            raise ValueError("Demo status does not match failed checks.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )


class EndToEndDemoMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: AcceptanceStatus
    total_checks: PositiveInt
    passed_checks: NonNegativeInt
    failed_checks: NonNegativeInt
    factor_datasets: PositiveInt
    factor_rows: PositiveInt
    target_position_rows: PositiveInt
    price_limit_rows: PositiveInt
    normal_sessions: PositiveInt
    strict_sessions: PositiveInt
    normal_filled_quantity: PositiveInt
    strict_filled_quantity: PositiveInt
    strict_target_deviations: PositiveInt


class EndToEndDemoManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    end_to_end_demo_schema_version: str = "1"
    created_at: datetime
    request: EndToEndDemoRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_sample: DemoArtifactReference
    factor_datasets: tuple[DemoArtifactReference, DemoArtifactReference, DemoArtifactReference]
    target_portfolio: DemoArtifactReference
    price_limits: DemoArtifactReference
    normal_operations: tuple[DemoArtifactReference, ...]
    strict_operations: tuple[DemoArtifactReference, DemoArtifactReference]
    summary_file: FileManifest
    acceptance_checks_file: FileManifest
    metrics: EndToEndDemoMetrics

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_utc(self.created_at)
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the demo request.")
        if self.parent_sample.artifact_id != self.request.sample_id:
            raise ValueError("Demo sample reference does not match the request.")
        expected_factors = tuple(item.dataset_id for item in self.request.factors)
        if tuple(item.artifact_id for item in self.factor_datasets) != expected_factors:
            raise ValueError("Demo factor references do not match the request.")
        if self.target_portfolio.artifact_id != self.request.target_portfolio_id:
            raise ValueError("Demo target portfolio reference does not match the request.")
        if self.price_limits.artifact_id != self.request.price_limit_id:
            raise ValueError("Demo price limits reference does not match the request.")
        if len(self.normal_operations) != len(self.request.trading_dates):
            raise ValueError("Normal operations must cover every demo trading date.")
        expected_normal = tuple(
            f"{self.request.demo_id}-ops-normal-{value.strftime('%Y%m%d')}"
            for value in self.request.trading_dates
        )
        expected_strict = tuple(
            f"{self.request.demo_id}-ops-strict-{value.strftime('%Y%m%d')}"
            for value in self.request.trading_dates[:2]
        )
        if tuple(item.artifact_id for item in self.normal_operations) != expected_normal:
            raise ValueError("Normal operations references do not match the demo dates.")
        if tuple(item.artifact_id for item in self.strict_operations) != expected_strict:
            raise ValueError("Strict operations references do not match the demo dates.")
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
class EndToEndDemoResult:
    manifest: EndToEndDemoManifest
    manifest_path: Path
    summary_path: Path
    acceptance_checks_path: Path
    child_artifacts_reused: bool
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundEndToEndDemo:
    manifest: EndToEndDemoManifest
    manifest_path: Path
    summary: EndToEndDemoSummary
    acceptance_checks: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _DemoArtifacts:
    sample: BoundResearchSample
    factors: tuple[BoundFactorSignals, BoundFactorSignals, BoundFactorSignals]
    target: BoundTargetPortfolio
    limits: BoundPriceLimits
    normal: tuple[BoundDailyOperations, ...]
    strict: tuple[BoundDailyOperations, BoundDailyOperations]
    child_artifacts_reused: bool


@dataclass(frozen=True, slots=True)
class _ComputedDemo:
    summary: EndToEndDemoSummary
    checks: pd.DataFrame


class EndToEndDemoBuilder:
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

    def build(self, request: EndToEndDemoRequest) -> EndToEndDemoResult:
        artifacts = self._build_children(request)
        parents = _artifact_references(artifacts)
        artifact_dir = self.output_root / "end_to_end_demos" / request.demo_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                request=request,
                parents=parents,
                child_artifacts_reused=artifacts.child_artifacts_reused,
            )
        if artifact_dir.exists():
            raise EndToEndDemoError(
                "PARTIAL_END_TO_END_DEMO_EXISTS",
                f"Demo directory exists without a manifest: {artifact_dir}",
            )
        computed = _compute_demo(request=request, artifacts=artifacts)
        return self._publish(
            request=request,
            parents=parents,
            computed=computed,
            child_artifacts_reused=artifacts.child_artifacts_reused,
        )

    def _build_children(self, request: EndToEndDemoRequest) -> _DemoArtifacts:
        sample = load_bound_research_sample(
            sample_root=self.sample_root,
            sample_id=request.sample_id,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
        )
        reuse_flags: list[bool] = []
        factor_builder = FactorDatasetBuilder(
            sample_root=self.sample_root,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
            output_root=self.output_root,
            clock=self.clock,
        )
        for item in request.factors:
            result = factor_builder.build(
                FactorDatasetRequest(
                    dataset_id=item.dataset_id,
                    sample_id=request.sample_id,
                    analysis_start=request.analysis_start,
                    analysis_end=request.analysis_end,
                    factor=item.factor,
                    code_commit=request.code_commit,
                )
            )
            reuse_flags.append(result.idempotent_reuse)
        factors = tuple(
            load_bound_factor_signals(dataset_root=self.output_root, dataset_id=item.dataset_id)
            for item in request.factors
        )
        target_result = TargetPortfolioBuilder(
            dataset_roots=(self.output_root,),
            output_root=self.output_root,
            clock=self.clock,
        ).build(
            TargetPortfolioRequest(
                target_portfolio_id=request.target_portfolio_id,
                factor_inputs=tuple(
                    FactorScoreInput(
                        dataset_id=item.dataset_id,
                        weight=item.weight,
                        higher_is_better=item.higher_is_better,
                    )
                    for item in request.factors
                ),
                analysis_start=request.analysis_start,
                analysis_end=request.analysis_end,
                top_n=request.top_n,
                minimum_aligned_instruments=request.minimum_aligned_instruments,
                rebalance_interval_sessions=request.rebalance_interval_sessions,
                cash_reserve_weight=request.cash_reserve_weight,
                code_commit=request.code_commit,
            )
        )
        reuse_flags.append(target_result.idempotent_reuse)
        target = load_bound_target_portfolio(
            target_root=self.output_root,
            target_portfolio_id=request.target_portfolio_id,
        )
        limit_result = PriceLimitBuilder(
            sample_root=self.sample_root,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
            output_root=self.output_root,
            clock=self.clock,
        ).build(
            PriceLimitRequest(
                price_limit_id=request.price_limit_id,
                parent_sample_id=request.sample_id,
                start_date=sample.manifest.request.warmup_start,
                end_date=request.analysis_end,
                code_commit=request.code_commit,
            )
        )
        reuse_flags.append(limit_result.idempotent_reuse)
        limits = load_bound_price_limits(
            price_limit_root=self.output_root,
            price_limit_id=request.price_limit_id,
        )
        normal, normal_reuse = self._run_track(
            request=request,
            track="normal",
            dates=request.trading_dates,
            first_policy=request.pretrade_risk_policy,
        )
        strict_policy = request.pretrade_risk_policy.model_copy(
            update={
                "maximum_single_order_notional_fen": (
                    request.strict_maximum_single_order_notional_fen
                )
            }
        )
        strict, strict_reuse = self._run_track(
            request=request,
            track="strict",
            dates=request.trading_dates[:2],
            first_policy=strict_policy,
        )
        reuse_flags.extend(normal_reuse)
        reuse_flags.extend(strict_reuse)
        return _DemoArtifacts(
            sample=sample,
            factors=factors,
            target=target,
            limits=limits,
            normal=normal,
            strict=(strict[0], strict[1]),
            child_artifacts_reused=all(reuse_flags),
        )

    def _run_track(
        self,
        *,
        request: EndToEndDemoRequest,
        track: str,
        dates: tuple[date, ...],
        first_policy: PreTradeRiskPolicy,
    ) -> tuple[tuple[BoundDailyOperations, ...], tuple[bool, ...]]:
        builder = DailyOperationsBuilder(
            target_root=self.output_root,
            order_root=self.output_root,
            price_limit_root=self.output_root,
            sample_root=self.sample_root,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
            account_root=self.output_root,
            daily_run_root=self.output_root,
            output_root=self.output_root,
            clock=self.clock,
        )
        bound: list[BoundDailyOperations] = []
        reuse: list[bool] = []
        parent_id = None
        account_id = f"{request.demo_id}-{track}-account"
        for index, trading_date in enumerate(dates):
            date_token = trading_date.strftime("%Y%m%d")
            daily_id = f"{request.demo_id}-{track}-{date_token}"
            operations_id = f"{request.demo_id}-ops-{track}-{date_token}"
            result = builder.run(
                DailyOperationsRequest(
                    operations_id=operations_id,
                    daily_run_id=daily_id,
                    trading_date=trading_date,
                    parent_sample_id=request.sample_id,
                    parent_price_limit_id=request.price_limit_id,
                    account_id=account_id,
                    initial_cash_fen=request.initial_cash_fen,
                    signal_target_portfolio_id=(
                        request.target_portfolio_id if index == 0 else None
                    ),
                    parent_daily_run_id=parent_id,
                    risk_policy=request.risk_policy if index == 0 else RiskPolicy(),
                    pretrade_risk_policy=(first_policy if index == 0 else PreTradeRiskPolicy()),
                    code_commit=request.code_commit,
                )
            )
            reuse.append(result.daily_run_reused and result.idempotent_reuse)
            bound.append(
                load_bound_daily_operations(
                    operations_root=self.output_root,
                    operations_id=operations_id,
                )
            )
            parent_id = daily_id
        return tuple(bound), tuple(reuse)

    def _publish(
        self,
        *,
        request: EndToEndDemoRequest,
        parents: tuple[object, ...],
        computed: _ComputedDemo,
        child_artifacts_reused: bool,
    ) -> EndToEndDemoResult:
        artifact_dir = self.output_root / "end_to_end_demos" / request.demo_id
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="end-to-end-demo-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.demo_id
            staged.mkdir()
            paths = _artifact_paths(staged)
            paths["summary"].write_text(
                computed.summary.canonical_json() + "\n",
                encoding="utf-8",
                newline="\n",
            )
            computed.checks.to_parquet(paths["checks"], engine="pyarrow", index=False)
            _verify_round_trip(paths=paths, computed=computed)
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)
        paths = _artifact_paths(artifact_dir)
        sample_ref, factor_refs, target_ref, limit_ref, normal_refs, strict_refs = parents
        summary = computed.summary
        manifest = EndToEndDemoManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_sample=sample_ref,
            factor_datasets=factor_refs,
            target_portfolio=target_ref,
            price_limits=limit_ref,
            normal_operations=normal_refs,
            strict_operations=strict_refs,
            summary_file=_file_manifest(
                root=self.output_root,
                path=paths["summary"],
                rows=1,
            ),
            acceptance_checks_file=_file_manifest(
                root=self.output_root,
                path=paths["checks"],
                rows=len(computed.checks),
            ),
            metrics=EndToEndDemoMetrics(
                status=summary.status,
                total_checks=len(computed.checks),
                passed_checks=summary.passed_checks,
                failed_checks=summary.failed_checks,
                factor_datasets=len(summary.factor_dataset_ids),
                factor_rows=sum(summary.factor_rows),
                target_position_rows=summary.target_position_rows,
                price_limit_rows=summary.price_limit_rows,
                normal_sessions=len(summary.normal_operations_ids),
                strict_sessions=len(summary.strict_operations_ids),
                normal_filled_quantity=summary.normal_filled_quantity,
                strict_filled_quantity=summary.strict_filled_quantity,
                strict_target_deviations=summary.strict_target_deviations,
            ),
        )
        manifest_path = artifact_dir / "manifest.json"
        with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(manifest.canonical_json())
            handle.write("\n")
        return _result(
            manifest=manifest,
            manifest_path=manifest_path,
            root=self.output_root,
            child_artifacts_reused=child_artifacts_reused,
            reused=False,
        )

    def _reuse(
        self,
        *,
        request: EndToEndDemoRequest,
        parents: tuple[object, ...],
        child_artifacts_reused: bool,
    ) -> EndToEndDemoResult:
        bound = load_bound_end_to_end_demo(demo_root=self.output_root, demo_id=request.demo_id)
        sample_ref, factor_refs, target_ref, limit_ref, normal_refs, strict_refs = parents
        if (
            bound.manifest.request != request
            or bound.manifest.parent_sample != sample_ref
            or bound.manifest.factor_datasets != factor_refs
            or bound.manifest.target_portfolio != target_ref
            or bound.manifest.price_limits != limit_ref
            or bound.manifest.normal_operations != normal_refs
            or bound.manifest.strict_operations != strict_refs
        ):
            raise EndToEndDemoError(
                "END_TO_END_DEMO_ID_CONFLICT",
                "demo_id already belongs to different inputs.",
            )
        return _result(
            manifest=bound.manifest,
            manifest_path=bound.manifest_path,
            root=self.output_root,
            child_artifacts_reused=child_artifacts_reused,
            reused=True,
        )


def read_end_to_end_demo_manifest(source: Path) -> EndToEndDemoManifest:
    return EndToEndDemoManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_end_to_end_demo(*, demo_root: Path, demo_id: str) -> BoundEndToEndDemo:
    root = demo_root.resolve()
    manifest_path = root / "end_to_end_demos" / demo_id / "manifest.json"
    if not manifest_path.is_file():
        raise EndToEndDemoError(
            "END_TO_END_DEMO_MANIFEST_NOT_FOUND",
            f"Demo manifest does not exist: {manifest_path}",
        )
    manifest = read_end_to_end_demo_manifest(manifest_path)
    if manifest.request.demo_id != demo_id:
        raise EndToEndDemoError("END_TO_END_DEMO_ID_MISMATCH", "Manifest contains another ID.")
    _verify_manifest_files(root, manifest)
    paths = _manifest_paths(root, manifest)
    bound = BoundEndToEndDemo(
        manifest=manifest,
        manifest_path=manifest_path,
        summary=EndToEndDemoSummary.model_validate_json(paths["summary"].read_text("utf-8")),
        acceptance_checks=pd.read_parquet(paths["checks"], engine="pyarrow"),
    )
    _validate_bound(bound)
    return bound


def _compute_demo(*, request: EndToEndDemoRequest, artifacts: _DemoArtifacts) -> _ComputedDemo:
    normal_signal = artifacts.normal[0].report.outgoing_pretrade
    normal_execution = artifacts.normal[1].report.execution
    strict_signal = artifacts.strict[0].report.outgoing_pretrade
    strict_execution = artifacts.strict[1].report.execution
    if any(
        item is None for item in (normal_signal, normal_execution, strict_signal, strict_execution)
    ):
        raise EndToEndDemoError(
            "END_TO_END_DEMO_STAGE_MISSING",
            "Signal and execution summaries are required for both demo tracks.",
        )
    checks = _acceptance_checks(request=request, artifacts=artifacts)
    passed = int((checks["status"] == AcceptanceStatus.PASS.value).sum())
    failed = int((checks["status"] == AcceptanceStatus.FAIL.value).sum())
    factor_names = tuple(_factor_name(item) for item in artifacts.factors)
    factor_rows = tuple(int(item.manifest.metrics.factor_rows) for item in artifacts.factors)
    summary = EndToEndDemoSummary(
        demo_id=request.demo_id,
        status=AcceptanceStatus.FAIL if failed else AcceptanceStatus.PASS,
        code_commit=request.code_commit,
        sample_id=request.sample_id,
        universe_source=artifacts.sample.manifest.universe_version.source,
        market_source=artifacts.sample.manifest.market_version.source,
        selected_instruments=artifacts.sample.manifest.metrics.market_instruments,
        factor_dataset_ids=tuple(item.dataset_id for item in request.factors),
        factor_names=factor_names,
        factor_rows=factor_rows,
        target_portfolio_id=request.target_portfolio_id,
        target_position_rows=artifacts.target.manifest.metrics.target_position_rows,
        generated_rebalance_dates=artifacts.target.manifest.metrics.generated_rebalance_dates,
        price_limit_id=request.price_limit_id,
        price_limit_rows=artifacts.limits.manifest.metrics.rows,
        normal_operations_ids=tuple(
            item.manifest.request.operations_id for item in artifacts.normal
        ),
        strict_operations_ids=(
            artifacts.strict[0].manifest.request.operations_id,
            artifacts.strict[1].manifest.request.operations_id,
        ),
        normal_requested_quantity=normal_signal.requested_quantity,
        normal_approved_quantity=normal_signal.approved_quantity,
        normal_filled_quantity=normal_execution.filled_quantity,
        normal_final_equity_fen=artifacts.normal[-1].report.daily_report.total_equity_fen,
        strict_requested_quantity=strict_signal.requested_quantity,
        strict_approved_quantity=strict_signal.approved_quantity,
        strict_filled_quantity=strict_execution.filled_quantity,
        strict_target_deviations=artifacts.strict[1].report.daily_report.target_deviations,
        passed_checks=passed,
        failed_checks=failed,
    )
    return _ComputedDemo(summary=summary, checks=checks)


def _acceptance_checks(*, request: EndToEndDemoRequest, artifacts: _DemoArtifacts) -> pd.DataFrame:
    rows: list[dict[str, object]] = []

    def add(
        category: str,
        name: str,
        condition: bool,
        expected: object,
        observed: object,
        evidence: str,
        message: str,
    ) -> None:
        rows.append(
            {
                "demo_id": request.demo_id,
                "sequence": len(rows) + 1,
                "category": category,
                "check_name": name,
                "status": (
                    AcceptanceStatus.PASS.value if condition else AcceptanceStatus.FAIL.value
                ),
                "expected": str(expected),
                "observed": str(observed),
                "evidence_artifact_id": evidence,
                "message": message,
            }
        )

    sample = artifacts.sample
    sources = (sample.manifest.universe_version.source, sample.manifest.market_version.source)
    add(
        "DATA",
        "REAL_BAOSTOCK_PARENTS",
        sources == ("baostock", "baostock"),
        "baostock/baostock",
        "/".join(sources),
        request.sample_id,
        "Universe and market parents must both be real BaoStock versions.",
    )
    selected = sample.manifest.metrics.market_instruments
    add(
        "DATA",
        "FIXED_SAMPLE_SIZE",
        selected == request.expected_selected_instruments,
        request.expected_selected_instruments,
        selected,
        request.sample_id,
        "The deterministic development sample size must match the baseline.",
    )
    sample_hash = sample.manifest.content_hash()
    factor_parent_hashes = tuple(
        item.manifest.parent_sample.manifest_content_hash for item in artifacts.factors
    )
    add(
        "LINEAGE",
        "FACTORS_SHARE_SAMPLE",
        all(value == sample_hash for value in factor_parent_hashes),
        sample_hash,
        ",".join(factor_parent_hashes),
        request.sample_id,
        "All rebuilt factors must bind the same verified sample.",
    )
    names = tuple(_factor_name(item) for item in artifacts.factors)
    expected_names = ("momentum_20", "reversal_5", "volatility_20")
    add(
        "RESEARCH",
        "THREE_FIXED_FACTORS",
        names == expected_names,
        ",".join(expected_names),
        ",".join(names),
        request.target_portfolio_id,
        "The demo must use only the three frozen representative factors.",
    )
    rows_per_factor = tuple(int(item.manifest.metrics.factor_rows) for item in artifacts.factors)
    add(
        "RESEARCH",
        "FACTOR_ROW_COUNTS",
        all(value == request.expected_factor_rows for value in rows_per_factor),
        request.expected_factor_rows,
        ",".join(str(value) for value in rows_per_factor),
        request.target_portfolio_id,
        "Every factor must reproduce the expected row count.",
    )
    target_metrics = artifacts.target.manifest.metrics
    add(
        "PORTFOLIO",
        "TARGET_POSITION_ROWS",
        target_metrics.target_position_rows == request.expected_target_position_rows,
        request.expected_target_position_rows,
        target_metrics.target_position_rows,
        request.target_portfolio_id,
        "Top N target positions must reproduce the frozen baseline.",
    )
    limit_metrics = artifacts.limits.manifest.metrics
    limit_ok = (
        limit_metrics.rows == request.expected_price_limit_rows
        and limit_metrics.unsupported_rows == 0
        and limit_metrics.observed_range_violations == 0
    )
    add(
        "EXECUTION_RULES",
        "PRICE_LIMIT_COVERAGE",
        limit_ok,
        f"rows={request.expected_price_limit_rows},unsupported=0,violations=0",
        (
            f"rows={limit_metrics.rows},unsupported={limit_metrics.unsupported_rows},"
            f"violations={limit_metrics.observed_range_violations}"
        ),
        request.price_limit_id,
        "The execution overlay must cover the sample without unsupported rows.",
    )
    normal_signal = artifacts.normal[0].report.outgoing_pretrade
    normal_execution = artifacts.normal[1].report.execution
    assert normal_signal is not None and normal_execution is not None
    normal_ok = (
        normal_signal.requested_quantity == request.expected_normal_approved_quantity
        and normal_signal.approved_quantity == request.expected_normal_approved_quantity
        and normal_execution.filled_quantity == request.expected_normal_approved_quantity
    )
    add(
        "NORMAL_TRACK",
        "NORMAL_APPROVAL_AND_FILL",
        normal_ok,
        request.expected_normal_approved_quantity,
        (
            f"requested={normal_signal.requested_quantity},"
            f"approved={normal_signal.approved_quantity},"
            f"filled={normal_execution.filled_quantity}"
        ),
        artifacts.normal[1].manifest.request.operations_id,
        "Normal risk approval and Broker fill must preserve the baseline quantity.",
    )
    normal_reconciliation_ok = (
        artifacts.normal[1].report.daily_report.target_deviations == 0
        and artifacts.normal[1].report.daily_report.account_mismatches == 0
    )
    add(
        "NORMAL_TRACK",
        "NORMAL_RECONCILIATION",
        normal_reconciliation_ok,
        "target_deviations=0,account_mismatches=0",
        (
            f"target_deviations={artifacts.normal[1].report.daily_report.target_deviations},"
            f"account_mismatches={artifacts.normal[1].report.daily_report.account_mismatches}"
        ),
        artifacts.normal[1].manifest.request.operations_id,
        "The normal account must match Broker and reach every target.",
    )
    normal_warnings = sum(item.report.warning_alerts for item in artifacts.normal)
    add(
        "NORMAL_TRACK",
        "NORMAL_OPERATIONS_CLEAR",
        normal_warnings == 0,
        0,
        normal_warnings,
        artifacts.normal[-1].manifest.request.operations_id,
        "The normal operations chain must not require operator review.",
    )
    normal_final_equity = artifacts.normal[-1].report.daily_report.total_equity_fen
    add(
        "NORMAL_TRACK",
        "NORMAL_FINAL_EQUITY",
        normal_final_equity == request.expected_normal_final_equity_fen,
        request.expected_normal_final_equity_fen,
        normal_final_equity,
        artifacts.normal[-1].manifest.request.operations_id,
        "The final close valuation must reproduce the frozen baseline.",
    )
    settlement = artifacts.normal[2].report.daily_report
    add(
        "ACCOUNT",
        "T1_RELEASE",
        settlement.sellable_quantity == settlement.total_quantity
        and settlement.locked_quantity == 0,
        "all sellable",
        f"sellable={settlement.sellable_quantity},locked={settlement.locked_quantity}",
        artifacts.normal[2].manifest.request.operations_id,
        "The no-trade day must release all T+1 locked shares.",
    )
    strict_signal = artifacts.strict[0].report.outgoing_pretrade
    strict_execution = artifacts.strict[1].report.execution
    assert strict_signal is not None and strict_execution is not None
    strict_ok = (
        strict_signal.approved_quantity == request.expected_strict_approved_quantity
        and strict_signal.scaled_orders == request.top_n
        and strict_execution.filled_quantity == request.expected_strict_approved_quantity
    )
    add(
        "STRICT_TRACK",
        "STRICT_SCALE_AND_FILL",
        strict_ok,
        f"approved={request.expected_strict_approved_quantity},scaled={request.top_n}",
        (
            f"approved={strict_signal.approved_quantity},scaled={strict_signal.scaled_orders},"
            f"filled={strict_execution.filled_quantity}"
        ),
        artifacts.strict[1].manifest.request.operations_id,
        "Strict risk limits must constrain the quantity consumed by Broker.",
    )
    deviations = artifacts.strict[1].report.daily_report.target_deviations
    add(
        "STRICT_TRACK",
        "STRICT_DEVIATIONS_VISIBLE",
        deviations == request.top_n,
        request.top_n,
        deviations,
        artifacts.strict[1].manifest.request.operations_id,
        "Every scaled target must remain visible as an execution deviation.",
    )
    strict_warnings = tuple(item.report.warning_alerts for item in artifacts.strict)
    add(
        "STRICT_TRACK",
        "STRICT_WARNINGS_VISIBLE",
        strict_warnings == (request.top_n, request.top_n),
        f"{request.top_n},{request.top_n}",
        f"{strict_warnings[0]},{strict_warnings[1]}",
        artifacts.strict[1].manifest.request.operations_id,
        "Strict scaling and execution deviations must both require review.",
    )
    critical_alerts = sum(
        item.report.critical_alerts for item in (*artifacts.normal, *artifacts.strict)
    )
    add(
        "OPERATIONS",
        "NO_CRITICAL_ALERTS",
        critical_alerts == 0,
        0,
        critical_alerts,
        request.demo_id,
        "The accepted demo may contain strict warnings but no critical control failure.",
    )
    return pd.DataFrame(rows, columns=_CHECK_COLUMNS)


def _factor_name(factor: BoundFactorSignals) -> str:
    metadata = getattr(factor.manifest, "factor_metadata", None)
    if metadata is not None:
        return metadata.name
    return "momentum_20"


def _artifact_references(artifacts: _DemoArtifacts) -> tuple[object, ...]:
    sample = _reference(
        kind="research_sample",
        artifact_id=artifacts.sample.manifest.request.sample_id,
        manifest_path=artifacts.sample.manifest_path,
        content_hash=artifacts.sample.manifest.content_hash(),
    )
    factors = tuple(
        _reference(
            kind="factor_dataset",
            artifact_id=item.manifest.request.dataset_id,
            manifest_path=item.manifest_path,
            content_hash=item.manifest.content_hash(),
        )
        for item in artifacts.factors
    )
    target = _reference(
        kind="target_portfolio",
        artifact_id=artifacts.target.manifest.request.target_portfolio_id,
        manifest_path=artifacts.target.manifest_path,
        content_hash=artifacts.target.manifest.content_hash(),
    )
    limits = _reference(
        kind="price_limits",
        artifact_id=artifacts.limits.manifest.request.price_limit_id,
        manifest_path=artifacts.limits.manifest_path,
        content_hash=artifacts.limits.manifest.content_hash(),
    )
    normal = tuple(_operations_reference(item) for item in artifacts.normal)
    strict = tuple(_operations_reference(item) for item in artifacts.strict)
    return sample, factors, target, limits, normal, strict


def _operations_reference(operations: BoundDailyOperations) -> DemoArtifactReference:
    return _reference(
        kind="paper_operations",
        artifact_id=operations.manifest.request.operations_id,
        manifest_path=operations.manifest_path,
        content_hash=operations.manifest.content_hash(),
    )


def _reference(
    *, kind: str, artifact_id: str, manifest_path: Path, content_hash: str
) -> DemoArtifactReference:
    return DemoArtifactReference(
        artifact_kind=kind,
        artifact_id=artifact_id,
        manifest_sha256=_sha256_file(manifest_path),
        manifest_content_hash=content_hash,
    )


def _artifact_paths(root: Path) -> dict[str, Path]:
    return {
        "summary": root / "demo_summary.json",
        "checks": root / "acceptance_checks.parquet",
    }


def _manifest_paths(root: Path, manifest: EndToEndDemoManifest) -> dict[str, Path]:
    return {
        "summary": root / manifest.summary_file.relative_path,
        "checks": root / manifest.acceptance_checks_file.relative_path,
    }


def _file_manifest(*, root: Path, path: Path, rows: int) -> FileManifest:
    return build_file_manifest(
        root=root,
        file_path=path,
        row_count=rows,
        schema_version="1",
    )


def _verify_round_trip(*, paths: dict[str, Path], computed: _ComputedDemo) -> None:
    summary = EndToEndDemoSummary.model_validate_json(paths["summary"].read_text("utf-8"))
    if summary != computed.summary:
        raise EndToEndDemoError(
            "END_TO_END_DEMO_SUMMARY_CHANGED",
            "Demo summary changed during JSON round trip.",
        )
    observed = pd.read_parquet(paths["checks"], engine="pyarrow")
    try:
        pd.testing.assert_frame_equal(observed, computed.checks, check_dtype=False)
    except AssertionError as exc:
        raise EndToEndDemoError(
            "END_TO_END_DEMO_CHECKS_CHANGED",
            "Acceptance checks changed during Parquet round trip.",
        ) from exc


def _verify_manifest_files(root: Path, manifest: EndToEndDemoManifest) -> None:
    for entry in (manifest.summary_file, manifest.acceptance_checks_file):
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
            raise EndToEndDemoError(
                "END_TO_END_DEMO_FILE_MISSING",
                f"Cannot verify {entry.relative_path}.",
            ) from exc
        if actual != entry:
            raise EndToEndDemoError(
                "END_TO_END_DEMO_FILE_CHANGED",
                f"Demo file changed: {entry.relative_path}",
            )
    local_references = [
        *(("research_datasets", item) for item in manifest.factor_datasets),
        ("target_portfolios", manifest.target_portfolio),
        ("execution_price_limits", manifest.price_limits),
        *(("paper_operations", item) for item in manifest.normal_operations),
        *(("paper_operations", item) for item in manifest.strict_operations),
    ]
    for kind, reference in local_references:
        path = root / kind / reference.artifact_id / "manifest.json"
        if not path.is_file():
            raise EndToEndDemoError(
                "END_TO_END_DEMO_CHILD_MISSING",
                f"Demo child manifest is missing: {path}",
            )
        if _sha256_file(path) != reference.manifest_sha256:
            raise EndToEndDemoError(
                "END_TO_END_DEMO_CHILD_CHANGED",
                f"Demo child manifest changed: {path}",
            )


def _validate_bound(bound: BoundEndToEndDemo) -> None:
    if tuple(bound.acceptance_checks.columns) != _CHECK_COLUMNS:
        raise EndToEndDemoError("END_TO_END_CHECK_SCHEMA_MISMATCH", "Invalid checks.")
    if bound.acceptance_checks.empty or bound.acceptance_checks.duplicated("sequence").any():
        raise EndToEndDemoError(
            "INVALID_END_TO_END_CHECKS",
            "Acceptance checks must be non-empty and uniquely sequenced.",
        )
    metrics = bound.manifest.metrics
    if len(bound.acceptance_checks) != metrics.total_checks:
        raise EndToEndDemoError(
            "END_TO_END_CHECK_METRIC_MISMATCH",
            "Acceptance check rows do not match the manifest.",
        )
    if bound.summary.status is not metrics.status:
        raise EndToEndDemoError(
            "END_TO_END_STATUS_MISMATCH",
            "Demo summary and manifest statuses differ.",
        )


def _result(
    *,
    manifest: EndToEndDemoManifest,
    manifest_path: Path,
    root: Path,
    child_artifacts_reused: bool,
    reused: bool,
) -> EndToEndDemoResult:
    paths = _manifest_paths(root, manifest)
    return EndToEndDemoResult(
        manifest=manifest,
        manifest_path=manifest_path,
        summary_path=paths["summary"],
        acceptance_checks_path=paths["checks"],
        child_artifacts_reused=child_artifacts_reused,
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
