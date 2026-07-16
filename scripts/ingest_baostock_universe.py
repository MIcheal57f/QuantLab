"""Fetch and immutably publish one bounded BaoStock index-universe history."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

from ashare_quant.data.baostock_source import SOURCE
from ashare_quant.data.baostock_universe import (
    SUPPORTED_BAOSTOCK_UNIVERSES,
    BaoStockUniverseSource,
    universe_source_request_hash,
)
from ashare_quant.data.evidence import EvidenceAttemptStatus, JsonlEvidenceRecorder
from ashare_quant.data.manifest import read_manifest
from ashare_quant.data.publisher import (
    PUBLISHED_UNIVERSE_TABLES,
    FrameBatchPublicationRequest,
    FrameBatchPublisher,
    FrameDatasetInput,
)
from ashare_quant.data.universe import UniverseBatchValidator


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
    args = parser.parse_args()

    request_hash = universe_source_request_hash(
        universe=args.universe,
        start_date=args.start,
        end_date=args.end,
    )
    data_root = args.data_root.resolve()
    manifest_path = data_root / "manifests" / f"{args.data_version}.json"
    if manifest_path.exists():
        manifest = read_manifest(manifest_path)
        if (
            manifest.source == SOURCE
            and manifest.source_request_hash == request_hash
            and {dataset.name for dataset in manifest.datasets} == PUBLISHED_UNIVERSE_TABLES
        ):
            print(
                json.dumps(
                    {
                        "data_version": manifest.data_version,
                        "idempotent_reuse": True,
                        "manifest": str(manifest_path),
                        "row_counts": manifest.row_counts,
                    },
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
            )
            return
        raise RuntimeError("Published data_version belongs to a different universe request.")

    started_at = datetime.now(UTC)
    recorder = JsonlEvidenceRecorder(
        data_root=data_root,
        source=SOURCE,
        run_id=args.run_id,
        attempt=_next_attempt(data_root=data_root, run_id=args.run_id),
        started_at=started_at,
    )
    try:
        universe_slice = BaoStockUniverseSource.from_installed(evidence_sink=recorder).load_history(
            universe=args.universe,
            start_date=args.start,
            end_date=args.end,
            data_version=args.data_version,
            system_available_at=started_at,
        )
    except BaseException as exc:
        recorder.finalize(
            status=EvidenceAttemptStatus.FAILED,
            finished_at=datetime.now(UTC),
            error_code=str(getattr(exc, "code", type(exc).__name__)),
            error_message=str(exc),
        )
        raise

    evidence = recorder.finalize(
        status=EvidenceAttemptStatus.SUCCEEDED,
        finished_at=datetime.now(UTC),
    )
    frames = {
        "instruments": universe_slice.instruments,
        "universes": universe_slice.universes,
        "universe_memberships": universe_slice.universe_memberships,
    }
    publication = FrameBatchPublisher(
        data_root=data_root,
        required_tables=PUBLISHED_UNIVERSE_TABLES,
        batch_validator=UniverseBatchValidator(),
    ).publish(
        FrameBatchPublicationRequest(
            datasets=tuple(
                FrameDatasetInput(table_name=table_name, frame=frame)
                for table_name, frame in sorted(frames.items())
            ),
            data_version=args.data_version,
            source=SOURCE,
            source_request_hash=universe_slice.source_request_hash,
            source_evidence_manifest=evidence.manifest_file,
            code_commit=args.code_commit or _git_commit(),
            created_at=started_at,
        )
    )
    print(
        json.dumps(
            {
                "data_version": publication.manifest.data_version,
                "distinct_compositions": universe_slice.distinct_composition_count,
                "idempotent_reuse": False,
                "manifest": str(publication.manifest_path),
                "parquet_files": len(publication.parquet_files),
                "provider_snapshots": universe_slice.provider_snapshot_count,
                "row_counts": publication.manifest.row_counts,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )


def _next_attempt(*, data_root: Path, run_id: str) -> int:
    run_root = data_root / "raw" / SOURCE / run_id
    attempts = [
        int(path.name.removeprefix("attempt="))
        for path in run_root.glob("attempt=*")
        if path.is_dir() and path.name.removeprefix("attempt=").isdigit()
    ]
    return max(attempts, default=0) + 1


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
