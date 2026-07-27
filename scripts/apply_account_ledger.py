"""Apply one immutable Broker result to an A-share account ledger."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from ashare_quant.execution import AccountLedgerBuilder, AccountLedgerRequest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account-ledger-id", required=True)
    parser.add_argument("--parent-broker-run-id", required=True)
    parser.add_argument("--parent-account-ledger-id", default=None)
    parser.add_argument("--broker-root", required=True, type=Path)
    parser.add_argument("--order-root", required=True, type=Path)
    parser.add_argument("--sample-root", required=True, type=Path)
    parser.add_argument("--universe-data-root", required=True, type=Path)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--account-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request = AccountLedgerRequest(
        account_ledger_id=args.account_ledger_id,
        parent_broker_run_id=args.parent_broker_run_id,
        parent_account_ledger_id=args.parent_account_ledger_id,
        code_commit=args.code_commit or _git_commit(),
    )
    result = AccountLedgerBuilder(
        broker_root=args.broker_root,
        order_root=args.order_root,
        sample_root=args.sample_root,
        universe_data_root=args.universe_data_root,
        market_data_root=args.market_data_root,
        account_root=args.account_root,
        output_root=args.output_root,
    ).build(request)
    print(
        json.dumps(
            {
                "account_ledger_id": request.account_ledger_id,
                "account_snapshot": str(result.account_snapshot_path),
                "idempotent_reuse": result.idempotent_reuse,
                "manifest": str(result.manifest_path),
                "metrics": result.manifest.metrics.model_dump(mode="json"),
                "parent_account_ledger_id": request.parent_account_ledger_id,
                "parent_broker_run_id": request.parent_broker_run_id,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )


def _git_commit() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    )
    return completed.stdout.strip()


if __name__ == "__main__":
    main()
