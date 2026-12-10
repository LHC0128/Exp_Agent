import { InteractiveChart, type WorkflowChart } from "./InteractiveChart";

/** 历史摘要 charts 字段：chart_id → 交互图描述。 */
export type HistoryChartMap = Record<string, WorkflowChart>;

/** 交互图静态文件的导出地址；与后端 charts/{chartId}/export 路由契约一致。 */
export function chartExportUrl(experimentId: string, runId: string, chartId: string, format: "png" | "pdf"): string {
  return `/api/experiments/${encodeURIComponent(experimentId)}/runs/${encodeURIComponent(runId)}/charts/${encodeURIComponent(chartId)}/export?format=${format}`;
}

/** 摘要中的交互图各自替换掉的静态 PNG 名；旧路由 artifacts 的键即 results/ 顶层文件名。 */
export function replacedChartImages(charts?: HistoryChartMap | null): Set<string> {
  return new Set(Object.values(charts ?? {}).map(chart => chart.static_name).filter(Boolean));
}

/**
 * 判断结果图是否已被同名交互图替换。
 *
 * 只按完整文件名匹配：旧路由的 artifacts 键是 results/ 顶层文件名，正好等于 static_name；
 * controls/ 等子目录下的同名图是另一幅图，不能被父级交互图连带隐藏。
 */
export function isReplacedChartImage(name: string, replaced: Set<string>): boolean {
  return replaced.has(name);
}

/** 历史详情中的交互图：逐图渲染 ECharts，并在图下方提供 PNG/PDF 导出下载。 */
export function HistoryCharts({ charts, experimentId, runId }: {
  charts?: HistoryChartMap | null;
  experimentId: string;
  runId: string;
}) {
  const entries = Object.entries(charts ?? {});
  if (!entries.length) return null;
  return <>{entries.map(([chartId, chart]) => {
    const title = chart.title || chart.chart_id || chartId;
    const exportId = chart.chart_id || chartId;
    return <figure className="zaw-figure zaw-interactive-figure" key={chartId}>
      <figcaption>{title}</figcaption>
      <InteractiveChart option={chart.option} ariaLabel={title} />
      <div className="zaw-chart-downloads">
        {chart.has_png && <a className="zaw-chart-download" href={chartExportUrl(experimentId, runId, exportId, "png")}
          aria-label={`下载 ${title} PNG`} download>PNG</a>}
        {chart.has_pdf && <a className="zaw-chart-download" href={chartExportUrl(experimentId, runId, exportId, "pdf")}
          aria-label={`下载 ${title} PDF`} download>PDF</a>}
      </div>
    </figure>;
  })}</>;
}
