"""Recoverably fetch and immutably publish one BaoStock universe history."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date
from pathlib import Path

from ashare_quant.data.baostock_universe import SUPPORTED_BAOSTOCK_UNIVERSES
from ashare_quant.data.universe_ingestion import (
    BaoStockUniverseIngestionRequest,
    BaoStockUniverseIngestionRunner,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--data-version", required=True)
    parser.add_argument(
        "--universe",
        required=True,
        choices=sorted(SUPPORTED_BAOSTOCK_UNIVERSES),
    )
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--data-root", type=Path, default=Path("runtime/data"))
    parser.add_argument("--code-commit", default=None)
    parser.add_argument("--request-timeout-seconds", type=int, default=120)
    parser.add_argument("--max-revision-retries", type=int, default=5)
    parser.add_argument("--retry-backoff-seconds", type=int, default=3)
    args = parser.parse_args()

    request = BaoStockUniverseIngestionRequest(
        run_id=args.run_id,
        data_version=args.data_version,
        universe=args.universe,
        start_date=args.start,
        end_date=args.end,
        code_commit=args.code_commit or _git_commit(),
        request_timeout_seconds=args.request_timeout_seconds,
        max_revision_retries=args.max_revision_retries,
        retry_backoff_seconds=args.retry_backoff_seconds,
    )
    result = BaoStockUniverseIngestionRunner(data_root=args.data_root).run(request)
    print(
        json.dumps(
            {
                "data_version": result.manifest.data_version,
                "distinct_compositions": result.distinct_composition_count,
                "idempotent_reuse": result.idempotent_reuse,
                "manifest": str(result.manifest_path),
                "parquet_files": len(result.parquet_files),
                "provider_snapshots": result.provider_snapshot_count,
                "row_counts": result.manifest.row_counts,
                "state": "PUBLISHED",
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )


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
