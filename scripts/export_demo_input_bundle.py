"""Export a deterministic, hash-verified input bundle for the portfolio demo."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ashare_quant.acceptance import export_demo_input_bundle


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    config_path = args.config.resolve()
    payload = json.loads(config_path.read_text(encoding="utf-8"))
    result = export_demo_input_bundle(
        bundle_id=payload["portable_bundle_id"],
        sample_root=_config_path(config_path, payload["sample_root"]),
        sample_id=payload["request"]["sample_id"],
        market_data_root=_config_path(config_path, payload["market_data_root"]),
        universe_data_root=_config_path(config_path, payload["universe_data_root"]),
        destination=args.output,
    )
    print(
        json.dumps(
            {
                "bundle_id": result.manifest.bundle_id,
                "bundle_manifest_content_hash": result.manifest.content_hash(),
                "bundle_sha256": result.bundle_sha256,
                "file_count": len(result.manifest.files),
                "idempotent_reuse": result.idempotent_reuse,
                "output": str(result.bundle_path),
                "payload_bytes": result.manifest.payload_bytes,
                "sample_id": result.manifest.sample_id,
                "source": result.manifest.source,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )


def _config_path(config_path: Path, value: str) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (config_path.parent / path).resolve()


if __name__ == "__main__":
    main()
