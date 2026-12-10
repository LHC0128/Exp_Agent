import { HistoryCharts, isReplacedChartImage, replacedChartImages, type HistoryChartMap } from "../HistoryCharts";
import { runStatusLabel } from "./RunHistory";

/** 历史摘要/结果产物：路径 → 下载地址。 */
export type ArtifactMap = Record<string, string>;

/** 结果图定义：`[产物名, 图题]` 或带 alt 覆盖/无图题的对象。 */
export type ResultFigureSpec =
  | readonly [name: string, caption: string]
  | { name: string; caption?: string; alt?: string };

const toFigure = (spec: ResultFigureSpec) => "name" in spec
  ? { name: spec.name, caption: spec.caption, alt: spec.alt ?? spec.caption ?? spec.name }
  : { name: spec[0], caption: spec[1], alt: spec[1] };

/**
 * 历史/最近一次结果的运行信息行。
 *
 * 两种既有版式：`stacked`（运行 ID/时间一行、采集与分析状态一行）与 `inline`（单行）。
 * 状态文案默认走共享 `runStatusLabel`；各页保留自有文案时传 `statusLabel`。
 */
export function RunResultHeader({ runId, timestamp, completionStatus, analysisStatus,
  hasAnalysis = true, strong = false, inline = false, statusLabel = runStatusLabel }: {
  runId: string;
  timestamp?: string;
  completionStatus: string;
  analysisStatus: string;
  /** 页面没有分步分析时隐藏“分析”状态。 */
  hasAnalysis?: boolean;
  /** 运行 ID 加粗，沿用旧页面样式。 */
  strong?: boolean;
  /** 单行版式。 */
  inline?: boolean;
  /** 状态中文映射；默认共享标签。 */
  statusLabel?: (value: string) => string;
}) {
  const title = <>{strong ? <strong>{runId}</strong> : runId}{timestamp ? <> · {timestamp}</> : null}</>;
  const status = <>采集：{statusLabel(completionStatus)}{hasAnalysis && <> · 分析：{statusLabel(analysisStatus)}</>}</>;
  return inline ? <p>{title} · {status}</p> : <><p>{title}</p><p>{status}</p></>;
}

/** 结果图：与各页原有 figure/figcaption/img 结构一致；`caption` 为空时只渲染图片。 */
export function ResultFigure({ src, caption, alt, loading = "lazy" }: {
  src: string;
  caption?: string;
  alt: string;
  loading?: "lazy" | "eager";
}) {
  return <figure className="zaw-figure">
    {caption && <figcaption>{caption}</figcaption>}
    <img src={src} alt={alt} loading={loading} />
  </figure>;
}

/** 过滤出存在、且未被同名交互图替换的结果图。 */
export function availableFigures(artifacts: ArtifactMap, figures: readonly ResultFigureSpec[],
  charts?: HistoryChartMap | null, replaceCharts = true) {
  const replaced = replaceCharts ? replacedChartImages(charts) : new Set<string>();
  return figures.map(toFigure).filter(spec => artifacts[spec.name] && !isReplacedChartImage(spec.name, replaced));
}

/** 按图题表渲染结果图；`eagerFirst` 让第一张图立即加载，其余延迟。 */
export function ResultFigures({ artifacts, figures, charts, replaceCharts = true,
  loading = "lazy", eagerFirst = false }: {
  artifacts: ArtifactMap;
  figures: readonly ResultFigureSpec[];
  charts?: HistoryChartMap | null;
  /** 是否按交互图 static_name 隐藏同名静态图，默认 true。 */
  replaceCharts?: boolean;
  loading?: "lazy" | "eager";
  eagerFirst?: boolean;
}) {
  return <>{availableFigures(artifacts, figures, charts, replaceCharts).map((spec, index) =>
    <ResultFigure key={spec.name} src={artifacts[spec.name]} caption={spec.caption} alt={spec.alt}
      loading={eagerFirst && index === 0 ? "eager" : loading} />)}</>;
}

/**
 * 产物下载链接。
 *
 * 传 `names` 时只按该顺序列出存在的产物；否则按 `artifacts` 顺序全列，可用 `filter` 排除。
 */
export function ArtifactLinks({ artifacts, names, filter }: {
  artifacts: ArtifactMap;
  names?: readonly string[];
  filter?: (name: string, url: string) => boolean;
}) {
  const entries = names
    ? names.filter(name => artifacts[name]).map(name => [name, artifacts[name]] as const)
    : Object.entries(artifacts).filter(([name, url]) => !filter || filter(name, url));
  return <p className="xy-artifact-links">{entries.map(([name, url]) =>
    <a key={name} href={url} download>{name}</a>)}</p>;
}
const IMAGE_ARTIFACT = /\.(png|jpe?g|webp|gif)$/i;
const PDF_ARTIFACT = /\.pdf$/i;
const INTERNAL_CHART_ARTIFACT = /\.chart\.json$/i;
const artifactBasename = (name: string) => name.split(/[\\/]/).pop() ?? name;

/** 默认结果卡片所需的摘要字段；与后端运行摘要结构一致。 */
export type DefaultRunResultSummary = {
  run_id: string;
  timestamp?: string;
  completion_status: string;
  analysis_status: string;
  analysis_error?: string | null;
  artifacts?: ArtifactMap;
  charts?: HistoryChartMap | null;
};

/**
 * 默认“最近一次结果/历史详情”卡片：状态行、错误、交互图、结果图与产物链接。
 *
 * 无自定义结果渲染的页面直接使用；自定义页面可先渲染本组件再追加自己的指标。
 */
export function DefaultRunResult({ summary, hasAnalysis = true, experimentId }: {
  summary: DefaultRunResultSummary;
  hasAnalysis?: boolean;
  experimentId: string;
}) {
  const artifacts = summary.artifacts ?? {};
  const replacedImages = new Set(Object.values(summary.charts ?? {}).map(chart => artifactBasename(chart.static_name)).filter(Boolean));
  const images = Object.entries(artifacts).filter(([name]) => IMAGE_ARTIFACT.test(name) && !replacedImages.has(artifactBasename(name)));
  const files = Object.entries(artifacts).filter(([name]) => !IMAGE_ARTIFACT.test(name) && !INTERNAL_CHART_ARTIFACT.test(name));
  const chartCount = Object.keys(summary.charts ?? {}).length;
  return <div className="zaw-latest">
    <p>{summary.run_id} · {summary.timestamp} · 采集：{runStatusLabel(summary.completion_status)}{hasAnalysis && <> · 分析：{runStatusLabel(summary.analysis_status)}</>}</p>
    {summary.analysis_error && <p role="alert">{summary.analysis_error}</p>}
    {!Object.keys(artifacts).length && !chartCount && <p>本次运行暂无结果文件。</p>}
    <HistoryCharts charts={summary.charts} experimentId={experimentId} runId={summary.run_id} />
    {images.map(([name, url]) =>
      <figure className="zaw-figure" key={name}><figcaption>{name}</figcaption>
        <a href={url} target="_blank" rel="noreferrer"><img src={url} alt={name} loading="lazy" /></a>
      </figure>)}
    {files.length > 0 && <p className="xy-artifact-links">{files.map(([name, url]) => PDF_ARTIFACT.test(name)
      ? <a key={name} href={url} target="_blank" rel="noreferrer">{name}</a>
      : <a key={name} href={url} download>{name}</a>)}</p>}
  </div>;
}
