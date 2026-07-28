"""FastAPI application serving a verified dashboard snapshot and built frontend."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from ashare_quant.dashboard.snapshot import DashboardSnapshot


def create_dashboard_app(
    *,
    snapshot: DashboardSnapshot,
    frontend_root: Path | None,
) -> FastAPI:
    app = FastAPI(
        title="AShare Quant Observatory API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    payload = snapshot.model_dump(mode="json")

    @app.get("/api/v1/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "snapshot_schema_version": snapshot.snapshot_schema_version,
            "snapshot_hash": snapshot.meta["snapshotHash"],
        }

    @app.get("/api/v1/snapshot")
    def dashboard_snapshot() -> JSONResponse:
        return JSONResponse(
            content=payload,
            headers={
                "Cache-Control": "no-store",
                "ETag": f'"{snapshot.meta["snapshotHash"]}"',
            },
        )

    if frontend_root is not None:
        resolved = frontend_root.resolve()
        if not (resolved / "index.html").is_file():
            raise FileNotFoundError(
                f"Built frontend does not exist at {resolved}; run npm --prefix frontend run build."
            )
        app.mount("/", StaticFiles(directory=resolved, html=True), name="frontend")
    return app
