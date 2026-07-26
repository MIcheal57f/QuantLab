"""Build direction-adjusted multi-factor scores and target portfolio weights."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date
from pathlib import Path

from ashare_quant.portfolio import (
    FactorScoreInput,
    TargetPortfolioBuilder,
    TargetPortfolioRequest,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target-portfolio-id", required=True)
    parser.add_argument("--factor-input", required=True, action="append", type=_factor_input)
    parser.add_argument("--analysis-start", required=True, type=date.fromisoformat)
    parser.add_argument("--analysis-end", required=True, type=date.fromisoformat)
    parser.add_argument("--top-n", required=True, type=int)
    parser.add_argument("--minimum-aligned-instruments", required=True, type=int)
    parser.add_argument("--rebalance-interval-sessions", type=int, default=5)
    parser.add_argument("--cash-reserve-weight", type=float, default=0.05)
    parser.add_argument("--dataset-root", required=True, action="append", type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request = TargetPortfolioRequest(
        target_portfolio_id=args.target_portfolio_id,
        factor_inputs=tuple(args.factor_input),
        analysis_start=args.analysis_start,
        analysis_end=args.analysis_end,
        top_n=args.top_n,
        minimum_aligned_instruments=args.minimum_aligned_instruments,
        rebalance_interval_sessions=args.rebalance_interval_sessions,
        cash_reserve_weight=args.cash_reserve_weight,
        code_commit=args.code_commit or _git_commit(),
    )
    result = TargetPortfolioBuilder(
        dataset_roots=tuple(args.dataset_root),
        output_root=args.output_root,
    ).build(request)
    print(
        json.dumps(
            {
                "idempotent_reuse": result.idempotent_reuse,
                "manifest": str(result.manifest_path),
                "metrics": result.manifest.metrics.model_dump(mode="json"),
                "parent_factor_datasets": [
                    parent.model_dump(mode="json")
                    for parent in result.manifest.parent_factor_datasets
                ],
                "target_portfolio_id": request.target_portfolio_id,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )


def _factor_input(value: str) -> FactorScoreInput:
    try:
        dataset_id, settings = value.rsplit("=", maxsplit=1)
        weight_text, direction = settings.split(",", maxsplit=1)
        if direction not in {"higher", "lower"}:
            raise ValueError
        return FactorScoreInput(
            dataset_id=dataset_id,
            weight=float(weight_text),
            higher_is_better=direction == "higher",
        )
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            "factor input must use DATASET_ID=WEIGHT,higher|lower"
        ) from exc


def _git_commit() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


if __name__ == "__main__":
    main()
