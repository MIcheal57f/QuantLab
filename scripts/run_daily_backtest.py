"""Run the daily A-share target-to-account historical replay."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date
from pathlib import Path

from ashare_quant.backtest import BacktestBuilder, BacktestRequest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backtest-id", required=True)
    parser.add_argument("--parent-target-portfolio-id", required=True)
    parser.add_argument("--parent-price-limit-id", required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--initial-cash-fen", required=True, type=int)
    parser.add_argument("--analysis-start", required=True, type=date.fromisoformat)
    parser.add_argument("--analysis-end", required=True, type=date.fromisoformat)
    parser.add_argument("--annualization-sessions", type=int, default=252)
    parser.add_argument("--target-root", required=True, type=Path)
    parser.add_argument("--price-limit-root", required=True, type=Path)
    parser.add_argument("--sample-root", required=True, type=Path)
    parser.add_argument("--universe-data-root", required=True, type=Path)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request = BacktestRequest(
        backtest_id=args.backtest_id,
        parent_target_portfolio_id=args.parent_target_portfolio_id,
        parent_price_limit_id=args.parent_price_limit_id,
        account_id=args.account_id,
        initial_cash_fen=args.initial_cash_fen,
        analysis_start=args.analysis_start,
        analysis_end=args.analysis_end,
        annualization_sessions=args.annualization_sessions,
        code_commit=args.code_commit or _git_commit(),
    )
    result = BacktestBuilder(
        target_root=args.target_root,
        price_limit_root=args.price_limit_root,
        sample_root=args.sample_root,
        universe_data_root=args.universe_data_root,
        market_data_root=args.market_data_root,
        output_root=args.output_root,
    ).build(request)
    print(
        json.dumps(
            {
                "backtest_id": request.backtest_id,
                "idempotent_reuse": result.idempotent_reuse,
                "manifest": str(result.manifest_path),
                "metrics": result.manifest.metrics.model_dump(mode="json"),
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
