from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_quant.execution.account_ledger as ledger_module
from ashare_quant.execution import (
    AccountLedgerBuilder,
    AccountLedgerError,
    AccountLedgerRequest,
    AccountSnapshot,
    load_bound_account_ledger,
)

CREATED_AT = datetime(2026, 7, 27, 1, 0, tzinfo=UTC)
EXECUTION_DATE = date(2024, 1, 9)


def test_publication_is_complete_idempotent_and_detects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_hash = "f" * 64
    order_hash = "e" * 64
    broker_manifest_path = tmp_path / "broker-manifest.json"
    broker_manifest_path.write_text("broker", encoding="utf-8")
    broker = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(broker_run_id="first-broker-m3c"),
            request_hash="a" * 64,
            execution_outcomes_file=SimpleNamespace(sha256="b" * 64),
            parent_order_plan=SimpleNamespace(
                order_plan_id="first-orders-m3b",
                manifest_content_hash=order_hash,
                sample_manifest_content_hash=sample_hash,
            ),
            metrics=SimpleNamespace(
                execution_date=EXECUTION_DATE,
                initial_cash_fen=10_000_000,
                provisional_cash_after_fills_fen=8_999_500,
            ),
            content_hash=lambda: "c" * 64,
        ),
        manifest_path=broker_manifest_path,
        execution_outcomes=pd.DataFrame(
            [
                {
                    "broker_run_id": "first-broker-m3c",
                    "execution_date": EXECUTION_DATE,
                    "sequence": 1,
                    "listing_id": "SSE:600001:20000101",
                    "symbol": "600001.SH",
                    "side": "BUY",
                    "order_quantity": 1_000,
                    "status": "FILLED",
                    "gross_notional_fen": 1_000_000,
                    "commission_fen": 500,
                    "stamp_tax_fen": 0,
                    "total_fees_fen": 500,
                    "cash_delta_fen": -1_000_500,
                }
            ]
        ),
    )
    order_plan = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                account=AccountSnapshot(
                    account_id="paper-account",
                    as_of_date=date(2024, 1, 8),
                    cash_fen=10_000_000,
                )
            ),
            parent_market_sample=SimpleNamespace(sample_id="shared-sample"),
            content_hash=lambda: order_hash,
        )
    )
    sample = SimpleNamespace(
        manifest=SimpleNamespace(content_hash=lambda: sample_hash),
        selected_instruments=pd.DataFrame({"exchange": ["SSE", "SZSE"]}),
        market_version=SimpleNamespace(
            frames={
                "trading_calendar": pd.DataFrame(
                    {
                        "exchange": ["SSE", "SZSE", "SSE", "SZSE"],
                        "calendar_date": [
                            EXECUTION_DATE,
                            EXECUTION_DATE,
                            date(2024, 1, 10),
                            date(2024, 1, 10),
                        ],
                        "is_open": [True, True, True, True],
                    }
                )
            }
        ),
    )
    monkeypatch.setattr(ledger_module, "load_bound_broker_simulation", lambda **_: broker)
    monkeypatch.setattr(ledger_module, "load_bound_order_plan", lambda **_: order_plan)
    monkeypatch.setattr(ledger_module, "load_bound_research_sample", lambda **_: sample)
    output_root = tmp_path / "accounts"
    builder = AccountLedgerBuilder(
        broker_root=tmp_path,
        order_root=tmp_path,
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        account_root=output_root,
        output_root=output_root,
        clock=lambda: CREATED_AT,
    )
    ledger_request = AccountLedgerRequest(
        account_ledger_id="account-after-first-broker-m3d",
        parent_broker_run_id="first-broker-m3c",
        code_commit="d" * 40,
    )

    first = builder.build(ledger_request)
    second = builder.build(ledger_request)
    bound = load_bound_account_ledger(
        account_root=output_root,
        account_ledger_id=ledger_request.account_ledger_id,
    )
    with first.positions_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert bound.snapshot.cash_fen == 8_999_500
    assert bound.snapshot.positions[0].locked_quantity == 1_000
    assert len(bound.cash_ledger) == 1
    assert len(bound.position_ledger) == 1
    assert len(bound.pending_settlements) == 1
    with pytest.raises(AccountLedgerError) as captured:
        builder.build(ledger_request)
    assert captured.value.code == "ACCOUNT_LEDGER_FILE_CHANGED"
