"""Acquire and bind every point-in-time member in one historical universe."""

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
from ashare_quant.data.research_sample import (
    HistoricalResearchSampleBuilder,
    HistoricalResearchSampleRequest,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample-id", required=True)
    parser.add_argument("--universe", required=True)
    parser.add_argument("--universe-data-version", required=True)
    parser.add_argument("--market-data-version", required=True)
    parser.add_argument("--market-run-id", required=True)
    parser.add_argument("--membership-start", required=True, type=date.fromisoformat)
    parser.add_argument("--warmup-start", required=True, type=date.fromisoformat)
    parser.add_argument("--analysis-end", required=True, type=date.fromisoformat)
    parser.add_argument("--chunk-size", type=int, default=25)
    parser.add_argument("--minimum-open-days", type=int, default=250)
    parser.add_argument("--minimum-warmup-open-days", type=int, default=21)
    parser.add_argument("--minimum-member-count", type=int, default=1)
    parser.add_argument("--universe-data-root", required=True, type=Path)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--output-root", type=Path, default=None)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    code_commit = args.code_commit or _git_commit()
    request = HistoricalResearchSampleRequest(
        sample_id=args.sample_id,
        universe_id=args.universe,
        universe_data_version=args.universe_data_version,
        market_data_version=args.market_data_version,
        membership_start=args.membership_start,
        warmup_start=args.warmup_start,
        analysis_end=args.analysis_end,
        minimum_open_days=args.minimum_open_days,
        minimum_warmup_open_days=args.minimum_warmup_open_days,
        minimum_member_count=args.minimum_member_count,
        code_commit=code_commit,
    )
    output_root = args.output_root or args.market_data_root
    builder = HistoricalResearchSampleBuilder(
        universe_data_root=args.universe_data_root,
        market_data_root=args.market_data_root,
        output_root=output_root,
    )
    selected = builder.select(request)
    ingestion = BaoStockChunkedIngestionRunner(data_root=args.market_data_root).run(
        BaoStockChunkedIngestionRequest(
            run_id=args.market_run_id,
            data_version=args.market_data_version,
            codes=tuple(selected["source_symbol"]),
            start_date=args.warmup_start,
            end_date=args.analysis_end,
            chunk_size=args.chunk_size,
            code_commit=code_commit,
        )
    )
    result = builder.build(request)
    summary = {
        "historical_instruments": len(selected),
        "idempotent_reuse": result.idempotent_reuse,
        "market_ingestion_reuse": ingestion.idempotent_reuse,
        "market_manifest": str(ingestion.manifest_path),
        "metrics": result.manifest.metrics.model_dump(mode="json"),
        "sample_id": request.sample_id,
        "sample_manifest": str(result.manifest_path),
        "selection_method": result.manifest.selection_method,
        "universe_data_version": request.universe_data_version,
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
