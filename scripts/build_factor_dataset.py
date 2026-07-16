"""Build a registered point-in-time factor and forward-return label dataset."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date
from pathlib import Path

from ashare_quant.research import (
    FactorDatasetBuilder,
    FactorDatasetRequest,
    FactorKind,
    FactorSpec,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset-id", required=True)
    parser.add_argument("--sample-id", required=True)
    parser.add_argument("--analysis-start", required=True, type=date.fromisoformat)
    parser.add_argument("--analysis-end", required=True, type=date.fromisoformat)
    parser.add_argument("--factor", required=True, choices=tuple(FactorKind))
    parser.add_argument("--lookback", required=True, type=int)
    parser.add_argument("--label-start-offset", type=int, default=1)
    parser.add_argument("--label-end-offset", type=int, default=5)
    parser.add_argument("--include-suspended", action="store_true")
    parser.add_argument("--include-st", action="store_true")
    parser.add_argument("--sample-root", required=True, type=Path)
    parser.add_argument("--universe-data-root", required=True, type=Path)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request = FactorDatasetRequest(
        dataset_id=args.dataset_id,
        sample_id=args.sample_id,
        analysis_start=args.analysis_start,
        analysis_end=args.analysis_end,
        factor=FactorSpec(
            kind=FactorKind(args.factor),
            lookback_sessions=args.lookback,
        ),
        label_start_offset_sessions=args.label_start_offset,
        label_end_offset_sessions=args.label_end_offset,
        exclude_suspended=not args.include_suspended,
        exclude_st=not args.include_st,
        code_commit=args.code_commit or _git_commit(),
    )
    result = FactorDatasetBuilder(
        sample_root=args.sample_root,
        universe_data_root=args.universe_data_root,
        market_data_root=args.market_data_root,
        output_root=args.output_root,
    ).build(request)
    print(
        json.dumps(
            {
                "dataset_id": request.dataset_id,
                "factor_metadata": result.manifest.factor_metadata.model_dump(mode="json"),
                "idempotent_reuse": result.idempotent_reuse,
                "manifest": str(result.manifest_path),
                "metrics": result.manifest.metrics.model_dump(mode="json"),
                "parent_sample": request.sample_id,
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
