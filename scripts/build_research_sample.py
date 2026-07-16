"""Select a historical Universe sample, acquire its market data, and bind both versions."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date
from pathlib import Path

from ashare_quant.data.ingestion import BaoStockIngestionRequest, BaoStockIngestionRunner
from ashare_quant.data.research_sample import ResearchSampleBuilder, ResearchSampleRequest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample-id", required=True)
    parser.add_argument("--universe", required=True)
    parser.add_argument("--universe-data-version", required=True)
    parser.add_argument("--market-data-version", required=True)
    parser.add_argument("--market-run-id", required=True)
    parser.add_argument("--selection-date", required=True, type=date.fromisoformat)
    parser.add_argument("--warmup-start", required=True, type=date.fromisoformat)
    parser.add_argument("--analysis-end", required=True, type=date.fromisoformat)
    parser.add_argument("--sample-size", type=int, default=20)
    parser.add_argument("--seed", default="m1j-csi300-development-v1")
    parser.add_argument("--minimum-open-days", type=int, default=40)
    parser.add_argument("--minimum-history-bars", type=int, default=21)
    parser.add_argument("--minimum-future-bars", type=int, default=5)
    parser.add_argument("--universe-data-root", required=True, type=Path)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--output-root", type=Path, default=None)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    code_commit = args.code_commit or _git_commit()
    request = ResearchSampleRequest(
        sample_id=args.sample_id,
        universe_id=args.universe,
        universe_data_version=args.universe_data_version,
        market_data_version=args.market_data_version,
        selection_date=args.selection_date,
        warmup_start=args.warmup_start,
        analysis_end=args.analysis_end,
        sample_size=args.sample_size,
        selection_seed=args.seed,
        minimum_open_days=args.minimum_open_days,
        minimum_history_bars=args.minimum_history_bars,
        minimum_future_bars=args.minimum_future_bars,
        code_commit=code_commit,
    )
    output_root = args.output_root or args.market_data_root
    builder = ResearchSampleBuilder(
        universe_data_root=args.universe_data_root,
        market_data_root=args.market_data_root,
        output_root=output_root,
    )
    selected = builder.select(request)
    ingestion = BaoStockIngestionRunner(data_root=args.market_data_root).run(
        BaoStockIngestionRequest(
            run_id=args.market_run_id,
            data_version=args.market_data_version,
            codes=tuple(selected["source_symbol"]),
            start_date=args.warmup_start,
            end_date=args.analysis_end,
            code_commit=code_commit,
        )
    )
    result = builder.build(request)
    summary = {
        "idempotent_reuse": result.idempotent_reuse,
        "market_ingestion_reuse": ingestion.idempotent_reuse,
        "market_manifest": str(ingestion.manifest_path),
        "metrics": result.manifest.metrics.model_dump(mode="json"),
        "sample_id": request.sample_id,
        "sample_manifest": str(result.manifest_path),
        "selected_symbols": list(selected["symbol"]),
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
