"""Run one paper-trading session and publish an operator-facing control bundle."""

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
from ashare_quant.execution.broker import BoundBrokerSimulation, load_bound_broker_simulation
from ashare_quant.execution.pretrade_risk import (
    BoundPreTradeRisk,
    PreTradeRiskPolicy,
    RiskAction,
    load_bound_pretrade_risk,
)
from ashare_quant.paper_trading.daily_run import (
    BoundDailyPaperRun,
    DailyPaperReport,
    DailyPaperRunBuilder,
    DailyPaperRunRequest,
    DailyRunState,
    DailyRunStateSnapshot,
    ReconciliationStatus,
    RiskPolicy,
    RiskStatus,
    SignalStatus,
    load_bound_daily_paper_run,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_ALERT_COLUMNS = (
    "operations_id",
    "trading_date",
    "severity",
    "category",
    "code",
    "listing_id",
    "message",
    "source_artifact_id",
)


class DailyOperationsError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class AlertSeverity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class OperationsStatus(StrEnum):
    CLEAR = "CLEAR"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"


class NextAction(StrEnum):
    ADVANCE_NEXT_SESSION = "ADVANCE_NEXT_SESSION"
    EXECUTE_APPROVED_ORDERS = "EXECUTE_APPROVED_ORDERS"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    REVIEW_RISK_BREACH = "REVIEW_RISK_BREACH"


class OperationsArtifactReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    artifact_id: str = Field(pattern=_SAFE_ID)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class PreTradeOperationsSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    pretrade_risk_id: str = Field(pattern=_SAFE_ID)
    input_orders: PositiveInt
    passed_orders: NonNegativeInt
    scaled_orders: NonNegativeInt
    rejected_orders: NonNegativeInt
    requested_quantity: PositiveInt
    approved_quantity: NonNegativeInt
    projected_cash_fen: NonNegativeInt


class ExecutionOperationsSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    broker_run_id: str = Field(pattern=_SAFE_ID)
    input_orders: PositiveInt
    filled_orders: NonNegativeInt
    rejected_orders: NonNegativeInt
    skipped_orders: NonNegativeInt
    filled_quantity: NonNegativeInt
    gross_buy_notional_fen: NonNegativeInt
    gross_sell_notional_fen: NonNegativeInt
    total_fees_fen: NonNegativeInt


class DailyOperationsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operations_id: str = Field(pattern=_SAFE_ID)
    daily_run_id: str = Field(pattern=_SAFE_ID)
    trading_date: date
    parent_sample_id: str = Field(pattern=_SAFE_ID)
    parent_price_limit_id: str = Field(pattern=_SAFE_ID)
    account_id: str = Field(pattern=_SAFE_ID)
    initial_cash_fen: PositiveInt
    signal_target_portfolio_id: str | None = Field(default=None, pattern=_SAFE_ID)
    parent_daily_run_id: str | None = Field(default=None, pattern=_SAFE_ID)
    override_parent_policies: bool = False
    risk_policy: RiskPolicy = RiskPolicy()
    pretrade_risk_policy: PreTradeRiskPolicy = PreTradeRiskPolicy()
    code_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")

    @model_validator(mode="after")
    def validate_policy_resolution(self) -> Self:
        if self.override_parent_policies and self.parent_daily_run_id is None:
            raise ValueError("Policy override requires a parent daily run.")
        if (
            self.parent_daily_run_id is not None
            and not self.override_parent_policies
            and (
                self.risk_policy != RiskPolicy()
                or self.pretrade_risk_policy != PreTradeRiskPolicy()
            )
        ):
            raise ValueError(
                "Parent policies are inherited unless override_parent_policies is enabled."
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


class DailyOperationsReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operations_report_schema_version: str = "1"
    operations_id: str = Field(pattern=_SAFE_ID)
    daily_run_id: str = Field(pattern=_SAFE_ID)
    trading_date: date
    daily_state: DailyRunState
    daily_attempt: PositiveInt
    daily_report: DailyPaperReport
    incoming_pretrade: PreTradeOperationsSummary | None = None
    outgoing_pretrade: PreTradeOperationsSummary | None = None
    execution: ExecutionOperationsSummary | None = None
    alert_count: NonNegativeInt
    info_alerts: NonNegativeInt
    warning_alerts: NonNegativeInt
    critical_alerts: NonNegativeInt
    action_required: bool
    operations_status: OperationsStatus
    next_action: NextAction

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.daily_report.daily_run_id != self.daily_run_id:
            raise ValueError("Operations report embeds another daily run.")
        if self.daily_report.trading_date != self.trading_date:
            raise ValueError("Operations and daily report dates differ.")
        if self.alert_count != self.info_alerts + self.warning_alerts + self.critical_alerts:
            raise ValueError("Operations alert counts do not balance.")
        if self.action_required != bool(self.warning_alerts or self.critical_alerts):
            raise ValueError("Operations action flag does not match alert severities.")
        expected_status = (
            OperationsStatus.REVIEW_REQUIRED if self.action_required else OperationsStatus.CLEAR
        )
        if self.operations_status is not expected_status:
            raise ValueError("Operations status does not match actionable alerts.")
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )


class DailyOperationsMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    trading_date: date
    alert_rows: NonNegativeInt
    reconciliation_rows: NonNegativeInt
    warning_alerts: NonNegativeInt
    critical_alerts: NonNegativeInt
    action_required: bool
    operations_status: OperationsStatus
    next_action: NextAction


class DailyOperationsManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    daily_operations_schema_version: str = "1"
    created_at: datetime
    request: DailyOperationsRequest
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    resolved_daily_request: DailyPaperRunRequest
    daily_run: OperationsArtifactReference
    operations_report_file: FileManifest
    alerts_file: FileManifest
    reconciliation_csv_file: FileManifest
    metrics: DailyOperationsMetrics

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_utc(self.created_at)
        if self.request_hash != self.request.content_hash():
            raise ValueError("request_hash does not match the operations request.")
        if self.daily_run.artifact_id != self.request.daily_run_id:
            raise ValueError("Daily run reference does not match the operations request.")
        resolved = self.resolved_daily_request
        request = self.request
        fixed_pairs = (
            (resolved.daily_run_id, request.daily_run_id),
            (resolved.trading_date, request.trading_date),
            (resolved.parent_sample_id, request.parent_sample_id),
            (resolved.parent_price_limit_id, request.parent_price_limit_id),
            (resolved.account_id, request.account_id),
            (resolved.initial_cash_fen, request.initial_cash_fen),
            (resolved.signal_target_portfolio_id, request.signal_target_portfolio_id),
            (resolved.parent_daily_run_id, request.parent_daily_run_id),
            (resolved.code_commit, request.code_commit),
        )
        if any(actual != expected for actual, expected in fixed_pairs):
            raise ValueError("Resolved daily request differs from its operations request.")
        if not resolved.pretrade_risk_enabled:
            raise ValueError("Operations runs require the enforced pre-trade risk gate.")
        if (request.parent_daily_run_id is None or request.override_parent_policies) and (
            resolved.risk_policy != request.risk_policy
            or resolved.pretrade_risk_policy != request.pretrade_risk_policy
        ):
            raise ValueError("Resolved daily policies differ from explicit operations policies.")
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
class DailyOperationsResult:
    manifest: DailyOperationsManifest
    manifest_path: Path
    operations_report_path: Path
    alerts_path: Path
    reconciliation_csv_path: Path
    daily_run_reused: bool
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class BoundDailyOperations:
    manifest: DailyOperationsManifest
    manifest_path: Path
    report: DailyOperationsReport
    alerts: pd.DataFrame
    reconciliation: pd.DataFrame


@dataclass(frozen=True, slots=True)
class _ComputedOperations:
    report: DailyOperationsReport
    alerts: pd.DataFrame
    reconciliation: pd.DataFrame


class DailyOperationsBuilder:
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

    def run(self, request: DailyOperationsRequest) -> DailyOperationsResult:
        resolved = self._resolve_daily_request(request)
        daily_result = DailyPaperRunBuilder(
            target_root=self.target_root,
            order_root=self.order_root,
            price_limit_root=self.price_limit_root,
            sample_root=self.sample_root,
            universe_data_root=self.universe_data_root,
            market_data_root=self.market_data_root,
            account_root=self.account_root,
            daily_run_root=self.daily_run_root,
            output_root=self.output_root,
            clock=self.clock,
        ).run(resolved)
        daily = load_bound_daily_paper_run(
            daily_run_root=self.output_root,
            daily_run_id=request.daily_run_id,
        )
        daily_reference = _daily_reference(daily)
        artifact_dir = self.output_root / "paper_operations" / request.operations_id
        manifest_path = artifact_dir / "manifest.json"
        if manifest_path.exists():
            return self._reuse(
                request=request,
                resolved=resolved,
                daily_reference=daily_reference,
                daily_run_reused=daily_result.idempotent_reuse,
            )
        if artifact_dir.exists():
            raise DailyOperationsError(
                "PARTIAL_DAILY_OPERATIONS_EXISTS",
                f"Operations directory exists without a manifest: {artifact_dir}",
            )
        incoming_risk = self._load_risk(resolved.incoming_pretrade_risk_id)
        outgoing_risk = self._load_risk(daily.report.outgoing_pretrade_risk_id)
        broker = (
            load_bound_broker_simulation(
                broker_root=self.output_root,
                broker_run_id=daily.report.broker_run_id,
            )
            if daily.report.broker_run_id is not None
            else None
        )
        state = DailyRunStateSnapshot.model_validate_json(
            daily_result.state_path.read_text(encoding="utf-8")
        )
        computed = _compute_operations(
            request=request,
            daily=daily,
            state=state,
            incoming_risk=incoming_risk,
            outgoing_risk=outgoing_risk,
            broker=broker,
        )
        return self._publish(
            request=request,
            resolved=resolved,
            daily_reference=daily_reference,
            daily_run_reused=daily_result.idempotent_reuse,
            computed=computed,
        )

    def _resolve_daily_request(self, request: DailyOperationsRequest) -> DailyPaperRunRequest:
        incoming_order_id = None
        incoming_risk_id = None
        parent_account_id = None
        risk_policy = request.risk_policy
        pretrade_risk_policy = request.pretrade_risk_policy
        if request.parent_daily_run_id is not None:
            parent = load_bound_daily_paper_run(
                daily_run_root=self.daily_run_root,
                daily_run_id=request.parent_daily_run_id,
            )
            incoming_order_id = _artifact_id(parent.manifest.outgoing_order_plan)
            incoming_risk_id = _artifact_id(parent.manifest.outgoing_pretrade_risk)
            parent_account_id = _artifact_id(parent.manifest.account_ledger)
            if not request.override_parent_policies:
                risk_policy = parent.manifest.request.risk_policy
                pretrade_risk_policy = parent.manifest.request.pretrade_risk_policy
        return DailyPaperRunRequest(
            daily_run_id=request.daily_run_id,
            trading_date=request.trading_date,
            parent_sample_id=request.parent_sample_id,
            parent_price_limit_id=request.parent_price_limit_id,
            account_id=request.account_id,
            initial_cash_fen=request.initial_cash_fen,
            incoming_order_plan_id=incoming_order_id,
            incoming_pretrade_risk_id=incoming_risk_id,
            signal_target_portfolio_id=request.signal_target_portfolio_id,
            parent_account_ledger_id=parent_account_id,
            parent_daily_run_id=request.parent_daily_run_id,
            risk_policy=risk_policy,
            pretrade_risk_enabled=True,
            pretrade_risk_policy=pretrade_risk_policy,
            code_commit=request.code_commit,
        )

    def _load_risk(self, pretrade_risk_id: str | None) -> BoundPreTradeRisk | None:
        if pretrade_risk_id is None:
            return None
        root = _locate_root(
            kind="pretrade_risk",
            artifact_id=pretrade_risk_id,
            candidates=(self.output_root, self.daily_run_root, self.order_root),
        )
        return load_bound_pretrade_risk(
            risk_root=root,
            pretrade_risk_id=pretrade_risk_id,
        )

    def _publish(
        self,
        *,
        request: DailyOperationsRequest,
        resolved: DailyPaperRunRequest,
        daily_reference: OperationsArtifactReference,
        daily_run_reused: bool,
        computed: _ComputedOperations,
    ) -> DailyOperationsResult:
        artifact_dir = self.output_root / "paper_operations" / request.operations_id
        created_at = self.clock()
        _require_utc(created_at)
        self.output_root.mkdir(parents=True, exist_ok=True)
        staging_root = self.output_root / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="paper-operations-", dir=staging_root) as temporary:
            staged = Path(temporary) / request.operations_id
            staged.mkdir()
            paths = _artifact_paths(staged)
            paths["report"].write_text(
                computed.report.canonical_json() + "\n",
                encoding="utf-8",
                newline="\n",
            )
            computed.alerts.to_parquet(paths["alerts"], engine="pyarrow", index=False)
            computed.reconciliation.to_csv(
                paths["reconciliation"],
                index=False,
                encoding="utf-8",
                lineterminator="\n",
            )
            _verify_round_trip(paths=paths, computed=computed)
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(artifact_dir)
        paths = _artifact_paths(artifact_dir)
        report = computed.report
        manifest = DailyOperationsManifest(
            created_at=created_at,
            request=request,
            request_hash=request.content_hash(),
            resolved_daily_request=resolved,
            daily_run=daily_reference,
            operations_report_file=_file_manifest(
                root=self.output_root,
                path=paths["report"],
                rows=1,
                trading_date=request.trading_date,
            ),
            alerts_file=_file_manifest(
                root=self.output_root,
                path=paths["alerts"],
                rows=len(computed.alerts),
                trading_date=request.trading_date,
            ),
            reconciliation_csv_file=_file_manifest(
                root=self.output_root,
                path=paths["reconciliation"],
                rows=len(computed.reconciliation),
                trading_date=request.trading_date,
            ),
            metrics=DailyOperationsMetrics(
                trading_date=request.trading_date,
                alert_rows=len(computed.alerts),
                reconciliation_rows=len(computed.reconciliation),
                warning_alerts=report.warning_alerts,
                critical_alerts=report.critical_alerts,
                action_required=report.action_required,
                operations_status=report.operations_status,
                next_action=report.next_action,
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
            daily_run_reused=daily_run_reused,
            reused=False,
        )

    def _reuse(
        self,
        *,
        request: DailyOperationsRequest,
        resolved: DailyPaperRunRequest,
        daily_reference: OperationsArtifactReference,
        daily_run_reused: bool,
    ) -> DailyOperationsResult:
        bound = load_bound_daily_operations(
            operations_root=self.output_root,
            operations_id=request.operations_id,
        )
        if (
            bound.manifest.request != request
            or bound.manifest.resolved_daily_request != resolved
            or bound.manifest.daily_run != daily_reference
        ):
            raise DailyOperationsError(
                "DAILY_OPERATIONS_ID_CONFLICT",
                "operations_id already belongs to different inputs.",
            )
        return _result(
            manifest=bound.manifest,
            manifest_path=bound.manifest_path,
            root=self.output_root,
            daily_run_reused=daily_run_reused,
            reused=True,
        )


def read_daily_operations_manifest(source: Path) -> DailyOperationsManifest:
    return DailyOperationsManifest.model_validate_json(source.read_text(encoding="utf-8"))


def load_bound_daily_operations(
    *, operations_root: Path, operations_id: str
) -> BoundDailyOperations:
    root = operations_root.resolve()
    manifest_path = root / "paper_operations" / operations_id / "manifest.json"
    if not manifest_path.is_file():
        raise DailyOperationsError(
            "DAILY_OPERATIONS_MANIFEST_NOT_FOUND",
            f"Operations manifest does not exist: {manifest_path}",
        )
    manifest = read_daily_operations_manifest(manifest_path)
    if manifest.request.operations_id != operations_id:
        raise DailyOperationsError(
            "DAILY_OPERATIONS_ID_MISMATCH",
            "Operations manifest contains another ID.",
        )
    _verify_manifest_files(root, manifest)
    paths = _manifest_paths(root, manifest)
    bound = BoundDailyOperations(
        manifest=manifest,
        manifest_path=manifest_path,
        report=DailyOperationsReport.model_validate_json(paths["report"].read_text("utf-8")),
        alerts=pd.read_parquet(paths["alerts"], engine="pyarrow"),
        reconciliation=pd.read_csv(paths["reconciliation"], encoding="utf-8"),
    )
    _validate_bound(bound)
    return bound


def _compute_operations(
    *,
    request: DailyOperationsRequest,
    daily: BoundDailyPaperRun,
    state: DailyRunStateSnapshot,
    incoming_risk: BoundPreTradeRisk | None,
    outgoing_risk: BoundPreTradeRisk | None,
    broker: BoundBrokerSimulation | None,
) -> _ComputedOperations:
    alerts = _build_alerts(
        request=request,
        daily=daily,
        state=state,
        outgoing_risk=outgoing_risk,
    )
    counts = alerts["severity"].value_counts() if not alerts.empty else pd.Series(dtype="int64")
    info = int(counts.get(AlertSeverity.INFO.value, 0))
    warning = int(counts.get(AlertSeverity.WARNING.value, 0))
    critical = int(counts.get(AlertSeverity.CRITICAL.value, 0))
    action_required = bool(warning or critical)
    next_action = _next_action(
        daily=daily,
        outgoing_risk=outgoing_risk,
        action_required=action_required,
    )
    report = DailyOperationsReport(
        operations_id=request.operations_id,
        daily_run_id=request.daily_run_id,
        trading_date=request.trading_date,
        daily_state=state.state,
        daily_attempt=state.attempt,
        daily_report=daily.report,
        incoming_pretrade=_risk_summary(incoming_risk),
        outgoing_pretrade=_risk_summary(outgoing_risk),
        execution=_execution_summary(broker),
        alert_count=len(alerts),
        info_alerts=info,
        warning_alerts=warning,
        critical_alerts=critical,
        action_required=action_required,
        operations_status=(
            OperationsStatus.REVIEW_REQUIRED if action_required else OperationsStatus.CLEAR
        ),
        next_action=next_action,
    )
    return _ComputedOperations(
        report=report,
        alerts=alerts,
        reconciliation=daily.reconciliation.copy(),
    )


def _build_alerts(
    *,
    request: DailyOperationsRequest,
    daily: BoundDailyPaperRun,
    state: DailyRunStateSnapshot,
    outgoing_risk: BoundPreTradeRisk | None,
) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    if state.attempt > 1:
        rows.append(
            _alert(
                request=request,
                severity=AlertSeverity.INFO,
                category="RECOVERY",
                code="DAILY_RUN_RECOVERED",
                listing_id=None,
                message=f"Daily run published on attempt {state.attempt}.",
                source_artifact_id=request.daily_run_id,
            )
        )
    if outgoing_risk is not None:
        risk_id = outgoing_risk.manifest.request.pretrade_risk_id
        decisions = outgoing_risk.risk_decisions.loc[
            outgoing_risk.risk_decisions["action"] != RiskAction.PASS.value
        ]
        for decision in decisions.itertuples(index=False):
            rows.append(
                _alert(
                    request=request,
                    severity=AlertSeverity.WARNING,
                    category="PRETRADE_RISK",
                    code=f"PRETRADE_{decision.action}",
                    listing_id=decision.listing_id,
                    message=(
                        f"{decision.symbol} {decision.action}: requested "
                        f"{decision.requested_quantity}, approved {decision.approved_quantity}; "
                        f"{decision.reason}."
                    ),
                    source_artifact_id=risk_id,
                )
            )
    breaches = daily.risk_checks.loc[daily.risk_checks["status"] == RiskStatus.BREACH.value]
    for breach in breaches.itertuples(index=False):
        rows.append(
            _alert(
                request=request,
                severity=AlertSeverity.CRITICAL,
                category="POST_TRADE_RISK",
                code=breach.check_name,
                listing_id=breach.listing_id,
                message=breach.message,
                source_artifact_id=request.daily_run_id,
            )
        )
    deviations = daily.reconciliation.loc[
        daily.reconciliation["status"] != ReconciliationStatus.MATCHED.value
    ]
    for deviation in deviations.itertuples(index=False):
        status = ReconciliationStatus(deviation.status)
        rows.append(
            _alert(
                request=request,
                severity=(
                    AlertSeverity.CRITICAL
                    if status is ReconciliationStatus.ACCOUNT_MISMATCH
                    else AlertSeverity.WARNING
                ),
                category="RECONCILIATION",
                code=status.value,
                listing_id=deviation.listing_id,
                message=(
                    f"{deviation.symbol}: target {deviation.target_quantity}, expected "
                    f"{deviation.expected_quantity}, actual {deviation.actual_quantity}; "
                    f"{deviation.reason}."
                ),
                source_artifact_id=request.daily_run_id,
            )
        )
    return pd.DataFrame(rows, columns=_ALERT_COLUMNS)


def _alert(
    *,
    request: DailyOperationsRequest,
    severity: AlertSeverity,
    category: str,
    code: str,
    listing_id: str | None,
    message: str,
    source_artifact_id: str,
) -> dict[str, object]:
    return {
        "operations_id": request.operations_id,
        "trading_date": request.trading_date,
        "severity": severity.value,
        "category": category,
        "code": code,
        "listing_id": listing_id,
        "message": message,
        "source_artifact_id": source_artifact_id,
    }


def _next_action(
    *,
    daily: BoundDailyPaperRun,
    outgoing_risk: BoundPreTradeRisk | None,
    action_required: bool,
) -> NextAction:
    if daily.report.signal_status is SignalStatus.BLOCKED_BY_RISK:
        return NextAction.REVIEW_RISK_BREACH
    if action_required:
        return NextAction.REVIEW_REQUIRED
    if outgoing_risk is not None:
        return NextAction.EXECUTE_APPROVED_ORDERS
    return NextAction.ADVANCE_NEXT_SESSION


def _risk_summary(risk: BoundPreTradeRisk | None) -> PreTradeOperationsSummary | None:
    if risk is None:
        return None
    metrics = risk.manifest.metrics
    return PreTradeOperationsSummary(
        pretrade_risk_id=risk.manifest.request.pretrade_risk_id,
        input_orders=metrics.input_orders,
        passed_orders=metrics.passed_orders,
        scaled_orders=metrics.scaled_orders,
        rejected_orders=metrics.rejected_orders,
        requested_quantity=metrics.requested_quantity,
        approved_quantity=metrics.approved_quantity,
        projected_cash_fen=metrics.projected_cash_fen,
    )


def _execution_summary(
    broker: BoundBrokerSimulation | None,
) -> ExecutionOperationsSummary | None:
    if broker is None:
        return None
    metrics = broker.manifest.metrics
    return ExecutionOperationsSummary(
        broker_run_id=broker.manifest.request.broker_run_id,
        input_orders=metrics.input_orders,
        filled_orders=metrics.filled_orders,
        rejected_orders=metrics.rejected_orders,
        skipped_orders=metrics.skipped_orders,
        filled_quantity=metrics.filled_quantity,
        gross_buy_notional_fen=metrics.gross_buy_notional_fen,
        gross_sell_notional_fen=metrics.gross_sell_notional_fen,
        total_fees_fen=metrics.total_fees_fen,
    )


def _artifact_id(reference: object | None) -> str | None:
    return None if reference is None else reference.artifact_id


def _daily_reference(daily: BoundDailyPaperRun) -> OperationsArtifactReference:
    return OperationsArtifactReference(
        artifact_id=daily.manifest.request.daily_run_id,
        manifest_sha256=_sha256_file(daily.manifest_path),
        manifest_content_hash=daily.manifest.content_hash(),
    )


def _artifact_paths(root: Path) -> dict[str, Path]:
    return {
        "report": root / "operations_report.json",
        "alerts": root / "alerts.parquet",
        "reconciliation": root / "position_reconciliation.csv",
    }


def _manifest_paths(root: Path, manifest: DailyOperationsManifest) -> dict[str, Path]:
    return {
        "report": root / manifest.operations_report_file.relative_path,
        "alerts": root / manifest.alerts_file.relative_path,
        "reconciliation": root / manifest.reconciliation_csv_file.relative_path,
    }


def _manifest_files(manifest: DailyOperationsManifest) -> tuple[FileManifest, ...]:
    return (
        manifest.operations_report_file,
        manifest.alerts_file,
        manifest.reconciliation_csv_file,
    )


def _file_manifest(*, root: Path, path: Path, rows: int, trading_date: date) -> FileManifest:
    return build_file_manifest(
        root=root,
        file_path=path,
        row_count=rows,
        schema_version="1",
        min_date=trading_date if rows else None,
        max_date=trading_date if rows else None,
    )


def _verify_round_trip(*, paths: dict[str, Path], computed: _ComputedOperations) -> None:
    report = DailyOperationsReport.model_validate_json(paths["report"].read_text("utf-8"))
    if report != computed.report:
        raise DailyOperationsError(
            "DAILY_OPERATIONS_REPORT_CHANGED",
            "Operations report changed during JSON round trip.",
        )
    observed_alerts = pd.read_parquet(paths["alerts"], engine="pyarrow")
    try:
        pd.testing.assert_frame_equal(observed_alerts, computed.alerts, check_dtype=False)
    except AssertionError as exc:
        raise DailyOperationsError(
            "DAILY_OPERATIONS_ALERTS_CHANGED",
            "Operations alerts changed during Parquet round trip.",
        ) from exc
    observed_reconciliation = pd.read_csv(paths["reconciliation"], encoding="utf-8")
    if len(observed_reconciliation) != len(computed.reconciliation):
        raise DailyOperationsError(
            "DAILY_OPERATIONS_RECONCILIATION_CHANGED",
            "Reconciliation row count changed during CSV round trip.",
        )


def _verify_manifest_files(root: Path, manifest: DailyOperationsManifest) -> None:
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
            raise DailyOperationsError(
                "DAILY_OPERATIONS_FILE_MISSING",
                f"Cannot verify {entry.relative_path}.",
            ) from exc
        if actual != entry:
            raise DailyOperationsError(
                "DAILY_OPERATIONS_FILE_CHANGED",
                f"Operations file changed: {entry.relative_path}",
            )
    daily_path = root / "paper_daily_runs" / manifest.daily_run.artifact_id / "manifest.json"
    if not daily_path.is_file():
        raise DailyOperationsError(
            "DAILY_OPERATIONS_DAILY_RUN_MISSING",
            f"Daily run manifest is missing: {daily_path}",
        )
    if _sha256_file(daily_path) != manifest.daily_run.manifest_sha256:
        raise DailyOperationsError(
            "DAILY_OPERATIONS_DAILY_RUN_CHANGED",
            "Daily run manifest changed after operations publication.",
        )


def _validate_bound(bound: BoundDailyOperations) -> None:
    if tuple(bound.alerts.columns) != _ALERT_COLUMNS:
        raise DailyOperationsError("DAILY_OPERATIONS_ALERT_SCHEMA_MISMATCH", "Invalid alerts.")
    if bound.alerts.duplicated(
        ["operations_id", "category", "code", "listing_id"], keep=False
    ).any():
        duplicates = bound.alerts.loc[
            bound.alerts.duplicated(["operations_id", "category", "code", "listing_id"], keep=False)
        ]
        if not duplicates.empty:
            raise DailyOperationsError(
                "DUPLICATE_DAILY_OPERATIONS_ALERT",
                "Operations alerts must be unique by category, code and listing.",
            )
    metrics = bound.manifest.metrics
    if len(bound.alerts) != metrics.alert_rows:
        raise DailyOperationsError(
            "DAILY_OPERATIONS_ALERT_METRIC_MISMATCH",
            "Alert rows do not match the manifest metric.",
        )
    if len(bound.reconciliation) != metrics.reconciliation_rows:
        raise DailyOperationsError(
            "DAILY_OPERATIONS_RECONCILIATION_METRIC_MISMATCH",
            "Reconciliation rows do not match the manifest metric.",
        )
    if bound.report.operations_status is not metrics.operations_status:
        raise DailyOperationsError(
            "DAILY_OPERATIONS_STATUS_MISMATCH",
            "Operations report and manifest statuses differ.",
        )


def _result(
    *,
    manifest: DailyOperationsManifest,
    manifest_path: Path,
    root: Path,
    daily_run_reused: bool,
    reused: bool,
) -> DailyOperationsResult:
    paths = _manifest_paths(root, manifest)
    return DailyOperationsResult(
        manifest=manifest,
        manifest_path=manifest_path,
        operations_report_path=paths["report"],
        alerts_path=paths["alerts"],
        reconciliation_csv_path=paths["reconciliation"],
        daily_run_reused=daily_run_reused,
        idempotent_reuse=reused,
    )


def _locate_root(*, kind: str, artifact_id: str, candidates: tuple[Path, ...]) -> Path:
    for root in candidates:
        if (root / kind / artifact_id / "manifest.json").is_file():
            return root
    raise DailyOperationsError(
        "DAILY_OPERATIONS_PARENT_NOT_FOUND",
        f"Cannot locate {kind}/{artifact_id}.",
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
