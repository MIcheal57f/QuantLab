import {
  BellRing,
  BriefcaseBusiness,
  ChevronRight,
  GitBranch,
  Landmark,
  LineChart,
  Menu,
  PanelLeftClose,
  ShieldCheck,
  Workflow,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useDashboard } from "../dashboard-context";
import { formatDate, shortHash } from "../format";
import type { TrackName } from "../types";

const navigation = [
  { to: "/", label: "系统总览", icon: ShieldCheck },
  { to: "/backtest", label: "回测表现", icon: LineChart },
  { to: "/portfolio", label: "目标组合", icon: BriefcaseBusiness },
  { to: "/execution", label: "订单与执行", icon: Workflow },
  { to: "/account", label: "账户账本", icon: Landmark },
  { to: "/operations", label: "运营与告警", icon: BellRing },
  { to: "/lineage", label: "数据血缘", icon: GitBranch },
] as const;

const pageTitles: Record<string, [string, string]> = {
  "/": ["系统总览", "验收、资金与风险执行状态"],
  "/backtest": ["回测表现", "净值、回撤、换手与成本"],
  "/portfolio": ["目标组合", "多因子评分、调仓与目标权重"],
  "/execution": ["订单与执行", "请求、风险批准与Broker成交"],
  "/account": ["账户账本", "现金、持仓、流水与T+1结算"],
  "/operations": ["运营与告警", "每日状态、偏差、告警与下一动作"],
  "/lineage": ["数据血缘", "从真实样本到验收证据"],
};

export function Shell() {
  const { snapshot, track, setTrack } = useDashboard();
  const location = useLocation();
  const [menuOpen, setMenuOpen] = useState(false);
  const [railCompact, setRailCompact] = useState(false);
  const [title, subtitle] = pageTitles[location.pathname] ?? pageTitles["/"];

  useEffect(() => setMenuOpen(false), [location.pathname]);

  return (
    <div className={`app-shell ${railCompact ? "rail-compact" : ""}`}>
      <aside className={`side-rail ${menuOpen ? "is-open" : ""}`}>
        <div className="brand-block">
          <div className="brand-mark">AQ</div>
          <div className="brand-copy">
            <strong>AShare Quant</strong>
            <span>Observatory</span>
          </div>
          <button
            className="icon-button rail-close-mobile"
            type="button"
            aria-label="关闭导航"
            onClick={() => setMenuOpen(false)}
          >
            <X size={19} />
          </button>
        </div>

        <nav className="primary-nav" aria-label="主导航">
          {navigation.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/"}
              title={railCompact ? label : undefined}
              className={({ isActive }) => (isActive ? "nav-link is-active" : "nav-link")}
            >
              <Icon size={18} strokeWidth={1.8} />
              <span>{label}</span>
              <ChevronRight className="nav-chevron" size={15} />
            </NavLink>
          ))}
        </nav>

        <div className="rail-context">
          <span className="context-label">ACTIVE SAMPLE</span>
          <strong>{snapshot.meta.sampleId}</strong>
          <div className="context-meta">
            <span>BAOSTOCK</span>
            <span>{shortHash(snapshot.meta.codeCommit)}</span>
          </div>
        </div>

        <button
          className="rail-collapse"
          type="button"
          onClick={() => setRailCompact((value) => !value)}
          title={railCompact ? "展开导航" : "收起导航"}
        >
          <PanelLeftClose size={17} />
          <span>{railCompact ? "展开" : "收起导航"}</span>
        </button>
      </aside>

      {menuOpen ? (
        <button className="rail-backdrop" aria-label="关闭导航" onClick={() => setMenuOpen(false)} />
      ) : null}

      <main className="workspace">
        <header className="topbar">
          <button
            className="icon-button mobile-menu"
            type="button"
            aria-label="打开导航"
            onClick={() => setMenuOpen(true)}
          >
            <Menu size={20} />
          </button>
          <div className="page-title">
            <h1>{title}</h1>
            <span>{subtitle}</span>
          </div>
          <div className="topbar-actions">
            <div className="track-switch" aria-label="执行链路">
              {(["normal", "strict"] as TrackName[]).map((value) => (
                <button
                  type="button"
                  key={value}
                  className={track === value ? "is-active" : ""}
                  onClick={() => setTrack(value)}
                >
                  {value === "normal" ? "正常链" : "严格链"}
                </button>
              ))}
            </div>
            <div className="verified-chip" title={`Snapshot ${snapshot.meta.snapshotHash}`}>
              <span />
              已验证
            </div>
            <div className="as-of">
              <span>证据时间</span>
              <strong>{formatDate(snapshot.meta.asOf)}</strong>
            </div>
          </div>
        </header>
        <div className="page-content">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
