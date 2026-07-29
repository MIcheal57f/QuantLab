"""Run the configured point-in-time universe and historical sample stages."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument(
        "--stage",
        choices=("universe", "sample", "all"),
        default="all",
    )
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    repository_root = Path(__file__).resolve().parents[1]
    config = json.loads(args.config.resolve().read_text(encoding="utf-8"))
    commit = args.code_commit or _git_commit(repository_root)
    roots = {
        name: (repository_root / value).resolve()
        for name, value in config["roots"].items()
    }
    universe = config["universe"]
    market = config["market"]
    sample = config["sample"]

    if args.stage in {"universe", "all"}:
        _run(
            [
                sys.executable,
                str(repository_root / "scripts" / "ingest_baostock_universe.py"),
                "--run-id",
                universe["run_id"],
                "--data-version",
                universe["data_version"],
                "--universe",
                universe["source_key"],
                "--start",
                universe["coverage_start"],
                "--end",
                universe["coverage_end"],
                "--data-root",
                str(roots["universe_data"]),
                "--code-commit",
                commit,
            ],
            repository_root,
        )
    if args.stage in {"sample", "all"}:
        _run(
            [
                sys.executable,
                str(repository_root / "scripts" / "build_historical_research_sample.py"),
                "--sample-id",
                sample["sample_id"],
                "--universe",
                universe["universe_id"],
                "--universe-data-version",
                universe["data_version"],
                "--market-data-version",
                market["data_version"],
                "--market-run-id",
                market["run_id"],
                "--membership-start",
                sample["membership_start"],
                "--warmup-start",
                market["warmup_start"],
                "--analysis-end",
                sample["analysis_end"],
                "--chunk-size",
                str(market["chunk_size"]),
                "--minimum-open-days",
                str(sample["minimum_open_days"]),
                "--minimum-warmup-open-days",
                str(sample["minimum_warmup_open_days"]),
                "--minimum-member-count",
                str(sample["minimum_member_count"]),
                "--universe-data-root",
                str(roots["universe_data"]),
                "--market-data-root",
                str(roots["market_data"]),
                "--output-root",
                str(roots["sample_output"]),
                "--code-commit",
                commit,
            ],
            repository_root,
        )


def _run(command: list[str], repository_root: Path) -> None:
    subprocess.run(command, cwd=repository_root, check=True)


def _git_commit(repository_root: Path) -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repository_root,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


if __name__ == "__main__":
    main()
