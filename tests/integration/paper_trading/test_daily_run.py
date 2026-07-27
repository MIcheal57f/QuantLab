from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_quant.paper_trading.daily_run as daily_module
from ashare_quant.execution.account_ledger import AccountStateSnapshot, LedgerPosition
from ashare_quant.execution.order_plan import AccountSnapshot
from ashare_quant.paper_trading import (
    DailyPaperRunBuilder,
    DailyPaperRunError,
    DailyPaperRunRequest,
    DailyRunState,
    DailyRunStateSnapshot,
    load_bound_daily_paper_run,
)
from ashare_quant.paper_trading.daily_run import SignalStatus

CREATED_AT = datetime(2026, 7, 27, 3, 0, tzinfo=UTC)
SIGNAL_DATE = date(2024, 1, 8)
EXECUTION_DATE = date(2024, 1, 9)
NEXT_DATE = date(2024, 1, 10)
SAMPLE_HASH = "f" * 64


def test_signal_day_publication_is_idempotent_and_detects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "output"
    sample, limits = _parents(tmp_path, empty_bars=True)
    outgoing = _outgoing(output_root)
    monkeypatch.setattr(daily_module, "load_bound_research_sample", lambda **_: sample)
    monkeypatch.setattr(daily_module, "load_bound_price_limits", lambda **_: limits)
    builder = _builder(tmp_path, output_root)
    monkeypatch.setattr(
        builder,
        "_process_signal",
        lambda **_: (outgoing, None, SignalStatus.ORDER_GENERATED),
    )
    paper_request = _request(
        trading_date=SIGNAL_DATE,
        signal_target_portfolio_id="top1-weekly-m3a",
    )

    first = builder.run(paper_request)
    second = builder.run(paper_request)
    bound = load_bound_daily_paper_run(
        daily_run_root=output_root,
        daily_run_id=paper_request.daily_run_id,
    )
    with first.risk_checks_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert bound.report.signal_status is SignalStatus.ORDER_GENERATED
    assert bound.report.next_execution_date == EXECUTION_DATE
    assert bound.valuation_positions.empty
    assert len(bound.risk_checks) == 6
    with pytest.raises(DailyPaperRunError) as captured:
        builder.run(paper_request)
    assert captured.value.code == "DAILY_RUN_FILE_CHANGED"


def test_failure_after_broker_resumes_with_second_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "output"
    sample, limits = _parents(tmp_path, empty_bars=False)
    incoming = _incoming(output_root)
    broker = _broker(output_root)
    account = _account(output_root)
    monkeypatch.setattr(daily_module, "load_bound_research_sample", lambda **_: sample)
    monkeypatch.setattr(daily_module, "load_bound_price_limits", lambda **_: limits)
    calls = {"broker": 0, "account": 0}

    def execute(**_: object) -> SimpleNamespace:
        calls["broker"] += 1
        return broker

    def apply_account(**_: object) -> SimpleNamespace:
        calls["account"] += 1
        return account

    failing = _builder(
        tmp_path,
        output_root,
        phase_hook=lambda state: (
            (_ for _ in ()).throw(RuntimeError("injected stop"))
            if state is DailyRunState.EXECUTION_PROCESSED
            else None
        ),
    )
    monkeypatch.setattr(failing, "_load_incoming_order", lambda **_: incoming)
    monkeypatch.setattr(failing, "_process_execution", execute)
    monkeypatch.setattr(failing, "_process_account", apply_account)
    paper_request = _request(
        trading_date=EXECUTION_DATE,
        incoming_order_plan_id="prior-orders-m4a",
    )

    with pytest.raises(RuntimeError, match="injected stop"):
        failing.run(paper_request)

    failed_state = DailyRunStateSnapshot.model_validate_json(
        (output_root / "paper_run_journals" / paper_request.daily_run_id / "state.json").read_text(
            "utf-8"
        )
    )
    assert failed_state.state is DailyRunState.FAILED
    assert failed_state.last_completed_state is DailyRunState.EXECUTION_PROCESSED
    assert calls == {"broker": 1, "account": 0}

    resumed = _builder(tmp_path, output_root)
    monkeypatch.setattr(resumed, "_load_incoming_order", lambda **_: incoming)
    monkeypatch.setattr(resumed, "_process_execution", execute)
    monkeypatch.setattr(resumed, "_process_account", apply_account)
    result = resumed.run(paper_request)
    final_state = DailyRunStateSnapshot.model_validate_json(result.state_path.read_text("utf-8"))

    assert result.manifest.metrics.attempt == 2
    assert final_state.state is DailyRunState.PUBLISHED
    assert final_state.attempt == 2
    assert calls == {"broker": 2, "account": 1}
    assert result.manifest.metrics.filled_orders == 1
    assert result.manifest.metrics.total_equity_fen == 999_500

    monkeypatch.setattr(daily_module, "load_bound_account_ledger", lambda **_: account)
    continuation = _builder(tmp_path, output_root)
    continuation_request = _request(
        daily_run_id="paper-20240110-m4a",
        trading_date=NEXT_DATE,
        parent_daily_run_id=paper_request.daily_run_id,
        parent_account_ledger_id=account.manifest.request.account_ledger_id,
    )
    continued = continuation.run(continuation_request)

    assert not continued.manifest.account_update_applied
    assert continued.manifest.account_ledger is not None
    assert (
        continued.manifest.account_ledger.artifact_id == account.manifest.request.account_ledger_id
    )
    assert not continued.manifest.metrics.account_updated
    assert continued.manifest.metrics.total_equity_fen == 1_000_500


def test_risk_enabled_signal_day_publishes_order_and_approval_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "output"
    sample, limits = _parents(tmp_path, empty_bars=True)
    outgoing = _outgoing(output_root, daily_run_id="paper-20240108-m4b")
    outgoing_risk = _pretrade_risk(output_root)
    monkeypatch.setattr(daily_module, "load_bound_research_sample", lambda **_: sample)
    monkeypatch.setattr(daily_module, "load_bound_price_limits", lambda **_: limits)
    builder = _builder(tmp_path, output_root)
    monkeypatch.setattr(
        builder,
        "_process_signal",
        lambda **_: (outgoing, outgoing_risk, SignalStatus.ORDER_GENERATED),
    )
    request = _request(
        daily_run_id="paper-20240108-m4b",
        trading_date=SIGNAL_DATE,
        signal_target_portfolio_id="top1-weekly-m3a",
        pretrade_risk_enabled=True,
    )

    result = builder.run(request)
    bound = load_bound_daily_paper_run(
        daily_run_root=output_root,
        daily_run_id=request.daily_run_id,
    )

    assert result.manifest.outgoing_order_plan is not None
    assert result.manifest.outgoing_pretrade_risk is not None
    assert bound.report.outgoing_order_plan_id == "paper-20240108-m4b-orders"
    assert bound.report.outgoing_pretrade_risk_id == "paper-20240108-m4b-pretrade-risk"
    assert bound.report.next_execution_date == EXECUTION_DATE


def test_parent_daily_run_requires_exact_outgoing_risk_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "output"
    sample, _ = _parents(tmp_path, empty_bars=True)
    parent = SimpleNamespace(
        report=SimpleNamespace(trading_date=SIGNAL_DATE),
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                account_id="paper-account",
                initial_cash_fen=1_000_000,
                pretrade_risk_enabled=True,
            ),
            account_ledger=None,
            outgoing_order_plan=SimpleNamespace(artifact_id="prior-orders-m4b"),
            outgoing_pretrade_risk=SimpleNamespace(artifact_id="prior-risk-m4b"),
        ),
    )
    monkeypatch.setattr(daily_module, "load_bound_daily_paper_run", lambda **_: parent)
    request = _request(
        daily_run_id="paper-20240109-m4b",
        trading_date=EXECUTION_DATE,
        parent_daily_run_id="paper-20240108-m4b",
        incoming_order_plan_id="prior-orders-m4b",
        incoming_pretrade_risk_id="wrong-risk-m4b",
        pretrade_risk_enabled=True,
    )

    with pytest.raises(DailyPaperRunError) as captured:
        _builder(tmp_path, output_root)._load_parent_run(request=request, sample=sample)

    assert captured.value.code == "PARENT_DAILY_PRETRADE_RISK_MISMATCH"


def test_risk_enabled_parent_cannot_be_downgraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample, _ = _parents(tmp_path, empty_bars=True)
    parent = SimpleNamespace(
        report=SimpleNamespace(trading_date=SIGNAL_DATE),
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                account_id="paper-account",
                initial_cash_fen=1_000_000,
                pretrade_risk_enabled=True,
            )
        ),
    )
    monkeypatch.setattr(daily_module, "load_bound_daily_paper_run", lambda **_: parent)

    with pytest.raises(DailyPaperRunError) as captured:
        _builder(tmp_path, tmp_path / "output")._load_parent_run(
            request=_request(
                daily_run_id="paper-20240109-m4a",
                trading_date=EXECUTION_DATE,
                parent_daily_run_id="paper-20240108-m4b",
            ),
            sample=sample,
        )

    assert captured.value.code == "PARENT_DAILY_PRETRADE_RISK_DOWNGRADE"


def _request(**overrides: object) -> DailyPaperRunRequest:
    values: dict[str, object] = {
        "daily_run_id": "paper-20240108-m4a",
        "trading_date": SIGNAL_DATE,
        "parent_sample_id": "paper-sample",
        "parent_price_limit_id": "paper-limits",
        "account_id": "paper-account",
        "initial_cash_fen": 1_000_000,
        "code_commit": "a" * 40,
    }
    values.update(overrides)
    return DailyPaperRunRequest.model_validate(values)


def _builder(
    tmp_path: Path,
    output_root: Path,
    phase_hook: object | None = None,
) -> DailyPaperRunBuilder:
    return DailyPaperRunBuilder(
        target_root=tmp_path,
        order_root=output_root,
        price_limit_root=tmp_path,
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        account_root=output_root,
        daily_run_root=output_root,
        output_root=output_root,
        clock=lambda: CREATED_AT,
        phase_hook=phase_hook,
    )


def _parents(tmp_path: Path, *, empty_bars: bool) -> tuple[SimpleNamespace, SimpleNamespace]:
    sample_path = tmp_path / "sample-manifest.json"
    sample_path.write_text("sample", encoding="utf-8")
    bars = (
        pd.DataFrame(columns=["listing_id", "trading_date", "close"])
        if empty_bars
        else pd.DataFrame(
            {
                "listing_id": ["AAA", "AAA"],
                "trading_date": [EXECUTION_DATE, NEXT_DATE],
                "close": [10.0, 10.1],
            }
        )
    )
    sample = SimpleNamespace(
        manifest=SimpleNamespace(content_hash=lambda: SAMPLE_HASH),
        manifest_path=sample_path,
        selected_instruments=pd.DataFrame(
            {"listing_id": ["AAA"], "symbol": ["AAA.SH"], "exchange": ["SSE"]}
        ),
        market_version=SimpleNamespace(
            frames={
                "bars_daily": bars,
                "trading_calendar": pd.DataFrame(
                    {
                        "exchange": ["SSE", "SSE", "SSE"],
                        "calendar_date": [SIGNAL_DATE, EXECUTION_DATE, NEXT_DATE],
                        "is_open": [True, True, True],
                    }
                ),
            }
        ),
    )
    limit_path = tmp_path / "limit-manifest.json"
    limit_path.write_text("limits", encoding="utf-8")
    limits = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                price_limit_id="paper-limits",
                start_date=SIGNAL_DATE,
                end_date=NEXT_DATE,
            ),
            parent_sample=SimpleNamespace(manifest_content_hash=SAMPLE_HASH),
            content_hash=lambda: "1" * 64,
        ),
        manifest_path=limit_path,
    )
    return sample, limits


def _outgoing(output_root: Path, *, daily_run_id: str = "paper-20240108-m4a") -> SimpleNamespace:
    order_id = f"{daily_run_id}-orders"
    path = output_root / "order_plans" / order_id / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("outgoing", encoding="utf-8")
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(order_plan_id=order_id),
            metrics=SimpleNamespace(execution_date=EXECUTION_DATE),
            content_hash=lambda: "2" * 64,
        ),
        manifest_path=path,
    )


def _pretrade_risk(output_root: Path) -> SimpleNamespace:
    risk_id = "paper-20240108-m4b-pretrade-risk"
    path = output_root / "pretrade_risk" / risk_id / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("pretrade-risk", encoding="utf-8")
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(pretrade_risk_id=risk_id),
            content_hash=lambda: "6" * 64,
        ),
        manifest_path=path,
    )


def _incoming(output_root: Path) -> SimpleNamespace:
    order_id = "prior-orders-m4a"
    path = output_root / "order_plans" / order_id / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("incoming", encoding="utf-8")
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                order_plan_id=order_id,
                account=AccountSnapshot(
                    account_id="paper-account", as_of_date=SIGNAL_DATE, cash_fen=1_000_000
                ),
            ),
            metrics=SimpleNamespace(execution_date=EXECUTION_DATE),
            parent_market_sample=SimpleNamespace(manifest_content_hash=SAMPLE_HASH),
            content_hash=lambda: "3" * 64,
        ),
        manifest_path=path,
        order_intents=pd.DataFrame(
            {
                "listing_id": ["AAA"],
                "symbol": ["AAA.SH"],
                "target_quantity": [100],
            }
        ),
    )


def _broker(output_root: Path) -> SimpleNamespace:
    broker_id = "paper-20240108-m4a-broker"
    path = output_root / "broker_simulations" / broker_id / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("broker", encoding="utf-8")
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(broker_run_id=broker_id),
            metrics=SimpleNamespace(
                input_orders=1,
                filled_orders=1,
                rejected_orders=0,
                skipped_orders=0,
                total_fees_fen=500,
            ),
            content_hash=lambda: "4" * 64,
        ),
        manifest_path=path,
        execution_outcomes=pd.DataFrame(
            {
                "listing_id": ["AAA"],
                "status": ["FILLED"],
                "reason": [None],
                "order_quantity": [100],
                "side": ["BUY"],
            }
        ),
    )


def _account(output_root: Path) -> SimpleNamespace:
    account_id = "paper-20240108-m4a-account"
    path = output_root / "account_ledgers" / account_id / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("account", encoding="utf-8")
    snapshot = AccountStateSnapshot(
        account_ledger_id=account_id,
        account_id="paper-account",
        as_of_date=EXECUTION_DATE,
        cash_fen=899_500,
        positions=(
            LedgerPosition(
                listing_id="AAA",
                symbol="AAA.SH",
                quantity=100,
                sellable_quantity=100,
                locked_quantity=0,
                cost_basis_fen=100_500,
            ),
        ),
    )
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(account_ledger_id=account_id),
            content_hash=lambda: "5" * 64,
        ),
        manifest_path=path,
        snapshot=snapshot,
    )
