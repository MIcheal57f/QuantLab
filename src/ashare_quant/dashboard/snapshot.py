"""Build a browser-ready, read-only snapshot from verified artifacts."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from ashare_quant.acceptance import load_bound_end_to_end_demo
from ashare_quant.backtest.daily_replay import load_bound_backtest
from ashare_quant.execution.account_ledger import load_bound_account_ledger
from ashare_quant.execution.broker import load_bound_broker_simulation
from ashare_quant.execution.pretrade_risk import load_bound_pretrade_risk
from ashare_quant.paper_trading.operations import load_bound_daily_operations
from ashare_quant.portfolio.target_portfolio import load_bound_target_portfolio

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"


class DashboardError(RuntimeError):
    """Stable error raised when dashboard evidence cannot be assembled."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class DashboardConfig(BaseModel):
    """Artifact roots and identities exposed by one dashboard instance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1, max_length=80)
    demo_root: Path
    demo_id: str = Field(pattern=_SAFE_ID)
    backtest_root: Path
    backtest_id: str = Field(pattern=_SAFE_ID)


class DashboardSnapshot(BaseModel):
    """Versioned JSON response consumed by the browser application."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_schema_version: str = "1"
    meta: dict[str, JsonValue]
    acceptance: dict[str, JsonValue]
    backtest: dict[str, JsonValue]
    portfolio: dict[str, JsonValue]
    tracks: dict[str, JsonValue]
    lineage: dict[str, JsonValue]

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        payload["meta"].pop("snapshotHash", None)
        return json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


class DashboardSnapshotBuilder:
    """Load verified M5C and M3E artifacts into one immutable view model."""

    def __init__(self, config: DashboardConfig) -> None:
        self.config = config

    def build(self) -> DashboardSnapshot:
        demo_root = self.config.demo_root.resolve()
        backtest_root = self.config.backtest_root.resolve()
        demo = load_bound_end_to_end_demo(
            demo_root=demo_root,
            demo_id=self.config.demo_id,
        )
        backtest = load_bound_backtest(
            backtest_root=backtest_root,
            backtest_id=self.config.backtest_id,
        )
        target = load_bound_target_portfolio(
            target_root=demo_root,
            target_portfolio_id=demo.summary.target_portfolio_id,
        )
        components = _verified_frame(
            demo_root,
            target.manifest.factor_score_components_file.relative_path,
        )
        rebalance_summary = _verified_frame(
            demo_root,
            target.manifest.rebalance_summary_file.relative_path,
        )

        normal = self._track(
            demo_root=demo_root,
            name="normal",
            operation_ids=demo.summary.normal_operations_ids,
        )
        strict = self._track(
            demo_root=demo_root,
            name="strict",
            operation_ids=demo.summary.strict_operations_ids,
        )
        lineage = _lineage(demo=demo, normal=normal, strict=strict)
        snapshot = DashboardSnapshot(
            meta={
                "title": self.config.title,
                "asOf": demo.manifest.created_at.isoformat(),
                "demoId": demo.summary.demo_id,
                "backtestId": self.config.backtest_id,
                "codeCommit": demo.summary.code_commit,
                "sampleId": demo.summary.sample_id,
                "source": demo.summary.market_source,
                "demoManifestHash": demo.manifest.content_hash(),
                "backtestManifestHash": backtest.manifest.content_hash(),
            },
            acceptance={
                "summary": _json_value(demo.summary.model_dump(mode="json")),
                "checks": _records(demo.acceptance_checks),
                "categories": _acceptance_categories(demo.acceptance_checks),
            },
            backtest={
                "metrics": _json_value(backtest.manifest.metrics.model_dump(mode="json")),
                "dailyValues": _records(backtest.daily_values),
                "dailyPositions": _records(backtest.daily_positions),
                "rebalanceEvents": _records(backtest.rebalance_events),
            },
            portfolio={
                "manifest": {
                    "targetPortfolioId": target.manifest.request.target_portfolio_id,
                    "topN": target.manifest.request.top_n,
                    "cashReserveWeight": target.manifest.request.cash_reserve_weight,
                    "rebalanceIntervalSessions": (
                        target.manifest.request.rebalance_interval_sessions
                    ),
                    "preprocessingMethod": target.manifest.preprocessing_method,
                    "scoreMethod": target.manifest.score_method,
                },
                "targetPositions": _records(target.target_positions),
                "compositeScores": _records(target.composite_scores),
                "factorComponents": _records(components),
                "rebalanceSummary": _records(rebalance_summary),
            },
            tracks={"normal": normal, "strict": strict},
            lineage=lineage,
        )
        return snapshot.model_copy(
            update={
                "meta": {
                    **snapshot.meta,
                    "snapshotHash": snapshot.content_hash(),
                }
            }
        )

    def _track(
        self,
        *,
        demo_root: Path,
        name: str,
        operation_ids: tuple[str, ...],
    ) -> dict[str, JsonValue]:
        operations = [
            load_bound_daily_operations(
                operations_root=demo_root,
                operations_id=operations_id,
            )
            for operations_id in operation_ids
        ]
        risk_ids = _unique(
            item
            for operation in operations
            for item in (
                _artifact_id(operation.report.outgoing_pretrade),
                _artifact_id(operation.report.incoming_pretrade),
            )
            if item is not None
        )
        broker_ids = _unique(
            item
            for operation in operations
            if (item := _broker_id(operation.report.execution)) is not None
        )
        referenced_account_ids = _unique(
            operation.report.daily_report.account_ledger_id
            for operation in operations
            if operation.report.daily_report.account_ledger_id is not None
        )
        account_ids = tuple(
            account_id
            for account_id in referenced_account_ids
            if (demo_root / "account_ledgers" / account_id / "manifest.json").is_file()
        )
        risks = [
            load_bound_pretrade_risk(risk_root=demo_root, pretrade_risk_id=risk_id)
            for risk_id in risk_ids
        ]
        brokers = [
            load_bound_broker_simulation(broker_root=demo_root, broker_run_id=broker_id)
            for broker_id in broker_ids
        ]
        accounts = [
            load_bound_account_ledger(account_root=demo_root, account_ledger_id=account_id)
            for account_id in account_ids
        ]
        risk_decisions = _concat_records(item.risk_decisions for item in risks)
        broker_orders = _concat_records(item.broker_orders for item in risks)
        executions = _concat_records(item.execution_outcomes for item in brokers)
        alerts = _concat_records(item.alerts for item in operations)
        reconciliations = _concat_records(item.reconciliation for item in operations)
        latest_account = accounts[-1] if accounts else None
        requested = sum(int(item.manifest.metrics.requested_quantity) for item in risks)
        approved = sum(int(item.manifest.metrics.approved_quantity) for item in risks)
        filled = sum(int(item.manifest.metrics.filled_quantity) for item in brokers)
        return {
            "name": name,
            "summary": {
                "sessions": len(operations),
                "requestedQuantity": requested,
                "approvedQuantity": approved,
                "filledQuantity": filled,
                "scaledOrders": sum(int(item.manifest.metrics.scaled_orders) for item in risks),
                "rejectedOrders": sum(int(item.manifest.metrics.rejected_orders) for item in risks),
                "totalFeesFen": sum(int(item.manifest.metrics.total_fees_fen) for item in brokers),
                "warningAlerts": sum(
                    int(item.manifest.metrics.warning_alerts) for item in operations
                ),
                "criticalAlerts": sum(
                    int(item.manifest.metrics.critical_alerts) for item in operations
                ),
                "targetDeviations": sum(
                    int(
                        operation.report.daily_report.target_deviations
                        if operation.report.daily_report is not None
                        else 0
                    )
                    for operation in operations
                ),
            },
            "operations": [
                _json_value(operation.report.model_dump(mode="json")) for operation in operations
            ],
            "riskDecisions": risk_decisions,
            "brokerOrders": broker_orders,
            "executions": executions,
            "alerts": alerts,
            "reconciliations": reconciliations,
            "account": (
                {
                    "snapshot": _json_value(latest_account.snapshot.model_dump(mode="json")),
                    "positions": _records(latest_account.positions),
                    "cashLedger": _records(latest_account.cash_ledger),
                    "positionLedger": _records(latest_account.position_ledger),
                    "pendingSettlements": _records(latest_account.pending_settlements),
                }
                if latest_account is not None
                else None
            ),
        }


def load_dashboard_config(source: Path) -> DashboardConfig:
    """Load strict JSON and resolve roots relative to the config file."""

    config_path = source.resolve(strict=True)
    payload = json.loads(config_path.read_text(encoding="utf-8"))
    for field in ("demo_root", "backtest_root"):
        path = Path(payload[field])
        payload[field] = (
            path.resolve() if path.is_absolute() else (config_path.parent / path).resolve()
        )
    return DashboardConfig.model_validate(payload)


def _lineage(
    *,
    demo: Any,
    normal: dict[str, JsonValue],
    strict: dict[str, JsonValue],
) -> dict[str, JsonValue]:
    factor_ids = list(demo.summary.factor_dataset_ids)
    nodes: list[dict[str, JsonValue]] = [
        {
            "id": demo.summary.sample_id,
            "label": "PIT研究样本",
            "detail": demo.summary.sample_id,
            "kind": "data",
        },
        *[
            {
                "id": dataset_id,
                "label": factor_name,
                "detail": f"{rows} rows",
                "kind": "research",
            }
            for dataset_id, factor_name, rows in zip(
                factor_ids,
                demo.summary.factor_names,
                demo.summary.factor_rows,
                strict=True,
            )
        ],
        {
            "id": demo.summary.target_portfolio_id,
            "label": "Top 5目标组合",
            "detail": f"{demo.summary.target_position_rows} positions",
            "kind": "portfolio",
        },
        {
            "id": demo.summary.price_limit_id,
            "label": "执行限价",
            "detail": f"{demo.summary.price_limit_rows} rows",
            "kind": "rules",
        },
        {
            "id": "normal-track",
            "label": "正常执行链",
            "detail": f"{normal['summary']['filledQuantity']} shares",
            "kind": "execution",
        },
        {
            "id": "strict-track",
            "label": "严格风控链",
            "detail": f"{strict['summary']['filledQuantity']} shares",
            "kind": "risk",
        },
        {
            "id": demo.summary.demo_id,
            "label": "端到端验收",
            "detail": f"{demo.summary.passed_checks}/16 PASS",
            "kind": "acceptance",
        },
    ]
    edges: list[dict[str, JsonValue]] = []
    for dataset_id in factor_ids:
        edges.append({"source": demo.summary.sample_id, "target": dataset_id, "label": "计算"})
        edges.append(
            {"source": dataset_id, "target": demo.summary.target_portfolio_id, "label": "评分"}
        )
    edges.extend(
        [
            {
                "source": demo.summary.target_portfolio_id,
                "target": "normal-track",
                "label": "目标",
            },
            {
                "source": demo.summary.target_portfolio_id,
                "target": "strict-track",
                "label": "目标",
            },
            {"source": demo.summary.price_limit_id, "target": "normal-track", "label": "约束"},
            {"source": demo.summary.price_limit_id, "target": "strict-track", "label": "约束"},
            {"source": "normal-track", "target": demo.summary.demo_id, "label": "证明"},
            {"source": "strict-track", "target": demo.summary.demo_id, "label": "证明"},
        ]
    )
    return {"nodes": nodes, "edges": edges}


def _acceptance_categories(frame: pd.DataFrame) -> list[dict[str, JsonValue]]:
    grouped = frame.groupby("category", sort=False)["status"]
    return [
        {
            "category": str(category),
            "passed": int((statuses == "PASS").sum()),
            "failed": int((statuses == "FAIL").sum()),
        }
        for category, statuses in grouped
    ]


def _verified_frame(root: Path, relative_path: str) -> pd.DataFrame:
    path = root / relative_path
    if not path.is_file():
        raise DashboardError("DASHBOARD_FILE_NOT_FOUND", f"Artifact file is missing: {path}")
    return pd.read_parquet(path, engine="pyarrow")


def _artifact_id(value: Any) -> str | None:
    return None if value is None else str(value.pretrade_risk_id)


def _broker_id(value: Any) -> str | None:
    return None if value is None else str(value.broker_run_id)


def _unique(values: Any) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(value) for value in values))


def _concat_records(frames: Any) -> list[dict[str, JsonValue]]:
    materialized = list(frames)
    if not materialized:
        return []
    return _records(pd.concat(materialized, ignore_index=True))


def _records(frame: pd.DataFrame) -> list[dict[str, JsonValue]]:
    return [
        {str(key): _json_value(value) for key, value in row.items()}
        for row in frame.to_dict("records")
    ]


def _json_value(value: Any) -> JsonValue:
    if value is None:
        return None
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, np.generic):
        return _json_value(value.item())
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, str | int | float | bool):
        return value
    raise DashboardError(
        "DASHBOARD_VALUE_NOT_SERIALIZABLE",
        f"Unsupported dashboard value type: {type(value).__name__}",
    )
