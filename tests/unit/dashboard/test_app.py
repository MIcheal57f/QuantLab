from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ashare_quant.dashboard.app import create_dashboard_app
from ashare_quant.dashboard.snapshot import DashboardSnapshot


def test_api_serves_immutable_snapshot_contract() -> None:
    snapshot = _snapshot()
    client = TestClient(create_dashboard_app(snapshot=snapshot, frontend_root=None))

    health = client.get("/api/v1/health")
    response = client.get("/api/v1/snapshot")

    assert health.status_code == 200
    assert health.json() == {
        "status": "ok",
        "snapshot_schema_version": "1",
        "snapshot_hash": "a" * 64,
    }
    assert response.status_code == 200
    assert response.json()["meta"]["snapshotHash"] == "a" * 64
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["etag"] == f'"{"a" * 64}"'
    assert client.post("/api/v1/snapshot").status_code == 405
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_built_frontend_is_mounted_at_root(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(
        "<!doctype html><title>AShare Quant Observatory</title>",
        encoding="utf-8",
    )
    client = TestClient(create_dashboard_app(snapshot=_snapshot(), frontend_root=tmp_path))

    response = client.get("/")

    assert response.status_code == 200
    assert "AShare Quant Observatory" in response.text


def test_missing_built_frontend_fails_fast(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Built frontend does not exist"):
        create_dashboard_app(snapshot=_snapshot(), frontend_root=tmp_path)


def _snapshot() -> DashboardSnapshot:
    return DashboardSnapshot(
        meta={"snapshotHash": "a" * 64},
        acceptance={},
        backtest={},
        portfolio={},
        tracks={},
        lineage={},
    )
