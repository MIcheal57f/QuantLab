"""Build a versioned execution price-limit overlay for a verified sample."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date
from pathlib import Path

from ashare_quant.execution import PriceLimitBuilder, PriceLimitRequest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--price-limit-id", required=True)
    parser.add_argument("--parent-sample-id", required=True)
    parser.add_argument("--start-date", required=True, type=date.fromisoformat)
    parser.add_argument("--end-date", required=True, type=date.fromisoformat)
    parser.add_argument("--sample-root", required=True, type=Path)
    parser.add_argument("--universe-data-root", required=True, type=Path)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request = PriceLimitRequest(
        price_limit_id=args.price_limit_id,
        parent_sample_id=args.parent_sample_id,
        start_date=args.start_date,
        end_date=args.end_date,
        code_commit=args.code_commit or _git_commit(),
    )
    result = PriceLimitBuilder(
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
                "parent_sample_id": request.parent_sample_id,
                "price_limit_id": request.price_limit_id,
                "rule_version": request.rule_version,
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
