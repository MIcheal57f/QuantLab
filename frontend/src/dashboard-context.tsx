import { createContext, useContext, useMemo, useState, type ReactNode } from "react";
import type { DashboardSnapshot, TrackName } from "./types";

interface DashboardContextValue {
  snapshot: DashboardSnapshot;
  track: TrackName;
  setTrack: (track: TrackName) => void;
}

const DashboardContext = createContext<DashboardContextValue | null>(null);

export function DashboardProvider({
  snapshot,
  children,
}: {
  snapshot: DashboardSnapshot;
  children: ReactNode;
}) {
  const [track, setTrack] = useState<TrackName>("strict");
  const value = useMemo(() => ({ snapshot, track, setTrack }), [snapshot, track]);
  return <DashboardContext.Provider value={value}>{children}</DashboardContext.Provider>;
}

export function useDashboard(): DashboardContextValue {
  const value = useContext(DashboardContext);
  if (!value) throw new Error("Dashboard context is unavailable.");
  return value;
}
