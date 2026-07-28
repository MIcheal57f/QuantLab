"""Read-only dashboard snapshots built from immutable project artifacts."""

from ashare_quant.dashboard.snapshot import (
    DashboardConfig,
    DashboardSnapshot,
    DashboardSnapshotBuilder,
    load_dashboard_config,
)

__all__ = [
    "DashboardConfig",
    "DashboardSnapshot",
    "DashboardSnapshotBuilder",
    "load_dashboard_config",
]
