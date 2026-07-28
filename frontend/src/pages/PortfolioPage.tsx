import { useMemo, useState } from "react";
import { factorContributionOption, targetWeightOption } from "../charts";
import { Chart } from "../components/Chart";
import { DataTable, type TableColumn } from "../components/DataTable";
import { DefinitionList, Metric, SectionHeading, StatusBadge } from "../components/Ui";
import { useDashboard } from "../dashboard-context";
import { formatDate, formatPercent } from "../format";
import type { CompositeScore, TargetPosition } from "../types";

export function PortfolioPage() {
  const { snapshot } = useDashboard();
  const { manifest, targetPositions, compositeScores, factorComponents } = snapshot.portfolio;
  const rebalanceDates = useMemo(
    () => Array.from(new Set(targetPositions.map((row) => formatDate(row.rebalance_date)))),
    [targetPositions],
  );
  const [rebalanceDate, setRebalanceDate] = useState(rebalanceDates[0] ?? "");
  const targets = targetPositions.filter((row) => formatDate(row.rebalance_date) === rebalanceDate);
  const [symbol, setSymbol] = useState(targets[0]?.symbol ?? "");
  const activeSymbol = targets.some((row) => row.symbol === symbol) ? symbol : (targets[0]?.symbol ?? "");
  const contributions = factorComponents.filter(
    (row) => formatDate(row.factor_date) === rebalanceDate && row.symbol === activeSymbol,
  );
  const ranking = compositeScores
    .filter((row) => formatDate(row.factor_date) === rebalanceDate)
    .sort((a, b) => a.score_rank - b.score_rank)
    .slice(0, 10);
  const targetColumns: TableColumn<TargetPosition>[] = [
    { key: "rank", label: "排名", align: "center", render: (row) => <span className="rank-cell">{row.score_rank}</span> },
    { key: "symbol", label: "证券", render: (row) => <strong className="mono">{row.symbol}</strong> },
    { key: "score", label: "综合分", align: "right", render: (row) => row.composite_score.toFixed(4) },
    { key: "weight", label: "目标权重", align: "right", render: (row) => formatPercent(row.target_weight) },
    { key: "state", label: "状态", render: () => <StatusBadge value="SELECTED" /> },
  ];
  const rankingColumns: TableColumn<CompositeScore>[] = [
    { key: "rank", label: "排名", align: "center", render: (row) => row.score_rank },
    { key: "symbol", label: "证券", render: (row) => <span className="mono">{row.symbol}</span> },
    { key: "score", label: "综合分", align: "right", render: (row) => row.composite_score.toFixed(4) },
    { key: "selected", label: "入选", render: (row) => <StatusBadge value={row.selected ? "SELECTED" : "WATCH"} /> },
  ];

  return (
    <div className="page-stack page-enter">
      <section className="metric-strip metric-strip-four">
        <Metric label="调仓频率" value={`${manifest.rebalanceIntervalSessions}日`} detail={`${rebalanceDates.length}个调仓日`} />
        <Metric label="Top N" value={manifest.topN} detail="等权持仓" />
        <Metric label="单股权重" value={targets[0] ? formatPercent(targets[0].target_weight) : "-"} />
        <Metric label="现金预留" value={formatPercent(manifest.cashReserveWeight)} tone="warning" />
      </section>

      <section className="surface">
        <SectionHeading
          eyebrow="TARGET CONSTRUCTION"
          title="调仓目标"
          detail="组合层只输出目标，不直接生成订单或修改账户。"
          action={
            <label className="select-control">
              <span>调仓日</span>
              <select value={rebalanceDate} onChange={(event) => setRebalanceDate(event.target.value)}>
                {rebalanceDates.map((value) => <option key={value}>{value}</option>)}
              </select>
            </label>
          }
        />
        <div className="content-grid portfolio-target-grid">
          <Chart option={targetWeightOption(targets)} height={290} ariaLabel="目标持仓权重图" />
          <DataTable rows={targets} columns={targetColumns} rowKey={(row) => row.symbol} dense />
        </div>
      </section>

      <div className="content-grid equal-columns">
        <section className="surface">
          <SectionHeading
            eyebrow="FACTOR ATTRIBUTION"
            title="单股因子贡献"
            detail="方向调整后的Z-score乘以归一化权重。"
            action={
              <label className="select-control">
                <span>证券</span>
                <select value={activeSymbol} onChange={(event) => setSymbol(event.target.value)}>
                  {targets.map((row) => <option key={row.symbol}>{row.symbol}</option>)}
                </select>
              </label>
            }
          />
          <Chart option={factorContributionOption(contributions)} height={260} ariaLabel={`${activeSymbol}因子贡献图`} />
        </section>
        <section className="surface">
          <SectionHeading eyebrow="SCORING CONTRACT" title="组合规则" detail="评价标签不会进入目标组合。" />
          <DefinitionList
            rows={[
              ["预处理", manifest.preprocessingMethod],
              ["评分", manifest.scoreMethod],
              ["因子", snapshot.acceptance.summary.factor_names.join(" / ")],
              ["样本", snapshot.meta.sampleId],
            ]}
          />
          <div className="plain-callout compact-callout">
            <div>
              <strong>无标签信号</strong>
              <span>目标构建只读取当日可用因子值，未来收益只用于研究评价。</span>
            </div>
          </div>
        </section>
      </div>

      <section className="surface">
        <SectionHeading eyebrow="CROSS SECTION" title="综合评分前十" detail={`${rebalanceDate}横截面，按综合分降序。`} />
        <DataTable rows={ranking} columns={rankingColumns} rowKey={(row) => row.symbol} dense />
      </section>
    </div>
  );
}
