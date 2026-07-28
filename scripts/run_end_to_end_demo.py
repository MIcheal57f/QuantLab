"""Run the portfolio-ready end-to-end acceptance demo from one JSON config."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from ashare_quant.acceptance import (
    AcceptanceStatus,
    EndToEndDemoBuilder,
    EndToEndDemoRequest,
    install_demo_input_bundle,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--input-bundle", type=Path)
    parser.add_argument("--input-root", type=Path)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()
    if (args.input_bundle is None) != (args.input_root is None):
        parser.error("--input-bundle and --input-root must be provided together.")

    config_path = args.config.resolve()
    payload = json.loads(config_path.read_text(encoding="utf-8"))
    request_payload = dict(payload["request"])
    request_payload["code_commit"] = args.code_commit or _git_commit()
    request = EndToEndDemoRequest.model_validate(request_payload)
    installed = (
        install_demo_input_bundle(bundle_path=args.input_bundle, input_root=args.input_root)
        if args.input_bundle is not None and args.input_root is not None
        else None
    )
    sample_root = (
        installed.sample_root
        if installed is not None
        else _config_path(config_path, payload["sample_root"])
    )
    universe_data_root = (
        installed.universe_data_root
        if installed is not None
        else _config_path(config_path, payload["universe_data_root"])
    )
    market_data_root = (
        installed.market_data_root
        if installed is not None
        else _config_path(config_path, payload["market_data_root"])
    )
    result = EndToEndDemoBuilder(
        sample_root=sample_root,
        universe_data_root=universe_data_root,
        market_data_root=market_data_root,
        output_root=args.output_root,
    ).build(request)
    summary = json.loads(result.summary_path.read_text(encoding="utf-8"))
    print(
        json.dumps(
            {
                "demo_id": request.demo_id,
                "status": summary["status"],
                "child_artifacts_reused": result.child_artifacts_reused,
                "idempotent_reuse": result.idempotent_reuse,
                "input_bundle": (
                    {
                        "bundle_id": installed.manifest.bundle_id,
                        "bundle_sha256": installed.bundle_sha256,
                        "idempotent_reuse": installed.idempotent_reuse,
                        "input_root": str(installed.input_root),
                    }
                    if installed is not None
                    else None
                ),
                "manifest": str(result.manifest_path),
                "summary": summary,
                "acceptance_checks": str(result.acceptance_checks_path),
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )
    if result.manifest.metrics.status is AcceptanceStatus.FAIL:
        raise SystemExit(1)


def _config_path(config_path: Path, value: str) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (config_path.parent / path).resolve()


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
