import type { DashboardSnapshot } from "./types";

export async function fetchDashboardSnapshot(signal?: AbortSignal): Promise<DashboardSnapshot> {
  const response = await fetch("/api/v1/snapshot", {
    headers: { Accept: "application/json" },
    signal,
  });
  if (!response.ok) {
    throw new Error(`Snapshot request failed with HTTP ${response.status}.`);
  }
  const payload = (await response.json()) as Partial<DashboardSnapshot>;
  if (
    payload.snapshot_schema_version !== "1" ||
    !payload.meta ||
    !payload.acceptance ||
    !payload.backtest ||
    !payload.portfolio ||
    !payload.tracks ||
    !payload.lineage
  ) {
    throw new Error("Dashboard snapshot uses an unsupported schema.");
  }
  return payload as DashboardSnapshot;
}
