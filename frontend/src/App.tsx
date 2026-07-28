import { AlertTriangle, RefreshCw } from "lucide-react";
import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { HashRouter, Navigate, Route, Routes } from "react-router-dom";
import { fetchDashboardSnapshot } from "./api";
import { Shell } from "./components/Shell";
import { DashboardProvider } from "./dashboard-context";
import type { DashboardSnapshot } from "./types";

const AccountPage = lazy(() =>
  import("./pages/AccountPage").then((module) => ({ default: module.AccountPage })),
);
const BacktestPage = lazy(() =>
  import("./pages/BacktestPage").then((module) => ({ default: module.BacktestPage })),
);
const ExecutionPage = lazy(() =>
  import("./pages/ExecutionPage").then((module) => ({ default: module.ExecutionPage })),
);
const LineagePage = lazy(() =>
  import("./pages/LineagePage").then((module) => ({ default: module.LineagePage })),
);
const OperationsPage = lazy(() =>
  import("./pages/OperationsPage").then((module) => ({ default: module.OperationsPage })),
);
const OverviewPage = lazy(() =>
  import("./pages/OverviewPage").then((module) => ({ default: module.OverviewPage })),
);
const PortfolioPage = lazy(() =>
  import("./pages/PortfolioPage").then((module) => ({ default: module.PortfolioPage })),
);

function RouteLoader() {
  return (
    <div className="route-loader" role="status" aria-label="正在加载视图">
      <span />
    </div>
  );
}

function RouteBoundary({ children }: { children: ReactNode }) {
  return <Suspense fallback={<RouteLoader />}>{children}</Suspense>;
}

export default function App() {
  const [snapshot, setSnapshot] = useState<DashboardSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setError(null);
    fetchDashboardSnapshot(controller.signal)
      .then(setSnapshot)
      .catch((reason: unknown) => {
        if (reason instanceof DOMException && reason.name === "AbortError") return;
        setError(reason instanceof Error ? reason.message : "Snapshot request failed.");
      });
    return () => controller.abort();
  }, [attempt]);

  if (error) {
    return (
      <main className="state-screen">
        <div className="state-mark is-error"><AlertTriangle size={24} /></div>
        <span className="eyebrow">SNAPSHOT UNAVAILABLE</span>
        <h1>无法加载观察快照</h1>
        <p>{error}</p>
        <button type="button" className="command-button" onClick={() => setAttempt((value) => value + 1)}>
          <RefreshCw size={17} />重新加载
        </button>
      </main>
    );
  }

  if (!snapshot) {
    return (
      <main className="state-screen loading-screen">
        <div className="brand-mark loading-mark">AQ</div>
        <span className="eyebrow">VERIFYING ARTIFACTS</span>
        <h1>正在建立只读快照</h1>
        <div className="loading-line"><span /></div>
      </main>
    );
  }

  return (
    <DashboardProvider snapshot={snapshot}>
      <HashRouter>
        <Routes>
          <Route element={<Shell />}>
            <Route index element={<RouteBoundary><OverviewPage /></RouteBoundary>} />
            <Route path="backtest" element={<RouteBoundary><BacktestPage /></RouteBoundary>} />
            <Route path="portfolio" element={<RouteBoundary><PortfolioPage /></RouteBoundary>} />
            <Route path="execution" element={<RouteBoundary><ExecutionPage /></RouteBoundary>} />
            <Route path="account" element={<RouteBoundary><AccountPage /></RouteBoundary>} />
            <Route path="operations" element={<RouteBoundary><OperationsPage /></RouteBoundary>} />
            <Route path="lineage" element={<RouteBoundary><LineagePage /></RouteBoundary>} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </HashRouter>
    </DashboardProvider>
  );
}
