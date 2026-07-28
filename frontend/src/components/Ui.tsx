import type { ReactNode } from "react";
import { AlertTriangle, Check, Database, Fingerprint } from "lucide-react";
import { formatNumber } from "../format";
import type { TrackSummary } from "../types";

export function SectionHeading({
  eyebrow,
  title,
  detail,
  action,
}: {
  eyebrow: string;
  title: string;
  detail?: string;
  action?: ReactNode;
}) {
  return (
    <header className="section-heading">
      <div>
        <span className="eyebrow">{eyebrow}</span>
        <h2>{title}</h2>
        {detail ? <p>{detail}</p> : null}
      </div>
      {action ? <div className="section-action">{action}</div> : null}
    </header>
  );
}

export function Metric({
  label,
  value,
  detail,
  tone = "default",
}: {
  label: string;
  value: ReactNode;
  detail?: ReactNode;
  tone?: "default" | "positive" | "negative" | "warning";
}) {
  return (
    <div className={`metric metric-${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
      {detail ? <small>{detail}</small> : null}
    </div>
  );
}

export function StatusBadge({ value }: { value: string }) {
  const normalized = value.toUpperCase();
  const tone = ["PASS", "FILLED", "PUBLISHED", "CLEAR", "NORMAL"].includes(normalized)
    ? "positive"
    : ["FAIL", "CRITICAL", "REJECT", "REJECTED"].includes(normalized)
      ? "negative"
      : ["WARNING", "ATTENTION", "SCALE", "REVIEW_REQUIRED", "EXECUTION_DEVIATION"].includes(
            normalized,
          )
        ? "warning"
        : "neutral";
  return <span className={`status-badge status-${tone}`}>{value.replaceAll("_", " ")}</span>;
}

export function EvidenceBand({
  status,
  passed,
  failed,
  sample,
  snapshotHash,
}: {
  status: string;
  passed: number;
  failed: number;
  sample: string;
  snapshotHash: string;
}) {
  return (
    <section className="evidence-band" aria-label="验收状态">
      <div className="evidence-verdict">
        <span className="verdict-icon">
          {status === "PASS" ? <Check size={22} /> : <AlertTriangle size={22} />}
        </span>
        <div>
          <span>端到端验收</span>
          <strong>{status}</strong>
        </div>
      </div>
      <div className="evidence-item">
        <span>检查</span>
        <strong>{passed} / {passed + failed}</strong>
        <small>{failed} failed</small>
      </div>
      <div className="evidence-item evidence-wide">
        <Database size={16} />
        <div>
          <span>研究样本</span>
          <strong>{sample}</strong>
        </div>
      </div>
      <div className="evidence-item evidence-wide">
        <Fingerprint size={16} />
        <div>
          <span>快照身份</span>
          <strong className="mono">{snapshotHash.slice(0, 16)}</strong>
        </div>
      </div>
    </section>
  );
}

export function ExecutionTape({ summary }: { summary: TrackSummary }) {
  const stages = [
    { label: "请求", value: summary.requestedQuantity },
    { label: "批准", value: summary.approvedQuantity },
    { label: "成交", value: summary.filledQuantity },
  ];
  return (
    <div className="execution-tape">
      {stages.map((stage, index) => {
        const ratio = summary.requestedQuantity
          ? Math.round((stage.value / summary.requestedQuantity) * 100)
          : 0;
        return (
          <div className="tape-stage" key={stage.label}>
            <div className="tape-index">0{index + 1}</div>
            <div className="tape-copy">
              <span>{stage.label}</span>
              <strong>{formatNumber(stage.value)}</strong>
              <small>{ratio}% of request</small>
            </div>
            {index < stages.length - 1 ? <div className="tape-connector" /> : null}
          </div>
        );
      })}
    </div>
  );
}

export function DefinitionList({ rows }: { rows: Array<[string, ReactNode]> }) {
  return (
    <dl className="definition-list">
      {rows.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
