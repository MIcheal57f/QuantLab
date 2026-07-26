"""Build one T+1 order-intent plan from a verified target portfolio."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date
from pathlib import Path

from ashare_quant.execution import AccountSnapshot, OrderPlanBuilder, OrderPlanRequest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--order-plan-id", required=True)
    parser.add_argument("--parent-target-portfolio-id", required=True)
    parser.add_argument("--rebalance-date", required=True, type=date.fromisoformat)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--account-as-of", required=True, type=date.fromisoformat)
    parser.add_argument("--cash-fen", required=True, type=int)
    parser.add_argument("--lot-size", type=int, default=100)
    parser.add_argument("--target-root", required=True, type=Path)
    parser.add_argument("--sample-root", required=True, type=Path)
    parser.add_argument("--universe-data-root", required=True, type=Path)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request = OrderPlanRequest(
        order_plan_id=args.order_plan_id,
        parent_target_portfolio_id=args.parent_target_portfolio_id,
        rebalance_date=args.rebalance_date,
        account=AccountSnapshot(
            account_id=args.account_id,
            as_of_date=args.account_as_of,
            cash_fen=args.cash_fen,
        ),
        lot_size=args.lot_size,
        code_commit=args.code_commit or _git_commit(),
    )
    result = OrderPlanBuilder(
        target_root=args.target_root,
        sample_root=args.sample_root,
        universe_data_root=args.universe_data_root,
        market_data_root=args.market_data_root,
        output_root=args.output_root,
    ).build(request)
    print(
        json.dumps(
            {
                "idempotent_reuse": result.idempotent_reuse,
                "manifest": str(result.manifest_path),
                "metrics": result.manifest.metrics.model_dump(mode="json"),
                "order_plan_id": request.order_plan_id,
                "parent_target_portfolio_id": request.parent_target_portfolio_id,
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
