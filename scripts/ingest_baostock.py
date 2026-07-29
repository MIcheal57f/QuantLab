"""Fetch, checkpoint, and publish one BaoStock data version."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date
from pathlib import Path

from ashare_quant.data.chunked_ingestion import (
    BaoStockChunkedIngestionRequest,
    BaoStockChunkedIngestionRunner,
)
from ashare_quant.data.ingestion import (
    BaoStockIngestionRequest,
    BaoStockIngestionRunner,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--data-version", required=True)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--code", action="append", required=True)
    parser.add_argument("--chunk-size", type=int, default=None)
    parser.add_argument("--data-root", type=Path, default=Path("runtime/data"))
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request_values = {
        "run_id": args.run_id,
        "data_version": args.data_version,
        "codes": tuple(args.code),
        "start_date": args.start,
        "end_date": args.end,
        "code_commit": args.code_commit or _git_commit(),
    }
    if args.chunk_size is None:
        request = BaoStockIngestionRequest.model_validate(request_values)
        result = BaoStockIngestionRunner(data_root=args.data_root).run(request)
    else:
        request = BaoStockChunkedIngestionRequest.model_validate(
            {**request_values, "chunk_size": args.chunk_size}
        )
        result = BaoStockChunkedIngestionRunner(data_root=args.data_root).run(request)
    summary = {
        "attempt": result.attempt,
        "data_version": result.manifest.data_version,
        "idempotent_reuse": result.idempotent_reuse,
        "manifest": str(result.manifest_path),
        "parquet_files": len(result.parquet_files),
        "row_counts": result.manifest.row_counts,
        "state": "PUBLISHED",
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))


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
