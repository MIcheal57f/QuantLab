"""Serve the read-only project observatory from verified artifacts."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from ashare_quant.dashboard import DashboardSnapshotBuilder, load_dashboard_config
from ashare_quant.dashboard.app import create_dashboard_app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--frontend-root", type=Path, default=Path("frontend/dist"))
    parser.add_argument("--api-only", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8765, type=int)
    args = parser.parse_args()

    snapshot = DashboardSnapshotBuilder(load_dashboard_config(args.config)).build()
    app = create_dashboard_app(
        snapshot=snapshot,
        frontend_root=None if args.api_only else args.frontend_root,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
