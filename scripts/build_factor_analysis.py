"""Build Rank IC and five-quantile returns from one verified M2A dataset."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from ashare_quant.research import FactorAnalysisBuilder, FactorAnalysisRequest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--analysis-id", required=True)
    parser.add_argument("--parent-dataset-id", required=True)
    parser.add_argument("--quantiles", type=int, default=5)
    parser.add_argument("--minimum-cross-section-size", type=int, default=10)
    parser.add_argument("--minimum-evaluated-dates", type=int, default=2)
    parser.add_argument("--lower-is-better", action="store_true")
    parser.add_argument("--dataset-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request = FactorAnalysisRequest(
        analysis_id=args.analysis_id,
        parent_dataset_id=args.parent_dataset_id,
        quantiles=args.quantiles,
        minimum_cross_section_size=args.minimum_cross_section_size,
        minimum_evaluated_dates=args.minimum_evaluated_dates,
        factor_higher_is_better=not args.lower_is_better,
        code_commit=args.code_commit or _git_commit(),
    )
    result = FactorAnalysisBuilder(
        dataset_root=args.dataset_root,
        output_root=args.output_root,
    ).build(request)
    summary = json.loads(result.summary_path.read_text(encoding="utf-8"))
    print(
        json.dumps(
            {
                "analysis_id": request.analysis_id,
                "idempotent_reuse": result.idempotent_reuse,
                "manifest": str(result.manifest_path),
                "metrics": result.manifest.metrics.model_dump(mode="json"),
                "parent_dataset_id": request.parent_dataset_id,
                "summary": summary,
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
