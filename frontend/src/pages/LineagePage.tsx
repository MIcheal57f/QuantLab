import { Database, FileCheck2, Fingerprint, GitCommitHorizontal } from "lucide-react";
import { lineageOption } from "../charts";
import { Chart } from "../components/Chart";
import { DataTable, type TableColumn } from "../components/DataTable";
import { DefinitionList, SectionHeading, StatusBadge } from "../components/Ui";
import { useDashboard } from "../dashboard-context";
import { shortHash } from "../format";
import type { AcceptanceCheck } from "../types";

export function LineagePage() {
  const { snapshot } = useDashboard();
  const columns: TableColumn<AcceptanceCheck>[] = [
    { key: "sequence", label: "#", align: "center", render: (row) => row.sequence },
    { key: "status", label: "状态", render: (row) => <StatusBadge value={row.status} /> },
    { key: "category", label: "类别", render: (row) => <span className="mono">{row.category}</span> },
    { key: "check", label: "检查项", render: (row) => row.check_name },
    { key: "evidence", label: "证据产物", render: (row) => <span className="mono small-mono">{row.evidence_artifact_id}</span> },
    { key: "observed", label: "观察值", render: (row) => row.observed },
  ];

  return (
    <div className="page-stack page-enter">
      <section className="surface lineage-surface">
        <SectionHeading
          eyebrow="IMMUTABLE LINEAGE"
          title="研究到运营的证据链"
          detail="每条边都对应父Manifest引用；悬停节点查看具体产物身份。"
        />
        <div className="lineage-chart-scroll">
          <div className="lineage-chart-content">
            <Chart
              option={lineageOption(snapshot.lineage.nodes, snapshot.lineage.edges)}
              height={520}
              ariaLabel="不可变数据血缘图"
            />
          </div>
        </div>
      </section>

      <div className="content-grid lineage-meta-grid">
        <section className="surface">
          <SectionHeading eyebrow="IDENTITY" title="快照身份" detail="观察台不绕过原产物加载器。" />
          <DefinitionList
            rows={[
              ["Demo", snapshot.meta.demoId],
              ["Backtest", snapshot.meta.backtestId],
              ["Sample", snapshot.meta.sampleId],
              ["Source", snapshot.meta.source.toUpperCase()],
            ]}
          />
        </section>
        <section className="identity-ledger">
          <div><GitCommitHorizontal size={18} /><span>代码提交</span><strong className="mono">{shortHash(snapshot.meta.codeCommit, 16)}</strong></div>
          <div><Fingerprint size={18} /><span>Demo Manifest</span><strong className="mono">{shortHash(snapshot.meta.demoManifestHash, 16)}</strong></div>
          <div><Database size={18} /><span>Backtest Manifest</span><strong className="mono">{shortHash(snapshot.meta.backtestManifestHash, 16)}</strong></div>
          <div><FileCheck2 size={18} /><span>Dashboard Snapshot</span><strong className="mono">{shortHash(snapshot.meta.snapshotHash, 16)}</strong></div>
        </section>
      </div>

      <section className="surface">
        <SectionHeading eyebrow="EVIDENCE INDEX" title="16项验收证据" detail="从检查项直接定位到产物ID。" />
        <DataTable rows={snapshot.acceptance.checks} columns={columns} rowKey={(row) => row.check_name} dense />
      </section>
    </div>
  );
}
