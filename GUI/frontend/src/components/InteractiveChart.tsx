import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import type { EChartsOption } from "echarts";
import { LineChart, LinesChart, ScatterChart } from "echarts/charts";
import { DataZoomComponent, GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, TitleComponent, TooltipComponent, VisualMapComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";

import { chartColors, seriesPalette, useThemeName } from "../chartTheme";

echarts.use([
  LineChart, LinesChart, ScatterChart, GridComponent, TooltipComponent, DataZoomComponent,
  LegendComponent, MarkLineComponent, MarkAreaComponent, TitleComponent, VisualMapComponent, CanvasRenderer,
]);

/** 后端历史摘要中的交互图描述；option 只交给 ECharts，不作为 HTML 渲染。 */
export type WorkflowChart = {
  chart_id: string;
  title: string;
  option: EChartsOption;
  static_name: string;
  has_png: boolean;
  has_pdf: boolean;
};

type InteractiveChartProps = {
  option: EChartsOption;
  ariaLabel: string;
  className?: string;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** 合并主题默认值与后端 option；数组按项合并，不修改调用方对象。 */
function mergeOption(base: unknown, override: unknown): unknown {
  if (override === undefined) return base;
  if (Array.isArray(override)) {
    return override.map((item, index) => mergeOption(Array.isArray(base) ? base[index] : base, item));
  }
  if (isRecord(base) && isRecord(override)) {
    const keys = new Set([...Object.keys(base), ...Object.keys(override)]);
    return Object.fromEntries([...keys].map(key => [key, mergeOption(base[key], override[key])]));
  }
  return override;
}

/** 对数轴刻度：常规量级保留原样，其余用 m×10^n 记法。 */
function logTickLabel(value: number): string {
  if (!Number.isFinite(value) || value === 0) return String(value);
  const exponent = Math.floor(Math.log10(Math.abs(value)));
  if (exponent >= -2 && exponent <= 3) return String(value);
  const mantissa = value / 10 ** exponent;
  return `${Number(mantissa.toFixed(1))}e${exponent}`;
}

function themedOption(option: EChartsOption): EChartsOption {
  const colors = chartColors();
  const axis = {
    axisLine: { lineStyle: { color: colors.axis } },
    axisTick: { lineStyle: { color: colors.axis } },
    axisLabel: { color: colors.muted },
    splitLine: { lineStyle: { color: colors.grid } },
  };
  const defaults: EChartsOption = {
    animation: false,
    color: seriesPalette(),
    textStyle: { color: colors.text },
    legend: { type: "scroll", top: 8, left: 12, right: 12, textStyle: { color: colors.text } },
    tooltip: {
      trigger: "axis", confine: true, backgroundColor: colors.surface,
      borderColor: colors.axis, textStyle: { color: colors.text },
    },
    xAxis: axis,
    yAxis: axis,
  };
  // 后端给的多面板几何自带 top/height；再套默认 grid 的 containLabel 会压扁绘图区。
  if (option.grid === undefined) {
    defaults.grid = { left: 64, right: 28, top: 64, bottom: 76, containLabel: true };
  }
  if (option.dataZoom === undefined) {
    defaults.dataZoom = [
      { type: "inside", filterMode: "none" },
      {
        type: "slider", bottom: 16, height: 22, borderColor: colors.axis,
        backgroundColor: "transparent", fillerColor: colors.accentSoft,
        textStyle: { color: colors.muted }, handleStyle: { color: colors.surface, borderColor: colors.accent },
      },
    ];
  }
  const merged = mergeOption(defaults, option) as EChartsOption;
  // 对数轴默认按长小数显示刻度；改用科学计数，避免 0.0000000000000001 这类标签。
  for (const axisOption of [...(Array.isArray(merged.xAxis) ? merged.xAxis : [merged.xAxis]),
                            ...(Array.isArray(merged.yAxis) ? merged.yAxis : [merged.yAxis])]) {
    if (axisOption && typeof axisOption === "object" && (axisOption as { type?: string }).type === "log") {
      const axisRecord = axisOption as { axisLabel?: Record<string, unknown> };
      axisRecord.axisLabel = { ...axisRecord.axisLabel, formatter: logTickLabel };
    }
  }
  return merged;
}

/** 通用历史交互图：支持折线/散点、多坐标轴、对数轴、缩放、图例和 tooltip。 */
export function InteractiveChart({ option, ariaLabel, className }: InteractiveChartProps) {
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.EChartsType | undefined>(undefined);
  const theme = useThemeName();

  useEffect(() => {
    const element = host.current;
    if (!element) return;
    const instance = echarts.init(element, undefined, { renderer: "canvas" });
    chart.current = instance;
    const observer = typeof ResizeObserver === "function" ? new ResizeObserver(() => instance.resize()) : undefined;
    observer?.observe(element);
    return () => {
      observer?.disconnect();
      instance.dispose();
      if (chart.current === instance) chart.current = undefined;
    };
  }, []);

  // 上下堆叠的双面板需要更高画布，否则两个面板会被压扁。
  const gridCount = Array.isArray(option.grid) ? option.grid.length : 1;
  const gridsRef = useRef(gridCount);

  useEffect(() => {
    const instance = chart.current;
    if (!instance) return;
    instance.setOption(themedOption(option), { notMerge: true });
    if (gridsRef.current !== gridCount) {
      gridsRef.current = gridCount;
      instance.resize();
    }
  }, [option, theme, gridCount]);

  return <div ref={host} className={["interactive-chart", className].filter(Boolean).join(" ")}
    style={gridCount > 1 ? { height: 520 } : undefined} role="img" aria-label={ariaLabel} />;
}
