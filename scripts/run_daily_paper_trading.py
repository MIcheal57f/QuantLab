"""Advance one recoverable A-share paper-trading day."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date
from pathlib import Path

from ashare_quant.paper_trading import (
    DailyPaperRunBuilder,
    DailyPaperRunRequest,
    RiskPolicy,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--daily-run-id", required=True)
    parser.add_argument("--trading-date", required=True, type=date.fromisoformat)
    parser.add_argument("--parent-sample-id", required=True)
    parser.add_argument("--parent-price-limit-id", required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--initial-cash-fen", required=True, type=int)
    parser.add_argument("--incoming-order-plan-id", default=None)
    parser.add_argument("--signal-target-portfolio-id", default=None)
    parser.add_argument("--parent-account-ledger-id", default=None)
    parser.add_argument("--parent-daily-run-id", default=None)
    parser.add_argument("--minimum-cash-weight", type=float, default=0.02)
    parser.add_argument("--maximum-single-position-weight", type=float, default=0.25)
    parser.add_argument("--maximum-position-count", type=int, default=10)
    parser.add_argument("--maximum-drawdown", type=float, default=0.10)
    parser.add_argument("--target-root", required=True, type=Path)
    parser.add_argument("--order-root", required=True, type=Path)
    parser.add_argument("--price-limit-root", required=True, type=Path)
    parser.add_argument("--sample-root", required=True, type=Path)
    parser.add_argument("--universe-data-root", required=True, type=Path)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--account-root", required=True, type=Path)
    parser.add_argument("--daily-run-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request = DailyPaperRunRequest(
        daily_run_id=args.daily_run_id,
        trading_date=args.trading_date,
        parent_sample_id=args.parent_sample_id,
        parent_price_limit_id=args.parent_price_limit_id,
        account_id=args.account_id,
        initial_cash_fen=args.initial_cash_fen,
        incoming_order_plan_id=args.incoming_order_plan_id,
        signal_target_portfolio_id=args.signal_target_portfolio_id,
        parent_account_ledger_id=args.parent_account_ledger_id,
        parent_daily_run_id=args.parent_daily_run_id,
        risk_policy=RiskPolicy(
            minimum_cash_weight=args.minimum_cash_weight,
            maximum_single_position_weight=args.maximum_single_position_weight,
            maximum_position_count=args.maximum_position_count,
            maximum_drawdown=args.maximum_drawdown,
        ),
        code_commit=args.code_commit or _git_commit(),
    )
    result = DailyPaperRunBuilder(
        target_root=args.target_root,
        order_root=args.order_root,
        price_limit_root=args.price_limit_root,
        sample_root=args.sample_root,
        universe_data_root=args.universe_data_root,
        market_data_root=args.market_data_root,
        account_root=args.account_root,
        daily_run_root=args.daily_run_root,
        output_root=args.output_root,
    ).run(request)
    print(
        json.dumps(
            {
                "daily_run_id": request.daily_run_id,
                "idempotent_reuse": result.idempotent_reuse,
                "manifest": str(result.manifest_path),
                "report": json.loads(result.daily_report_path.read_text("utf-8")),
                "state": json.loads(result.state_path.read_text("utf-8")),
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
