import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchDashboardSnapshot } from "./api";

const validPayload = {
  snapshot_schema_version: "1",
  meta: {},
  acceptance: {},
  backtest: {},
  portfolio: {},
  tracks: {},
  lineage: {},
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("fetchDashboardSnapshot", () => {
  it("requests the read-only endpoint and accepts the complete top-level schema", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(validPayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    const payload = await fetchDashboardSnapshot(controller.signal);

    expect(payload.snapshot_schema_version).toBe("1");
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/snapshot", {
      headers: { Accept: "application/json" },
      signal: controller.signal,
    });
  });

  it("rejects incomplete or unsupported snapshot payloads", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({ ...validPayload, snapshot_schema_version: "2", lineage: undefined }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    await expect(fetchDashboardSnapshot()).rejects.toThrow("unsupported schema");
  });

  it("surfaces HTTP failures before parsing a snapshot", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("unavailable", { status: 503 })));

    await expect(fetchDashboardSnapshot()).rejects.toThrow("HTTP 503");
  });
});
