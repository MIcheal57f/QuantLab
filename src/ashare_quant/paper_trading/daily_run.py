"""Advance one A-share paper account by exactly one common trading session."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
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
    model_validator,
)

from ashare_quant.data.manifest import FileManifest, build_file_manifest
from ashare_quant.data.research_sample import BoundResearchSample, load_bound_research_sample
from ashare_quant.execution.account_ledger import (
    AccountLedgerBuilder,
    AccountLedgerRequest,
    AccountStateSnapshot,
    BoundAccountLedger,
    account_snapshot_for_date,
    load_bound_account_ledger,
)
from ashare_quant.execution.broker import (
    BoundBrokerSimulation,
    BrokerSimulationRequest,
    BrokerSimulator,
    load_bound_broker_simulation,
)
from ashare_quant.execution.order_plan import (
    BoundOrderPlan,
    OrderPlanBuilder,
    OrderPlanRequest,
    load_bound_order_plan,
)
from ashare_quant.execution.pretrade_risk import (
    BoundPreTradeRisk,
    PreTradeRiskBuilder,
    PreTradeRiskPolicy,
    PreTradeRiskRequest,
    load_bound_pretrade_risk,
)
from ashare_quant.execution.price_limits import BoundPriceLimits, load_bound_price_limits
from ashare_quant.valuation import DailyAccountValuation, value_account_at_close

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_POSITION_COLUMNS = (
    "daily_run_id",
    "trading_date",
    "account_ledger_id",
    "listing_id",
    "symbol",
    "quantity",
    "sellable_quantity",
    "locked_quantity",
    "cost_basis_fen",
    "mark_price",
    "mark_price_source",
    "market_value_fen",
    "unrealized_pnl_fen",
    "position_weight",
)
_RISK_COLUMNS = (
    "daily_run_id",
    "trading_date",
    "check_name",
    "scope",
    "listing_id",
    "observed_value",
    "limit_value",
    "status",
    "message",
)
_RECONCILIATION_COLUMNS = (
    "daily_run_id",
    "trading_date",
    "listing_id",
    "symbol",
    "target_quantity",
    "expected_quantity",
    "actual_quantity",
    "target_difference",
    "account_difference",
    "status",
    "reason",
)


class DailyPaperRunError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class DailyRunState(StrEnum):
    STARTED = "STARTED"
    EXECUTION_PROCESSED = "EXECUTION_PROCESSED"
    ACCOUNT_READY = "ACCOUNT_READY"
    VALUED = "VALUED"
    RISK_CHECKED = "RISK_CHECKED"
    RECONCILED = "RECONCILED"
    SIGNAL_PROCESSED = "SIGNAL_PROCESSED"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"


class RiskStatus(StrEnum):
    PASS = "PASS"
    BREACH = "BREACH"


class ReconciliationStatus(StrEnum):
    MATCHED = "MATCHED"
    EXECUTION_DEVIATION = "EXECUTION_DEVIATION"
    ACCOUNT_MISMATCH = "ACCOUNT_MISMATCH"


class SignalStatus(StrEnum):
    NONE = "NONE"
    ORDER_GENERATED = "ORDER_GENERATED"
    BLOCKED_BY_RISK = "BLOCKED_BY_RISK"


class RunOverallStatus(StrEnum):
    PASS = "PASS"
    ATTENTION = "ATTENTION"


class RiskPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    minimum_cash_weight: float = Field(default=0.02, ge=0, le=1)
    maximum_single_position_weight: float = Field(default=0.25, gt=0, le=1)
    maximum_position_count: PositiveInt = 10
    maximum_drawdown: float = Field(default=0.10, ge=0, le=1)


class DailyPaperRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    daily_run_id: str = Field(pattern=_SAFE_ID)
    trading_date: date
    parent_sample_id: str = Field(pattern=_SAFE_ID)
    parent_price_limit_id: str = Field(pattern=_SAFE_ID)
    account_id: str = Field(pattern=_SAFE_ID)
    initial_cash_fen: PositiveInt
    incoming_order_plan_id: str | None = Field(default=None, pattern=_SAFE_ID)
    incoming_pretrade_risk_id: str | None = Field(default=None, pattern=_SAFE_ID)
    signal_target_portfolio_id: str | None = Field(default=None, pattern=_SAFE_ID)
    parent_account_ledger_id: str | None = Field(default=None, pattern=_SAFE_ID)
    parent_daily_run_id: str | None = Field(default=None, pattern=_SAFE_ID)
    risk_policy: RiskPolicy = RiskPolicy()
    pretrade_risk_enabled: bool = False
    pretrade_risk_policy: PreTradeRiskPolicy = PreTradeRiskPolicy()
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @model_validator(mode="after")
    def validate_parent_state(self) -> Self:
        if self.parent_account_ledger_id is not None and self.parent_daily_run_id is None:
            raise ValueError("A parent account ledger requires a parent daily run.")
        if not self.pretrade_risk_enabled and self.incoming_pretrade_risk_id is not None:
            raise ValueError("Incoming pre-trade risk requires pretrade_risk_enabled.")
        if not self.pretrade_risk_enabled and self.pretrade_risk_policy != PreTradeRiskPolicy():
            raise ValueError("Disabled pre-trade risk cannot carry a non-default hidden policy.")
        if (
            self.pretrade_risk_enabled
            and self.incoming_order_plan_id is not None
            and self.incoming_pretrade_risk_id is None
        ):
            raise ValueError("Risk-enabled incoming orders require a pre-trade risk artifact.")
        return self

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        if not self.pretrade_risk_enabled:
            payload.pop("incoming_pretrade_risk_id")
            payload.pop("pretrade_risk_enabled")
            payload.pop("pretrade_risk_policy")
        return json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class DailyRunStateSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    daily_run_id: str = Field(pattern=_SAFE_ID)
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: DailyRunState
    last_completed_state: DailyRunState | None = None
    attempt: PositiveInt
    updated_at: datetime
    error_code: str | None = None
    error_message: str | None = None

    @model_validator(mode="after")
    def validate_state(self) -> Self:
        _require_utc(self.updated_at)
        if self.state is DailyRunState.FAILED and not self.error_code:
            raise ValueError("FAILED state requires error_code.")
        if self.state is not DailyRunState.FAILED and (
            self.error_code is not None or self.error_message is not None
        ):
            raise ValueError("Successful states cannot retain an error.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )


class ArtifactReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    artifact_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class DailyPaperReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    report_schema_version: str = "1"
    daily_run_id: str = Field(pattern=_SAFE_ID)
    trading_date: date
    account_id: str = Field(pattern=_SAFE_ID)
    account_ledger_id: str = Field(pattern=_SAFE_ID)
    account_updated: bool
    incoming_order_plan_id: str | None = Field(default=None, pattern=_SAFE_ID)
    incoming_pretrade_risk_id: str | None = Field(default=None, pattern=_SAFE_ID)
    broker_run_id: str | None = Field(default=None, pattern=_SAFE_ID)
    outgoing_order_plan_id: str | None = Field(default=None, pattern=_SAFE_ID)
    outgoing_pretrade_risk_id: str | None = Field(default=None, pattern=_SAFE_ID)
    next_execution_date: date | None = None
    signal_status: SignalStatus
    overall_status: RunOverallStatus
    initial_cash_fen: PositiveInt
    previous_equity_fen: PositiveInt
    cash_fen: NonNegativeInt
    market_value_fen: NonNegativeInt
    total_equity_fen: PositiveInt
    high_water_mark_fen: PositiveInt
    daily_return: float
    cumulative_return: float
    drawdown: float = Field(ge=-1, le=0)
    position_count: NonNegativeInt
    total_quantity: NonNegativeInt
    sellable_quantity: NonNegativeInt
    locked_quantity: NonNegativeInt
    cost_basis_fen: NonNegativeInt
    realized_pnl_fen: int
    unrealized_pnl_fen: int
    total_pnl_fen: int
    input_orders: NonNegativeInt
    filled_orders: NonNegativeInt
    rejected_orders: NonNegativeInt
    skipped_orders: NonNegativeInt
    trading_cost_fen: NonNegativeInt
    risk_breaches: NonNegativeInt
    target_deviations: NonNegativeInt
    account_mismatches: NonNegativeInt

    @model_validator(mode="after")
    def validate_report(self) -> Self:
        if self.cash_fen + self.market_value_fen != self.total_equity_fen:
            raise ValueError("Report equity does not reconcile.")
        if self.total_equity_fen - self.initial_cash_fen != self.total_pnl_fen:
            raise ValueError("Report PnL does not reconcile to initial cash.")
        if self.realized_pnl_fen + self.unrealized_pnl_fen != self.total_pnl_fen:
            raise ValueError("Report realized and unrealized PnL do not reconcile.")
        if self.account_mismatches:
            raise ValueError("Published reports cannot contain account mismatches.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )


class DailyPaperRunMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    trading_date: date
    attempt: PositiveInt
    position_rows: NonNegativeInt
    risk_check_rows: PositiveInt
    reconciliation_rows: NonNegativeInt
    account_updated: bool
    input_orders: NonNegativeInt
    filled_orders: NonNegativeInt
    rejected_orders: NonNegativeInt
    skipped_orders: NonNegativeInt
    risk_breaches: NonNegativeInt
    target_deviations: NonNegativeInt
    total_equity_fen: PositiveInt
    overall_status: RunOverallStatus


class DailyPaperRunManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    daily_run_schema_version: str = "1"
    created_at: datetime
    request: DailyPaperRunRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_sample: ArtifactReference
    parent_price_limits: ArtifactReference
    parent_daily_run: ArtifactReference | None = None
    incoming_order_plan: ArtifactReference | None = None
    incoming_pretrade_risk: ArtifactReference | None = None
    broker_simulation: ArtifactReference | None = None
    account_ledger: ArtifactReference | None = None
    account_update_applied: bool
    outgoing_order_plan: ArtifactReference | None = None
    outgoing_pretrade_risk: ArtifactReference | None = None
    valuation_method: str = "SHARED_DAILY_CLOSE_LAST_CLOSE_FOR_SUSPENSION"
    risk_method: str = "POST_TRADE_OBSERVATION_BLOCK_NEXT_SIGNAL_ON_BREACH"
    reconciliation_method: str = "TARGET_EXPECTED_ACTUAL_QUANTITY"
    valuation_positions_file: FileManifest
    risk_checks_file: FileManifest
    reconciliation_file: FileManifest
    daily_report_file: FileManifest
    metrics: DailyPaperRunMetrics

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_utc(self.created_at)
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the request.")
        pairs = (
            (self.request.parent_sample_id, self.parent_sample),
            (self.request.parent_price_limit_id, self.parent_price_limits),
            (self.request.parent_daily_run_id, self.parent_daily_run),
            (self.request.incoming_order_plan_id, self.incoming_order_plan),
            (self.request.incoming_pretrade_risk_id, self.incoming_pretrade_risk),
        )
        for expected, reference in pairs:
            if (expected is None) != (reference is None):
                raise ValueError("Request and parent references are inconsistent.")
            if reference is not None and reference.artifact_id != expected:
                raise ValueError("Parent reference ID does not match the request.")
        if (self.broker_simulation is None) != (self.incoming_order_plan is None):
            raise ValueError("Broker reference must match incoming order presence.")
        if self.incoming_order_plan is not None and self.account_ledger is None:
            raise ValueError("Incoming orders require an active account ledger.")
        if self.account_update_applied != (self.incoming_order_plan is not None):
            raise ValueError("Account update status must match incoming order presence.")
        if self.request.parent_account_ledger_id is not None and self.account_ledger is None:
            raise ValueError("A parent account must remain the active account ledger.")
        if (
            self.incoming_order_plan is None
            and self.request.parent_account_ledger_id is None
            and self.account_ledger is not None
        ):
            raise ValueError("A bootstrap day cannot invent an account ledger.")
        if self.request.pretrade_risk_enabled:
            if (self.outgoing_order_plan is None) != (self.outgoing_pretrade_risk is None):
                raise ValueError("Risk-enabled outgoing orders require a risk artifact.")
        elif self.incoming_pretrade_risk is not None or self.outgoing_pretrade_risk is not None:
            raise ValueError("Legacy daily runs cannot contain pre-trade risk references.")
        return self

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        if not self.request.pretrade_risk_enabled:
            payload["request"].pop("incoming_pretrade_risk_id")
            payload["request"].pop("pretrade_risk_enabled")
            payload["request"].pop("pretrade_risk_policy")
            payload.pop("incoming_pretrade_risk")
            payload.pop("outgoing_pretrade_risk")
        return json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class DailyPaperRunResult:
    manifest: DailyPaperRunManifest
    manifest_path: Path
    valuation_positions_path: Path
    risk_checks_path: Path
    reconciliation_path: Path
    daily_report_path: Path
    state_path: Path
    history_path: Path
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundDailyPaperRun:
    manifest: DailyPaperRunManifest
    manifest_path: Path
    report: DailyPaperReport
    valuation_positions: pd.DataFrame
    risk_checks: pd.DataFrame
    reconciliation: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _ComputedDailyRun:
    valuation: DailyAccountValuation
    valuation_positions: pd.DataFrame
    risk_checks: pd.DataFrame
    reconciliation: pd.DataFrame
    report: DailyPaperReport


PhaseHook = Callable[[DailyRunState], None]


class DailyPaperRunBuilder:
    def __init__(
        self,
        *,
        target_root: Path,
        order_root: Path,
        price_limit_root: Path,
        sample_root: Path,
        universe_data_root: Path,
        market_data_root: Path,
        account_root: Path,
        daily_run_root: Path,
        output_root: Path,
        clock: Callable[[], datetime] | None = None,
        phase_hook: PhaseHook | None = None,
    ) -> None:
        self.target_root = target_root.resolve()
        self.order_root = order_root.resolve()
        self.price_limit_root = price_limit_root.resolve()
        self.sample_root = sample_root.resolve()
        self.universe_data_root = universe_data_root.resolve()
        self.market_data_root = market_data_root.resolve()
        self.account_root = account_root.resolve()
        self.daily_run_root = daily_run_root.resolve()
        self.output_root = output_root.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.phase_hook = phase_hook

    def run(self, request: DailyPaperRunRequest) -> DailyPaperRunResult:
        self.output_root.mkdir(parents=True, exist_ok=True)
        journal_root = self.output_root / "paper_run_journals" / request.daily_run_id
        self._ensure_request_identity(journal_root=journal_root, request=request)
        artifact_dir = self.output_root / "paper_daily_runs" / request.daily_run_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(request=request)
        if artifact_dir.exists():
            raise DailyPaperRunError(
                "PARTIAL_DAILY_RUN_EXISTS",
                f"Daily run directory exists without a manifest: {artifact_dir}",
            )
        previous_state = _read_state(journal_root / "state.json")
        attempt = 1 if previous_state is None else previous_state.attempt + 1
        last_completed = previous_state.last_completed_state if previous_state is not None else None
        self._set_state(
            request=request,
            journal_root=journal_root,
            attempt=attempt,
            state=DailyRunState.STARTED,
            last_completed=last_completed,
        )
        try:
            sample = load_bound_research_sample(
                sample_root=self.sample_root,
                sample_id=request.parent_sample_id,
                universe_data_root=self.universe_data_root,
                market_data_root=self.market_data_root,
            )
            limits = load_bound_price_limits(
                price_limit_root=self.price_limit_root,
                price_limit_id=request.parent_price_limit_id,
            )
            self._validate_base_parents(request=request, sample=sample, limits=limits)
            parent_run = self._load_parent_run(request=request, sample=sample)
            incoming = self._load_incoming_order(request=request, sample=sample, parent=parent_run)
            incoming_risk = self._load_incoming_pretrade_risk(
                request=request,
                incoming=incoming,
            )
            broker = self._process_execution(
                request=request,
                incoming=incoming,
                incoming_risk=incoming_risk,
            )
            last_completed = DailyRunState.EXECUTION_PROCESSED
            self._complete_phase(request, journal_root, attempt, last_completed)
            account = self._process_account(
                request=request,
                incoming=incoming,
                broker=broker,
            )
            active_account = self._active_account(request=request, updated_account=account)
            snapshot = self._account_snapshot(
                request=request,
                account=active_account,
                parent=parent_run,
            )
            last_completed = DailyRunState.ACCOUNT_READY
            self._complete_phase(request, journal_root, attempt, last_completed)
            valuation = _value_close(request=request, sample=sample, snapshot=snapshot)
            positions = _valuation_positions_frame(request.daily_run_id, valuation)
            last_completed = DailyRunState.VALUED
            self._complete_phase(request, journal_root, attempt, last_completed)
            previous_equity, previous_high_water = _previous_equity(
                request=request,
                parent=parent_run,
            )
            risk_checks = _compute_risk_checks(
                daily_run_id=request.daily_run_id,
                valuation=valuation,
                policy=request.risk_policy,
                previous_high_water_fen=previous_high_water,
            )
            last_completed = DailyRunState.RISK_CHECKED
            self._complete_phase(request, journal_root, attempt, last_completed)
            reconciliation = _reconcile_positions(
                daily_run_id=request.daily_run_id,
                trading_date=request.trading_date,
                incoming=incoming,
                broker=broker,
                snapshot=snapshot,
            )
            if (
                not reconciliation.empty
                and (reconciliation["status"] == ReconciliationStatus.ACCOUNT_MISMATCH.value).any()
            ):
                raise DailyPaperRunError(
                    "ACCOUNT_RECONCILIATION_FAILED",
                    "Actual account positions differ from Broker-implied positions.",
                )
            last_completed = DailyRunState.RECONCILED
            self._complete_phase(request, journal_root, attempt, last_completed)
            risk_breaches = int((risk_checks["status"] == RiskStatus.BREACH.value).sum())
            outgoing, outgoing_risk, signal_status = self._process_signal(
                request=request,
                sample=sample,
                snapshot=snapshot,
                risk_breaches=risk_breaches,
            )
            last_completed = DailyRunState.SIGNAL_PROCESSED
            self._complete_phase(request, journal_root, attempt, last_completed)
            report = _daily_report(
                request=request,
                valuation=valuation,
                incoming=incoming,
                incoming_risk=incoming_risk,
                broker=broker,
                outgoing=outgoing,
                outgoing_risk=outgoing_risk,
                risk_checks=risk_checks,
                reconciliation=reconciliation,
                previous_equity_fen=previous_equity,
                previous_high_water_fen=previous_high_water,
                signal_status=signal_status,
            )
            computed = _ComputedDailyRun(
                valuation=valuation,
                valuation_positions=positions,
                risk_checks=risk_checks,
                reconciliation=reconciliation,
                report=report,
            )
            result = self._publish(
                request=request,
                attempt=attempt,
                sample=sample,
                limits=limits,
                parent=parent_run,
                incoming=incoming,
                incoming_risk=incoming_risk,
                broker=broker,
                account=active_account,
                account_updated=account is not None,
                outgoing=outgoing,
                outgoing_risk=outgoing_risk,
                computed=computed,
            )
            self._set_state(
                request=request,
                journal_root=journal_root,
                attempt=attempt,
                state=DailyRunState.PUBLISHED,
                last_completed=DailyRunState.PUBLISHED,
            )
            return result
        except BaseException as exc:
            error_code = exc.code if isinstance(exc, DailyPaperRunError) else type(exc).__name__
            self._set_state(
                request=request,
                journal_root=journal_root,
                attempt=attempt,
                state=DailyRunState.FAILED,
                last_completed=last_completed,
                error_code=str(error_code),
                error_message=str(exc),
            )
            raise

    def _validate_base_parents(
        self,
        *,
        request: DailyPaperRunRequest,
        sample: BoundResearchSample,
        limits: BoundPriceLimits,
    ) -> None:
        if sample.manifest.content_hash() != limits.manifest.parent_sample.manifest_content_hash:
            raise DailyPaperRunError(
                "DAILY_RUN_PARENT_SAMPLE_MISMATCH",
                "Price limits and the daily run must bind the same sample.",
            )
        if not (
            limits.manifest.request.start_date
            <= request.trading_date
            <= limits.manifest.request.end_date
        ):
            raise DailyPaperRunError(
                "DAILY_RUN_LIMIT_RANGE_INCOMPLETE",
                "Price limits do not cover the trading date.",
            )
        sessions = _common_sessions(sample)
        if request.trading_date not in sessions:
            raise DailyPaperRunError(
                "DAILY_RUN_NOT_COMMON_SESSION",
                f"{request.trading_date} is not a common trading session.",
            )

    def _load_parent_run(
        self,
        *,
        request: DailyPaperRunRequest,
        sample: BoundResearchSample,
    ) -> BoundDailyPaperRun | None:
        if request.parent_daily_run_id is None:
            return None
        parent = load_bound_daily_paper_run(
            daily_run_root=self.daily_run_root,
            daily_run_id=request.parent_daily_run_id,
        )
        if parent.manifest.request.account_id != request.account_id:
            raise DailyPaperRunError(
                "PARENT_DAILY_ACCOUNT_MISMATCH", "Parent daily run uses another account."
            )
        if parent.manifest.request.initial_cash_fen != request.initial_cash_fen:
            raise DailyPaperRunError(
                "PARENT_DAILY_CAPITAL_MISMATCH", "Parent daily run uses another initial capital."
            )
        if parent.manifest.request.pretrade_risk_enabled and not request.pretrade_risk_enabled:
            raise DailyPaperRunError(
                "PARENT_DAILY_PRETRADE_RISK_DOWNGRADE",
                "A risk-enabled daily chain cannot bypass the pre-trade gate.",
            )
        sessions = _common_sessions(sample)
        try:
            parent_index = sessions.index(parent.report.trading_date)
        except ValueError as exc:
            raise DailyPaperRunError(
                "PARENT_DAILY_DATE_NOT_SESSION", "Parent daily date is outside the sample calendar."
            ) from exc
        if parent_index + 1 >= len(sessions) or sessions[parent_index + 1] != request.trading_date:
            raise DailyPaperRunError(
                "DAILY_RUN_DATE_GAP", "Daily paper runs must advance exactly one common session."
            )
        expected_account = (
            None
            if parent.manifest.account_ledger is None
            else parent.manifest.account_ledger.artifact_id
        )
        if request.parent_account_ledger_id != expected_account:
            raise DailyPaperRunError(
                "PARENT_DAILY_LEDGER_MISMATCH",
                "Requested parent account does not match the parent daily run.",
            )
        expected_incoming = (
            None
            if parent.manifest.outgoing_order_plan is None
            else parent.manifest.outgoing_order_plan.artifact_id
        )
        if request.incoming_order_plan_id != expected_incoming:
            raise DailyPaperRunError(
                "PARENT_DAILY_ORDER_MISMATCH",
                "Incoming orders must be the parent daily run's outgoing orders.",
            )
        expected_risk = (
            None
            if parent.manifest.outgoing_pretrade_risk is None
            else parent.manifest.outgoing_pretrade_risk.artifact_id
        )
        if request.incoming_pretrade_risk_id != expected_risk:
            raise DailyPaperRunError(
                "PARENT_DAILY_PRETRADE_RISK_MISMATCH",
                "Incoming risk must be the parent daily run's outgoing risk approval.",
            )
        return parent

    def _load_incoming_order(
        self,
        *,
        request: DailyPaperRunRequest,
        sample: BoundResearchSample,
        parent: BoundDailyPaperRun | None,
    ) -> BoundOrderPlan | None:
        if request.incoming_order_plan_id is None:
            return None
        root = _locate_root(
            kind="order_plans",
            artifact_id=request.incoming_order_plan_id,
            candidates=(self.output_root, self.order_root),
        )
        incoming = load_bound_order_plan(
            order_root=root,
            order_plan_id=request.incoming_order_plan_id,
        )
        if incoming.manifest.metrics.execution_date != request.trading_date:
            raise DailyPaperRunError(
                "INCOMING_ORDER_DATE_MISMATCH",
                "Incoming order execution date must equal the daily trading date.",
            )
        if (
            incoming.manifest.parent_market_sample.manifest_content_hash
            != sample.manifest.content_hash()
        ):
            raise DailyPaperRunError(
                "INCOMING_ORDER_SAMPLE_MISMATCH",
                "Incoming orders bind another research sample.",
            )
        if parent is None and incoming.manifest.request.account.account_id != request.account_id:
            raise DailyPaperRunError(
                "INCOMING_ORDER_ACCOUNT_MISMATCH", "Incoming orders use another account."
            )
        return incoming

    def _load_incoming_pretrade_risk(
        self,
        *,
        request: DailyPaperRunRequest,
        incoming: BoundOrderPlan | None,
    ) -> BoundPreTradeRisk | None:
        if request.incoming_pretrade_risk_id is None:
            return None
        if incoming is None:
            raise DailyPaperRunError(
                "INCOMING_PRETRADE_RISK_WITHOUT_ORDER",
                "Incoming pre-trade risk requires an incoming order plan.",
            )
        root = _locate_root(
            kind="pretrade_risk",
            artifact_id=request.incoming_pretrade_risk_id,
            candidates=(self.output_root, self.order_root),
        )
        risk = load_bound_pretrade_risk(
            risk_root=root,
            pretrade_risk_id=request.incoming_pretrade_risk_id,
        )
        if (
            risk.manifest.parent_order_plan.manifest_content_hash
            != incoming.manifest.content_hash()
        ):
            raise DailyPaperRunError(
                "INCOMING_PRETRADE_RISK_ORDER_MISMATCH",
                "Incoming risk approval binds another order plan.",
            )
        if risk.manifest.metrics.execution_date != request.trading_date:
            raise DailyPaperRunError(
                "INCOMING_PRETRADE_RISK_DATE_MISMATCH",
                "Incoming risk approval must target the daily trading date.",
            )
        if risk.manifest.request.policy != request.pretrade_risk_policy:
            raise DailyPaperRunError(
                "INCOMING_PRETRADE_RISK_POLICY_MISMATCH",
                "Daily risk policy differs from the immutable incoming approval.",
            )
        return risk

    def _process_execution(
        self,
        *,
        request: DailyPaperRunRequest,
        incoming: BoundOrderPlan | None,
        incoming_risk: BoundPreTradeRisk | None,
    ) -> BoundBrokerSimulation | None:
        if incoming is None:
            return None
        order_root = incoming.manifest_path.parents[2]
        risk_root = (
            incoming_risk.manifest_path.parents[2]
            if incoming_risk is not None
            else self.output_root
        )
        costs = request.pretrade_risk_policy
        broker_id = f"{request.daily_run_id}-broker"
        BrokerSimulator(
            order_root=order_root,
            price_limit_root=self.price_limit_root,
            sample_root=self.sample_root,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
            output_root=self.output_root,
            risk_root=risk_root,
            clock=self.clock,
        ).simulate(
            BrokerSimulationRequest(
                broker_run_id=broker_id,
                parent_order_plan_id=incoming.manifest.request.order_plan_id,
                parent_pretrade_risk_id=(
                    incoming_risk.manifest.request.pretrade_risk_id
                    if incoming_risk is not None
                    else None
                ),
                parent_price_limit_id=request.parent_price_limit_id,
                slippage_bps=costs.slippage_bps,
                commission_bps=costs.commission_bps,
                minimum_commission_fen=costs.minimum_commission_fen,
                sell_stamp_tax_bps=costs.sell_stamp_tax_bps,
                code_commit=request.code_commit,
            )
        )
        broker = load_bound_broker_simulation(
            broker_root=self.output_root,
            broker_run_id=broker_id,
        )
        return broker

    def _process_account(
        self,
        *,
        request: DailyPaperRunRequest,
        incoming: BoundOrderPlan | None,
        broker: BoundBrokerSimulation | None,
    ) -> BoundAccountLedger | None:
        if incoming is None:
            return None
        if broker is None:
            raise DailyPaperRunError(
                "BROKER_REQUIRED_FOR_ACCOUNT", "Incoming orders require Broker results."
            )
        order_root = incoming.manifest_path.parents[2]
        broker_id = broker.manifest.request.broker_run_id
        account_id = f"{request.daily_run_id}-account"
        account_root = (
            self.account_root
            if request.parent_account_ledger_id is not None
            and (self.account_root / "account_ledgers" / request.parent_account_ledger_id).exists()
            else self.output_root
        )
        AccountLedgerBuilder(
            broker_root=self.output_root,
            order_root=order_root,
            sample_root=self.sample_root,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
            account_root=account_root,
            output_root=self.output_root,
            clock=self.clock,
        ).build(
            AccountLedgerRequest(
                account_ledger_id=account_id,
                parent_broker_run_id=broker_id,
                parent_account_ledger_id=request.parent_account_ledger_id,
                code_commit=request.code_commit,
            )
        )
        account = load_bound_account_ledger(
            account_root=self.output_root,
            account_ledger_id=account_id,
        )
        return account

    def _account_snapshot(
        self,
        *,
        request: DailyPaperRunRequest,
        account: BoundAccountLedger | None,
        parent: BoundDailyPaperRun | None,
    ) -> AccountStateSnapshot:
        if account is not None:
            snapshot = account.snapshot
        elif request.parent_account_ledger_id is not None:
            root = _locate_root(
                kind="account_ledgers",
                artifact_id=request.parent_account_ledger_id,
                candidates=(self.output_root, self.account_root),
            )
            snapshot = load_bound_account_ledger(
                account_root=root,
                account_ledger_id=request.parent_account_ledger_id,
            ).snapshot
        else:
            snapshot = AccountStateSnapshot(
                account_ledger_id=f"bootstrap-{request.account_id}",
                account_id=request.account_id,
                as_of_date=(
                    parent.report.trading_date if parent is not None else request.trading_date
                ),
                cash_fen=request.initial_cash_fen,
            )
        if snapshot.account_id != request.account_id:
            raise DailyPaperRunError(
                "DAILY_ACCOUNT_ID_MISMATCH", "Account snapshot uses another account."
            )
        return snapshot

    def _active_account(
        self,
        *,
        request: DailyPaperRunRequest,
        updated_account: BoundAccountLedger | None,
    ) -> BoundAccountLedger | None:
        if updated_account is not None:
            return updated_account
        if request.parent_account_ledger_id is None:
            return None
        root = _locate_root(
            kind="account_ledgers",
            artifact_id=request.parent_account_ledger_id,
            candidates=(self.output_root, self.account_root),
        )
        return load_bound_account_ledger(
            account_root=root,
            account_ledger_id=request.parent_account_ledger_id,
        )

    def _process_signal(
        self,
        *,
        request: DailyPaperRunRequest,
        sample: BoundResearchSample,
        snapshot: AccountStateSnapshot,
        risk_breaches: int,
    ) -> tuple[BoundOrderPlan | None, BoundPreTradeRisk | None, SignalStatus]:
        if request.signal_target_portfolio_id is None:
            return None, None, SignalStatus.NONE
        if risk_breaches:
            return None, None, SignalStatus.BLOCKED_BY_RISK
        order_id = f"{request.daily_run_id}-orders"
        account = account_snapshot_for_date(snapshot, as_of_date=request.trading_date)
        OrderPlanBuilder(
            target_root=self.target_root,
            sample_root=self.sample_root,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
            output_root=self.output_root,
            clock=self.clock,
        ).build(
            OrderPlanRequest(
                order_plan_id=order_id,
                parent_target_portfolio_id=request.signal_target_portfolio_id,
                rebalance_date=request.trading_date,
                account=account,
                code_commit=request.code_commit,
            )
        )
        outgoing = load_bound_order_plan(order_root=self.output_root, order_plan_id=order_id)
        if (
            outgoing.manifest.parent_market_sample.manifest_content_hash
            != sample.manifest.content_hash()
        ):
            raise DailyPaperRunError(
                "OUTGOING_ORDER_SAMPLE_MISMATCH", "Outgoing orders bind another sample."
            )
        outgoing_risk = None
        if request.pretrade_risk_enabled:
            pretrade_risk_id = f"{request.daily_run_id}-pretrade-risk"
            PreTradeRiskBuilder(
                order_root=self.output_root,
                output_root=self.output_root,
                clock=self.clock,
            ).build(
                PreTradeRiskRequest(
                    pretrade_risk_id=pretrade_risk_id,
                    parent_order_plan_id=order_id,
                    policy=request.pretrade_risk_policy,
                    code_commit=request.code_commit,
                )
            )
            outgoing_risk = load_bound_pretrade_risk(
                risk_root=self.output_root,
                pretrade_risk_id=pretrade_risk_id,
            )
        return outgoing, outgoing_risk, SignalStatus.ORDER_GENERATED

    def _publish(
        self,
        *,
        request: DailyPaperRunRequest,
        attempt: int,
        sample: BoundResearchSample,
        limits: BoundPriceLimits,
        parent: BoundDailyPaperRun | None,
        incoming: BoundOrderPlan | None,
        incoming_risk: BoundPreTradeRisk | None,
        broker: BoundBrokerSimulation | None,
        account: BoundAccountLedger | None,
        account_updated: bool,
        outgoing: BoundOrderPlan | None,
        outgoing_risk: BoundPreTradeRisk | None,
        computed: _ComputedDailyRun,
    ) -> DailyPaperRunResult:
        artifact_dir = self.output_root / "paper_daily_runs" / request.daily_run_id
        created_at = self.clock()
        _require_utc(created_at)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="paper-daily-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.daily_run_id
            staged.mkdir()
            paths = _artifact_paths(staged)
            computed.valuation_positions.to_parquet(
                paths["positions"], engine="pyarrow", index=False
            )
            computed.risk_checks.to_parquet(paths["risk"], engine="pyarrow", index=False)
            computed.reconciliation.to_parquet(
                paths["reconciliation"], engine="pyarrow", index=False
            )
            paths["report"].write_text(
                computed.report.canonical_json() + "\n",
                encoding="utf-8",
                newline="\n",
            )
            _verify_round_trip(paths=paths, computed=computed)
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)
        paths = _artifact_paths(artifact_dir)
        manifest = DailyPaperRunManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            parent_sample=_reference(
                artifact_id=request.parent_sample_id,
                manifest_path=sample.manifest_path,
                content_hash=sample.manifest.content_hash(),
            ),
            parent_price_limits=_reference(
                artifact_id=request.parent_price_limit_id,
                manifest_path=limits.manifest_path,
                content_hash=limits.manifest.content_hash(),
            ),
            parent_daily_run=(
                _reference(
                    artifact_id=parent.manifest.request.daily_run_id,
                    manifest_path=parent.manifest_path,
                    content_hash=parent.manifest.content_hash(),
                )
                if parent is not None
                else None
            ),
            incoming_order_plan=_bound_reference(incoming),
            incoming_pretrade_risk=_bound_reference(incoming_risk),
            broker_simulation=_bound_reference(broker),
            account_ledger=_bound_reference(account),
            account_update_applied=account_updated,
            outgoing_order_plan=_bound_reference(outgoing),
            outgoing_pretrade_risk=_bound_reference(outgoing_risk),
            valuation_positions_file=_file_manifest(
                root=self.output_root,
                path=paths["positions"],
                rows=len(computed.valuation_positions),
                value_date=request.trading_date,
            ),
            risk_checks_file=_file_manifest(
                root=self.output_root,
                path=paths["risk"],
                rows=len(computed.risk_checks),
                value_date=request.trading_date,
            ),
            reconciliation_file=_file_manifest(
                root=self.output_root,
                path=paths["reconciliation"],
                rows=len(computed.reconciliation),
                value_date=request.trading_date,
            ),
            daily_report_file=_file_manifest(
                root=self.output_root,
                path=paths["report"],
                rows=1,
                value_date=request.trading_date,
            ),
            metrics=DailyPaperRunMetrics(
                trading_date=request.trading_date,
                attempt=attempt,
                position_rows=len(computed.valuation_positions),
                risk_check_rows=len(computed.risk_checks),
                reconciliation_rows=len(computed.reconciliation),
                account_updated=account_updated,
                input_orders=computed.report.input_orders,
                filled_orders=computed.report.filled_orders,
                rejected_orders=computed.report.rejected_orders,
                skipped_orders=computed.report.skipped_orders,
                risk_breaches=computed.report.risk_breaches,
                target_deviations=computed.report.target_deviations,
                total_equity_fen=computed.report.total_equity_fen,
                overall_status=computed.report.overall_status,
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
            reused=False,
        )

    def _reuse(self, *, request: DailyPaperRunRequest) -> DailyPaperRunResult:
        bound = load_bound_daily_paper_run(
            daily_run_root=self.output_root,
            daily_run_id=request.daily_run_id,
        )
        if bound.manifest.request != request:
            raise DailyPaperRunError(
                "DAILY_RUN_ID_CONFLICT", "daily_run_id belongs to another request."
            )
        sample = load_bound_research_sample(
            sample_root=self.sample_root,
            sample_id=request.parent_sample_id,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
        )
        limits = load_bound_price_limits(
            price_limit_root=self.price_limit_root,
            price_limit_id=request.parent_price_limit_id,
        )
        self._validate_base_parents(request=request, sample=sample, limits=limits)
        parent = self._load_parent_run(request=request, sample=sample)
        incoming = self._load_incoming_order(request=request, sample=sample, parent=parent)
        incoming_risk = self._load_incoming_pretrade_risk(
            request=request,
            incoming=incoming,
        )
        actual_references = (
            _reference(
                artifact_id=request.parent_sample_id,
                manifest_path=sample.manifest_path,
                content_hash=sample.manifest.content_hash(),
            ),
            _reference(
                artifact_id=request.parent_price_limit_id,
                manifest_path=limits.manifest_path,
                content_hash=limits.manifest.content_hash(),
            ),
            (
                _reference(
                    artifact_id=parent.manifest.request.daily_run_id,
                    manifest_path=parent.manifest_path,
                    content_hash=parent.manifest.content_hash(),
                )
                if parent is not None
                else None
            ),
            _bound_reference(incoming),
            _bound_reference(incoming_risk),
        )
        expected_references = (
            bound.manifest.parent_sample,
            bound.manifest.parent_price_limits,
            bound.manifest.parent_daily_run,
            bound.manifest.incoming_order_plan,
            bound.manifest.incoming_pretrade_risk,
        )
        if actual_references != expected_references:
            raise DailyPaperRunError(
                "DAILY_RUN_PARENT_CHANGED", "A daily run parent changed after publication."
            )
        journal_root = self.output_root / "paper_run_journals" / request.daily_run_id
        state = _read_state(journal_root / "state.json")
        if state is None or state.state is not DailyRunState.PUBLISHED:
            self._set_state(
                request=request,
                journal_root=journal_root,
                attempt=bound.manifest.metrics.attempt,
                state=DailyRunState.PUBLISHED,
                last_completed=DailyRunState.PUBLISHED,
            )
        return _result(
            manifest=bound.manifest,
            manifest_path=bound.manifest_path,
            root=self.output_root,
            reused=True,
        )

    def _ensure_request_identity(
        self, *, journal_root: Path, request: DailyPaperRunRequest
    ) -> None:
        journal_root.mkdir(parents=True, exist_ok=True)
        request_path = journal_root / "request.json"
        payload = request.canonical_json() + "\n"
        if request_path.exists():
            if request_path.read_text(encoding="utf-8") != payload:
                raise DailyPaperRunError(
                    "DAILY_RUN_ID_CONFLICT", "Journal belongs to another request."
                )
            return
        with request_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)

    def _complete_phase(
        self,
        request: DailyPaperRunRequest,
        journal_root: Path,
        attempt: int,
        state: DailyRunState,
    ) -> None:
        self._set_state(
            request=request,
            journal_root=journal_root,
            attempt=attempt,
            state=state,
            last_completed=state,
        )
        if self.phase_hook is not None:
            self.phase_hook(state)

    def _set_state(
        self,
        *,
        request: DailyPaperRunRequest,
        journal_root: Path,
        attempt: int,
        state: DailyRunState,
        last_completed: DailyRunState | None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        snapshot = DailyRunStateSnapshot(
            daily_run_id=request.daily_run_id,
            request_hash=request.content_hash(),
            state=state,
            last_completed_state=last_completed,
            attempt=attempt,
            updated_at=self.clock(),
            error_code=error_code,
            error_message=error_message,
        )
        payload = snapshot.canonical_json() + "\n"
        _write_text_atomic(journal_root / "state.json", payload)
        with (journal_root / "history.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)


def read_daily_paper_run_manifest(source: Path) -> DailyPaperRunManifest:
    return DailyPaperRunManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_daily_paper_run(*, daily_run_root: Path, daily_run_id: str) -> BoundDailyPaperRun:
    root = daily_run_root.resolve()
    manifest_path = root / "paper_daily_runs" / daily_run_id / "manifest.json"
    if not manifest_path.is_file():
        raise DailyPaperRunError(
            "DAILY_RUN_MANIFEST_NOT_FOUND", f"Daily run does not exist: {manifest_path}"
        )
    manifest = read_daily_paper_run_manifest(manifest_path)
    if manifest.request.daily_run_id != daily_run_id:
        raise DailyPaperRunError("DAILY_RUN_ID_MISMATCH", "Manifest contains another daily_run_id.")
    _verify_manifest_files(root, manifest)
    _verify_local_references(root, manifest)
    paths = _manifest_paths(root, manifest)
    bound = BoundDailyPaperRun(
        manifest=manifest,
        manifest_path=manifest_path,
        report=DailyPaperReport.model_validate_json(paths["report"].read_text("utf-8")),
        valuation_positions=pd.read_parquet(paths["positions"], engine="pyarrow"),
        risk_checks=pd.read_parquet(paths["risk"], engine="pyarrow"),
        reconciliation=pd.read_parquet(paths["reconciliation"], engine="pyarrow"),
    )
    _validate_bound(bound)
    return bound


def _value_close(
    *,
    request: DailyPaperRunRequest,
    sample: BoundResearchSample,
    snapshot: AccountStateSnapshot,
) -> DailyAccountValuation:
    bars = sample.market_version.frames["bars_daily"].sort_values(
        ["trading_date", "listing_id"], kind="stable"
    )
    current: dict[str, Decimal] = {}
    fallback: dict[str, Decimal] = {}
    for row in bars.loc[bars["trading_date"] <= request.trading_date].itertuples(index=False):
        price = Decimal(str(row.close))
        fallback[str(row.listing_id)] = price
        if row.trading_date == request.trading_date:
            current[str(row.listing_id)] = price
    return value_account_at_close(
        snapshot=snapshot,
        valuation_date=request.trading_date,
        initial_cash_fen=request.initial_cash_fen,
        current_closes=current,
        fallback_closes=fallback,
    )


def _compute_risk_checks(
    *,
    daily_run_id: str,
    valuation: DailyAccountValuation,
    policy: RiskPolicy,
    previous_high_water_fen: int,
) -> pd.DataFrame:
    maximum_position = max(
        valuation.positions, key=lambda position: position.position_weight, default=None
    )
    max_weight = maximum_position.position_weight if maximum_position is not None else 0.0
    drawdown = (
        valuation.total_equity_fen / max(previous_high_water_fen, valuation.total_equity_fen) - 1.0
    )
    pnl_difference = (
        valuation.total_pnl_fen - valuation.realized_pnl_fen - valuation.unrealized_pnl_fen
    )
    checks = (
        (
            "CASH_NONNEGATIVE",
            "ACCOUNT",
            None,
            float(valuation.cash_fen),
            0.0,
            valuation.cash_fen >= 0,
            "Cash must remain nonnegative.",
        ),
        (
            "MINIMUM_CASH_WEIGHT",
            "ACCOUNT",
            None,
            valuation.cash_weight,
            policy.minimum_cash_weight,
            valuation.cash_weight >= policy.minimum_cash_weight,
            "Cash weight must remain above the configured floor.",
        ),
        (
            "MAXIMUM_SINGLE_POSITION_WEIGHT",
            "POSITION",
            maximum_position.listing_id if maximum_position is not None else None,
            max_weight,
            policy.maximum_single_position_weight,
            max_weight <= policy.maximum_single_position_weight,
            "Largest close-marked position must remain below the configured cap.",
        ),
        (
            "MAXIMUM_POSITION_COUNT",
            "ACCOUNT",
            None,
            float(valuation.position_count),
            float(policy.maximum_position_count),
            valuation.position_count <= policy.maximum_position_count,
            "Position count must remain below the configured cap.",
        ),
        (
            "MAXIMUM_DRAWDOWN",
            "ACCOUNT",
            None,
            abs(drawdown),
            policy.maximum_drawdown,
            abs(drawdown) <= policy.maximum_drawdown,
            "Drawdown must remain below the configured cap.",
        ),
        (
            "PNL_CONSERVATION",
            "ACCOUNT",
            None,
            float(abs(pnl_difference)),
            0.0,
            pnl_difference == 0,
            "Realized and unrealized PnL must reconcile to total PnL.",
        ),
    )
    rows = [
        {
            "daily_run_id": daily_run_id,
            "trading_date": valuation.valuation_date,
            "check_name": name,
            "scope": scope,
            "listing_id": listing_id,
            "observed_value": observed,
            "limit_value": limit,
            "status": RiskStatus.PASS.value if passed else RiskStatus.BREACH.value,
            "message": message,
        }
        for name, scope, listing_id, observed, limit, passed, message in checks
    ]
    return pd.DataFrame(rows, columns=_RISK_COLUMNS)


def _reconcile_positions(
    *,
    daily_run_id: str,
    trading_date: date,
    incoming: BoundOrderPlan | None,
    broker: BoundBrokerSimulation | None,
    snapshot: AccountStateSnapshot,
) -> pd.DataFrame:
    if incoming is None:
        return pd.DataFrame(columns=_RECONCILIATION_COLUMNS)
    if broker is None:
        raise DailyPaperRunError(
            "BROKER_REQUIRED_FOR_RECONCILIATION", "Incoming orders require Broker results."
        )
    opening = {
        position.listing_id: position.quantity
        for position in incoming.manifest.request.account.positions
    }
    orders = incoming.order_intents.set_index("listing_id", drop=False)
    outcomes = broker.execution_outcomes.set_index("listing_id", drop=False)
    actual = {position.listing_id: position.quantity for position in snapshot.positions}
    actual_symbols = {position.listing_id: position.symbol for position in snapshot.positions}
    listing_ids = sorted(set(opening).union(orders.index).union(actual))
    rows = []
    for listing_id in listing_ids:
        current = int(opening.get(listing_id, 0))
        if listing_id in orders.index:
            order = orders.loc[listing_id]
            target = int(order["target_quantity"])
            symbol = str(order["symbol"])
        else:
            target = current
            symbol = actual_symbols[listing_id]
        expected = current
        reason = "MATCHED"
        if listing_id in outcomes.index:
            outcome = outcomes.loc[listing_id]
            if str(outcome["status"]) == "FILLED":
                signed = int(outcome["order_quantity"])
                expected += signed if str(outcome["side"]) == "BUY" else -signed
            else:
                reason = str(outcome["reason"] or outcome["status"])
        observed = int(actual.get(listing_id, 0))
        target_difference = observed - target
        account_difference = observed - expected
        if account_difference != 0:
            status = ReconciliationStatus.ACCOUNT_MISMATCH
            reason = "ACCOUNT_LEDGER_MISMATCH"
        elif target_difference != 0:
            status = ReconciliationStatus.EXECUTION_DEVIATION
            if reason == "MATCHED":
                reason = "TARGET_NOT_REACHED"
        else:
            status = ReconciliationStatus.MATCHED
        rows.append(
            {
                "daily_run_id": daily_run_id,
                "trading_date": trading_date,
                "listing_id": listing_id,
                "symbol": symbol,
                "target_quantity": target,
                "expected_quantity": expected,
                "actual_quantity": observed,
                "target_difference": target_difference,
                "account_difference": account_difference,
                "status": status.value,
                "reason": reason,
            }
        )
    return pd.DataFrame(rows, columns=_RECONCILIATION_COLUMNS)


def _daily_report(
    *,
    request: DailyPaperRunRequest,
    valuation: DailyAccountValuation,
    incoming: BoundOrderPlan | None,
    incoming_risk: BoundPreTradeRisk | None,
    broker: BoundBrokerSimulation | None,
    outgoing: BoundOrderPlan | None,
    outgoing_risk: BoundPreTradeRisk | None,
    risk_checks: pd.DataFrame,
    reconciliation: pd.DataFrame,
    previous_equity_fen: int,
    previous_high_water_fen: int,
    signal_status: SignalStatus,
) -> DailyPaperReport:
    broker_metrics = broker.manifest.metrics if broker is not None else None
    risk_breaches = int((risk_checks["status"] == RiskStatus.BREACH.value).sum())
    target_deviations = (
        0
        if reconciliation.empty
        else int((reconciliation["status"] == ReconciliationStatus.EXECUTION_DEVIATION.value).sum())
    )
    account_mismatches = (
        0
        if reconciliation.empty
        else int((reconciliation["status"] == ReconciliationStatus.ACCOUNT_MISMATCH.value).sum())
    )
    high_water = max(previous_high_water_fen, valuation.total_equity_fen)
    next_execution = outgoing.manifest.metrics.execution_date if outgoing is not None else None
    attention = risk_breaches > 0 or target_deviations > 0
    return DailyPaperReport(
        daily_run_id=request.daily_run_id,
        trading_date=request.trading_date,
        account_id=request.account_id,
        account_ledger_id=valuation.account_ledger_id,
        account_updated=broker is not None,
        incoming_order_plan_id=(
            incoming.manifest.request.order_plan_id if incoming is not None else None
        ),
        incoming_pretrade_risk_id=(
            incoming_risk.manifest.request.pretrade_risk_id if incoming_risk is not None else None
        ),
        broker_run_id=(broker.manifest.request.broker_run_id if broker is not None else None),
        outgoing_order_plan_id=(
            outgoing.manifest.request.order_plan_id if outgoing is not None else None
        ),
        outgoing_pretrade_risk_id=(
            outgoing_risk.manifest.request.pretrade_risk_id if outgoing_risk is not None else None
        ),
        next_execution_date=next_execution,
        signal_status=signal_status,
        overall_status=(RunOverallStatus.ATTENTION if attention else RunOverallStatus.PASS),
        initial_cash_fen=request.initial_cash_fen,
        previous_equity_fen=previous_equity_fen,
        cash_fen=valuation.cash_fen,
        market_value_fen=valuation.market_value_fen,
        total_equity_fen=valuation.total_equity_fen,
        high_water_mark_fen=high_water,
        daily_return=valuation.total_equity_fen / previous_equity_fen - 1.0,
        cumulative_return=valuation.total_equity_fen / request.initial_cash_fen - 1.0,
        drawdown=valuation.total_equity_fen / high_water - 1.0,
        position_count=valuation.position_count,
        total_quantity=valuation.total_quantity,
        sellable_quantity=valuation.sellable_quantity,
        locked_quantity=valuation.locked_quantity,
        cost_basis_fen=valuation.cost_basis_fen,
        realized_pnl_fen=valuation.realized_pnl_fen,
        unrealized_pnl_fen=valuation.unrealized_pnl_fen,
        total_pnl_fen=valuation.total_pnl_fen,
        input_orders=broker_metrics.input_orders if broker_metrics is not None else 0,
        filled_orders=broker_metrics.filled_orders if broker_metrics is not None else 0,
        rejected_orders=broker_metrics.rejected_orders if broker_metrics is not None else 0,
        skipped_orders=broker_metrics.skipped_orders if broker_metrics is not None else 0,
        trading_cost_fen=broker_metrics.total_fees_fen if broker_metrics is not None else 0,
        risk_breaches=risk_breaches,
        target_deviations=target_deviations,
        account_mismatches=account_mismatches,
    )


def _previous_equity(
    *, request: DailyPaperRunRequest, parent: BoundDailyPaperRun | None
) -> tuple[int, int]:
    if parent is None:
        return request.initial_cash_fen, request.initial_cash_fen
    return parent.report.total_equity_fen, parent.report.high_water_mark_fen


def _valuation_positions_frame(daily_run_id: str, valuation: DailyAccountValuation) -> pd.DataFrame:
    rows = [
        {
            "daily_run_id": daily_run_id,
            "trading_date": valuation.valuation_date,
            "account_ledger_id": valuation.account_ledger_id,
            "listing_id": position.listing_id,
            "symbol": position.symbol,
            "quantity": position.quantity,
            "sellable_quantity": position.sellable_quantity,
            "locked_quantity": position.locked_quantity,
            "cost_basis_fen": position.cost_basis_fen,
            "mark_price": float(position.mark_price),
            "mark_price_source": position.mark_price_source.value,
            "market_value_fen": position.market_value_fen,
            "unrealized_pnl_fen": position.unrealized_pnl_fen,
            "position_weight": position.position_weight,
        }
        for position in valuation.positions
    ]
    return pd.DataFrame(rows, columns=_POSITION_COLUMNS)


def _common_sessions(sample: BoundResearchSample) -> tuple[date, ...]:
    exchanges = tuple(sorted(set(sample.selected_instruments["exchange"])))
    calendar = sample.market_version.frames["trading_calendar"]
    pivot = calendar.loc[calendar["exchange"].isin(exchanges)].pivot(
        index="calendar_date", columns="exchange", values="is_open"
    )
    return tuple(
        session
        for session, row in pivot.sort_index().iterrows()
        if row.notna().all() and bool(row.all())
    )


def _reference(*, artifact_id: str, manifest_path: Path, content_hash: str) -> ArtifactReference:
    return ArtifactReference(
        artifact_id=artifact_id,
        manifest_sha256=_sha256_file(manifest_path),
        manifest_content_hash=content_hash,
    )


def _bound_reference(bound: object | None) -> ArtifactReference | None:
    if bound is None:
        return None
    manifest = bound.manifest
    artifact_id = (
        getattr(manifest.request, "order_plan_id", None)
        or getattr(manifest.request, "pretrade_risk_id", None)
        or getattr(manifest.request, "broker_run_id", None)
        or getattr(manifest.request, "account_ledger_id", None)
    )
    return _reference(
        artifact_id=artifact_id,
        manifest_path=bound.manifest_path,
        content_hash=manifest.content_hash(),
    )


def _artifact_paths(root: Path) -> dict[str, Path]:
    return {
        "positions": root / "valuation_positions.parquet",
        "risk": root / "risk_checks.parquet",
        "reconciliation": root / "position_reconciliation.parquet",
        "report": root / "daily_report.json",
    }


def _manifest_paths(root: Path, manifest: DailyPaperRunManifest) -> dict[str, Path]:
    return {
        "positions": root / manifest.valuation_positions_file.relative_path,
        "risk": root / manifest.risk_checks_file.relative_path,
        "reconciliation": root / manifest.reconciliation_file.relative_path,
        "report": root / manifest.daily_report_file.relative_path,
    }


def _manifest_files(manifest: DailyPaperRunManifest) -> tuple[FileManifest, ...]:
    return (
        manifest.valuation_positions_file,
        manifest.risk_checks_file,
        manifest.reconciliation_file,
        manifest.daily_report_file,
    )


def _file_manifest(*, root: Path, path: Path, rows: int, value_date: date) -> FileManifest:
    return build_file_manifest(
        root=root,
        file_path=path,
        row_count=rows,
        schema_version="1",
        min_date=value_date if rows else None,
        max_date=value_date if rows else None,
    )


def _verify_round_trip(*, paths: dict[str, Path], computed: _ComputedDailyRun) -> None:
    pairs = (
        ("positions", computed.valuation_positions),
        ("risk", computed.risk_checks),
        ("reconciliation", computed.reconciliation),
    )
    for name, expected in pairs:
        observed = pd.read_parquet(paths[name], engine="pyarrow")
        try:
            pd.testing.assert_frame_equal(observed, expected, check_dtype=False)
        except AssertionError as exc:
            raise DailyPaperRunError(
                "DAILY_RUN_ROUND_TRIP_FAILED", f"{name} changed during Parquet round trip."
            ) from exc
    report = DailyPaperReport.model_validate_json(paths["report"].read_text("utf-8"))
    if report != computed.report:
        raise DailyPaperRunError("DAILY_REPORT_CHANGED", "Report changed during round trip.")


def _verify_manifest_files(root: Path, manifest: DailyPaperRunManifest) -> None:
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
            raise DailyPaperRunError(
                "DAILY_RUN_FILE_MISSING", f"Cannot verify {entry.relative_path}."
            ) from exc
        if actual != entry:
            raise DailyPaperRunError(
                "DAILY_RUN_FILE_CHANGED", f"Daily run file changed: {entry.relative_path}"
            )


def _verify_local_references(root: Path, manifest: DailyPaperRunManifest) -> None:
    local = (
        ("paper_daily_runs", manifest.parent_daily_run, True),
        ("order_plans", manifest.incoming_order_plan, False),
        ("pretrade_risk", manifest.incoming_pretrade_risk, False),
        ("broker_simulations", manifest.broker_simulation, True),
        ("account_ledgers", manifest.account_ledger, True),
        ("order_plans", manifest.outgoing_order_plan, True),
        ("pretrade_risk", manifest.outgoing_pretrade_risk, True),
    )
    for kind, reference, required in local:
        if reference is None:
            continue
        path = root / kind / reference.artifact_id / "manifest.json"
        if required and not path.is_file():
            raise DailyPaperRunError(
                "DAILY_RUN_CHILD_MISSING", f"Child manifest is missing: {path}"
            )
        if path.exists() and _sha256_file(path) != reference.manifest_sha256:
            raise DailyPaperRunError("DAILY_RUN_CHILD_CHANGED", f"Child manifest changed: {path}")


def _validate_bound(bound: BoundDailyPaperRun) -> None:
    if tuple(bound.valuation_positions.columns) != _POSITION_COLUMNS:
        raise DailyPaperRunError("VALUATION_POSITION_SCHEMA_MISMATCH", "Invalid positions.")
    if tuple(bound.risk_checks.columns) != _RISK_COLUMNS:
        raise DailyPaperRunError("RISK_CHECK_SCHEMA_MISMATCH", "Invalid risk checks.")
    if tuple(bound.reconciliation.columns) != _RECONCILIATION_COLUMNS:
        raise DailyPaperRunError("RECONCILIATION_SCHEMA_MISMATCH", "Invalid reconciliation.")
    if bound.valuation_positions.duplicated("listing_id").any():
        raise DailyPaperRunError("DUPLICATE_VALUATION_POSITION", "Duplicate positions.")
    if bound.risk_checks.empty or bound.risk_checks.duplicated("check_name").any():
        raise DailyPaperRunError("INVALID_RISK_CHECKS", "Risk checks must be unique.")
    if bound.reconciliation.duplicated("listing_id").any():
        raise DailyPaperRunError("DUPLICATE_RECONCILIATION", "Duplicate reconciliation rows.")
    numeric = bound.risk_checks[["observed_value", "limit_value"]].to_numpy()
    if not np.isfinite(numeric).all():
        raise DailyPaperRunError("NON_FINITE_RISK_CHECK", "Risk values must be finite.")
    if bound.report != DailyPaperReport.model_validate(bound.report.model_dump()):
        raise DailyPaperRunError("INVALID_DAILY_REPORT", "Daily report is invalid.")
    metrics = bound.manifest.metrics
    if metrics.total_equity_fen != bound.report.total_equity_fen:
        raise DailyPaperRunError("DAILY_REPORT_METRIC_MISMATCH", "Report and manifest differ.")


def _result(
    *,
    manifest: DailyPaperRunManifest,
    manifest_path: Path,
    root: Path,
    reused: bool,
) -> DailyPaperRunResult:
    paths = _manifest_paths(root, manifest)
    journal = root / "paper_run_journals" / manifest.request.daily_run_id
    return DailyPaperRunResult(
        manifest=manifest,
        manifest_path=manifest_path,
        valuation_positions_path=paths["positions"],
        risk_checks_path=paths["risk"],
        reconciliation_path=paths["reconciliation"],
        daily_report_path=paths["report"],
        state_path=journal / "state.json",
        history_path=journal / "history.jsonl",
        idempotent_reuse=reused,
    )


def _locate_root(*, kind: str, artifact_id: str, candidates: tuple[Path, ...]) -> Path:
    for root in candidates:
        if (root / kind / artifact_id / "manifest.json").is_file():
            return root
    raise DailyPaperRunError("DAILY_RUN_PARENT_NOT_FOUND", f"Cannot locate {kind}/{artifact_id}.")


def _read_state(path: Path) -> DailyRunStateSnapshot | None:
    if not path.exists():
        return None
    return DailyRunStateSnapshot.model_validate_json(path.read_text(encoding="utf-8"))


def _write_text_atomic(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="state-", dir=path.parent) as temporary:
        staged = Path(temporary) / path.name
        staged.write_text(payload, encoding="utf-8", newline="\n")
        staged.replace(path)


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
