import type { EChartsOption } from "echarts";
import type {
  DailyValue,
  FactorComponent,
  LineageEdge,
  LineageNode,
  RebalanceEvent,
  TargetPosition,
  TrackSummary,
} from "./types";
import { formatCompactMoney, formatDate, formatMoney, formatPercent } from "./format";

const ink = "#26312c";
const muted = "#718078";
const grid = "#dbe1dc";
const green = "#1f7a55";
const red = "#c4553a";
const amber = "#c58a2b";
const blue = "#2d657c";
const pale = "#aab5ae";

const baseTooltip = {
  backgroundColor: "#15201c",
  borderWidth: 0,
  textStyle: { color: "#f5f7f4", fontFamily: "IBM Plex Mono" },
  extraCssText: "border-radius:4px;padding:10px 12px;box-shadow:none",
};

const axis = {
  axisLine: { lineStyle: { color: grid } },
  axisTick: { show: false },
  axisLabel: { color: muted, fontFamily: "IBM Plex Mono", fontSize: 11 },
  splitLine: { lineStyle: { color: grid, type: "dashed" as const } },
};

export function equityOption(rows: DailyValue[]): EChartsOption {
  return {
    animationDuration: 650,
    color: [ink, green, red],
    grid: [
      { left: 68, right: 24, top: 28, height: "57%" },
      { left: 68, right: 24, top: "75%", height: "14%" },
    ],
    tooltip: {
      ...baseTooltip,
      trigger: "axis",
      formatter: (params: unknown) => {
        const points = params as Array<{ axisValue: string; marker: string; seriesName: string; value: number }>;
        if (!points.length) return "";
        return [
          `<b>${formatDate(points[0].axisValue)}</b>`,
          ...points.map((point) =>
            point.seriesName === "回撤"
              ? `${point.marker}${point.seriesName} ${formatPercent(point.value)}`
              : `${point.marker}${point.seriesName} ${formatMoney(point.value, 0)}`,
          ),
        ].join("<br/>");
      },
    },
    xAxis: [
      {
        ...axis,
        type: "category",
        boundaryGap: false,
        data: rows.map((row) => row.trading_date),
        axisLabel: { show: false },
      },
      {
        ...axis,
        type: "category",
        boundaryGap: false,
        gridIndex: 1,
        data: rows.map((row) => row.trading_date),
        axisLabel: {
          ...axis.axisLabel,
          formatter: (value: string) => formatDate(value).slice(5),
          interval: 4,
        },
      },
    ],
    yAxis: [
      {
        ...axis,
        type: "value",
        scale: true,
        axisLabel: { ...axis.axisLabel, formatter: (value: number) => `${(value / 10_000).toFixed(0)}万` },
      },
      {
        ...axis,
        type: "value",
        gridIndex: 1,
        min: 0,
        axisLabel: { ...axis.axisLabel, formatter: (value: number) => formatPercent(value, 0) },
      },
    ],
    series: [
      {
        name: "总权益",
        type: "line",
        data: rows.map((row) => row.total_equity_fen / 100),
        symbol: "none",
        lineStyle: { width: 2.4, color: ink },
        areaStyle: { color: "rgba(31,122,85,0.08)" },
      },
      {
        name: "现金",
        type: "line",
        data: rows.map((row) => row.cash_fen / 100),
        symbol: "none",
        lineStyle: { width: 1.2, color: blue, type: "dashed" },
      },
      {
        name: "回撤",
        type: "bar",
        xAxisIndex: 1,
        yAxisIndex: 1,
        data: rows.map((row) => row.drawdown),
        itemStyle: { color: red },
        barMaxWidth: 18,
      },
    ],
  };
}

export function turnoverOption(rows: RebalanceEvent[]): EChartsOption {
  return {
    color: [blue, amber],
    grid: { left: 60, right: 24, top: 24, bottom: 42 },
    tooltip: { ...baseTooltip, trigger: "axis" },
    legend: { bottom: 0, textStyle: { color: muted } },
    xAxis: {
      ...axis,
      type: "category",
      data: rows.map((row) => formatDate(row.execution_date).slice(5)),
    },
    yAxis: [
      {
        ...axis,
        type: "value",
        axisLabel: { ...axis.axisLabel, formatter: (value: number) => formatPercent(value, 0) },
      },
      {
        ...axis,
        type: "value",
        axisLabel: { ...axis.axisLabel, formatter: (value: number) => formatCompactMoney(value) },
      },
    ],
    series: [
      {
        name: "换手率",
        type: "bar",
        data: rows.map((row) => row.turnover),
        barWidth: 22,
        itemStyle: { color: blue, borderRadius: [2, 2, 0, 0] },
      },
      {
        name: "交易成本",
        type: "line",
        yAxisIndex: 1,
        data: rows.map((row) => row.trading_cost_fen),
        symbolSize: 7,
        lineStyle: { color: amber, width: 2 },
        itemStyle: { color: amber },
      },
    ],
  };
}

export function targetWeightOption(rows: TargetPosition[]): EChartsOption {
  return {
    grid: { left: 76, right: 28, top: 16, bottom: 30 },
    tooltip: {
      ...baseTooltip,
      trigger: "axis",
      formatter: (params: unknown) => {
        const point = (params as Array<{ name: string; value: number }>)[0];
        return `${point.name}<br/>目标权重 ${formatPercent(point.value)}`;
      },
    },
    xAxis: {
      ...axis,
      type: "value",
      max: 0.25,
      axisLabel: { ...axis.axisLabel, formatter: (value: number) => formatPercent(value, 0) },
    },
    yAxis: {
      ...axis,
      type: "category",
      inverse: true,
      data: rows.map((row) => row.symbol),
      splitLine: { show: false },
    },
    series: [
      {
        type: "bar",
        data: rows.map((row) => row.target_weight),
        barWidth: 18,
        itemStyle: { color: green, borderRadius: [0, 2, 2, 0] },
        label: {
          show: true,
          position: "right",
          color: ink,
          formatter: (params: unknown) => {
            const value = (params as { value?: unknown }).value;
            return formatPercent(Number(value ?? 0), 0);
          },
        },
      },
    ],
  };
}

export function factorContributionOption(rows: FactorComponent[]): EChartsOption {
  return {
    grid: { left: 112, right: 40, top: 18, bottom: 34 },
    tooltip: {
      ...baseTooltip,
      trigger: "axis",
      formatter: (params: unknown) => {
        const point = (params as Array<{ name: string; value: number }>)[0];
        return `${point.name}<br/>加权贡献 ${Number(point.value).toFixed(4)}`;
      },
    },
    xAxis: { ...axis, type: "value", splitNumber: 5 },
    yAxis: {
      ...axis,
      type: "category",
      data: rows.map((row) => row.factor_name),
      splitLine: { show: false },
    },
    series: [
      {
        type: "bar",
        data: rows.map((row) => ({
          value: row.weighted_score_component,
          itemStyle: { color: row.weighted_score_component >= 0 ? green : red },
        })),
        barWidth: 18,
      },
    ],
  };
}

export function executionCompareOption(
  normal: TrackSummary,
  strict: TrackSummary,
): EChartsOption {
  return {
    grid: { left: 82, right: 24, top: 18, bottom: 42 },
    tooltip: { ...baseTooltip, trigger: "axis", axisPointer: { type: "shadow" } },
    legend: { bottom: 0, textStyle: { color: muted } },
    xAxis: { ...axis, type: "value" },
    yAxis: {
      ...axis,
      type: "category",
      data: ["请求", "批准", "成交"],
      splitLine: { show: false },
    },
    series: [
      {
        name: "正常链",
        type: "bar",
        data: [normal.requestedQuantity, normal.approvedQuantity, normal.filledQuantity],
        barWidth: 14,
        itemStyle: { color: green },
      },
      {
        name: "严格链",
        type: "bar",
        data: [strict.requestedQuantity, strict.approvedQuantity, strict.filledQuantity],
        barWidth: 14,
        itemStyle: { color: amber },
      },
    ],
  };
}

export function capitalOption(cashFen: number, marketValueFen: number): EChartsOption {
  return {
    tooltip: {
      ...baseTooltip,
      trigger: "item",
      formatter: (params: unknown) => {
        const point = params as { name?: string; value?: unknown; percent?: number };
        return `${point.name ?? ""}<br/>${formatMoney(Number(point.value ?? 0))} · ${(
          point.percent ?? 0
        ).toFixed(1)}%`;
      },
    },
    legend: {
      bottom: 0,
      textStyle: { color: muted },
      itemWidth: 10,
      itemHeight: 10,
    },
    series: [
      {
        type: "pie",
        radius: ["58%", "80%"],
        center: ["50%", "44%"],
        avoidLabelOverlap: true,
        label: { show: false },
        itemStyle: { borderColor: "#fff", borderWidth: 3 },
        data: [
          { name: "现金", value: cashFen, itemStyle: { color: blue } },
          { name: "持仓市值", value: marketValueFen, itemStyle: { color: green } },
        ],
      },
    ],
  };
}

export function lineageOption(nodes: LineageNode[], edges: LineageEdge[]): EChartsOption {
  const positions: Record<string, [number, number]> = {};
  const factorNodes = nodes.filter((node) => node.kind === "research");
  const normalNode = nodes.find((node) => node.id === "normal-track");
  const strictNode = nodes.find((node) => node.id === "strict-track");
  nodes.forEach((node) => {
    if (node.kind === "data") positions[node.id] = [80, 210];
    if (node.kind === "portfolio") positions[node.id] = [520, 145];
    if (node.kind === "rules") positions[node.id] = [520, 300];
    if (node.kind === "acceptance") positions[node.id] = [980, 210];
  });
  factorNodes.forEach((node, index) => {
    positions[node.id] = [300, 85 + index * 125];
  });
  if (normalNode) positions[normalNode.id] = [760, 130];
  if (strictNode) positions[strictNode.id] = [760, 285];
  const kindColors: Record<LineageNode["kind"], string> = {
    data: blue,
    research: "#64766c",
    portfolio: green,
    rules: amber,
    execution: ink,
    risk: red,
    acceptance: green,
  };
  return {
    tooltip: {
      ...baseTooltip,
      formatter: (params: unknown) => {
        const point = params as {
          dataType?: string;
          data?: { name?: string; detail?: string; description?: string };
        };
        const data = point.data ?? {};
        return point.dataType === "edge"
          ? data.description ?? ""
          : `${data.name ?? ""}<br/>${data.detail ?? ""}`;
      },
    },
    series: [
      {
        type: "graph",
        layout: "none",
        left: 80,
        right: 80,
        top: 34,
        bottom: 34,
        roam: false,
        symbol: "roundRect",
        symbolSize: [148, 58],
        label: {
          show: true,
          color: "#ffffff",
          fontFamily: "Archivo Variable",
          fontSize: 12,
          width: 126,
          overflow: "truncate",
        },
        edgeLabel: {
          show: true,
          color: muted,
          fontSize: 10,
          formatter: (params: unknown) =>
            (params as { data?: { description?: string } }).data?.description ?? "",
        },
        lineStyle: { color: pale, width: 1.2, curveness: 0.08 },
        emphasis: { focus: "adjacency", lineStyle: { width: 2 } },
        data: nodes.map((node) => ({
          id: node.id,
          name: node.label,
          detail: node.detail,
          x: positions[node.id]?.[0] ?? 0,
          y: positions[node.id]?.[1] ?? 0,
          itemStyle: { color: kindColors[node.kind] },
        })),
        edges: edges.map((edge) => ({
          source: edge.source,
          target: edge.target,
          description: edge.label,
        })),
      },
    ],
  };
}
