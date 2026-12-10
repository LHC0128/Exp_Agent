import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { EChartsOption } from "echarts";

import { HistoryCharts, chartExportUrl, isReplacedChartImage, replacedChartImages } from "./HistoryCharts";
import type { WorkflowChart } from "./InteractiveChart";

const echartsInstance = vi.hoisted(() => ({ setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn() }));
vi.mock("echarts/core", () => ({ init: () => echartsInstance, use: vi.fn() }));

afterEach(() => { cleanup(); vi.clearAllMocks(); });

const option = { series: [{ type: "line", data: [[1, 2]] }] } as unknown as EChartsOption;
const chart = (overrides: Partial<WorkflowChart> = {}): WorkflowChart => ({
  chart_id: "line/1", title: "曲线图", option, static_name: "line.png", has_png: true, has_pdf: true, ...overrides,
});

it("逐图渲染交互图，并按 has_png/has_pdf 给出编码后的导出链接", () => {
  render(<HistoryCharts experimentId="noise-spectrum-xy" runId="0920_run"
    charts={{ "line/1": chart(), scatter: chart({ chart_id: "scatter 1", title: "散点图", static_name: "scatter.png", has_png: false }) }} />);
  expect(screen.getByRole("img", { name: "曲线图" })).toBeInTheDocument();
  expect(screen.getByRole("img", { name: "散点图" })).toBeInTheDocument();
  expect(echartsInstance.setOption).toHaveBeenCalledTimes(2);
  const png = screen.getByRole("link", { name: "下载 曲线图 PNG" });
  expect(png).toHaveAttribute("href", "/api/experiments/noise-spectrum-xy/runs/0920_run/charts/line%2F1/export?format=png");
  expect(png).toHaveAttribute("download");
  const pdf = screen.getByRole("link", { name: "下载 曲线图 PDF" });
  expect(pdf).toHaveAttribute("href", "/api/experiments/noise-spectrum-xy/runs/0920_run/charts/line%2F1/export?format=pdf");
  expect(screen.queryByRole("link", { name: "下载 散点图 PNG" })).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "下载 散点图 PDF" })).toHaveAttribute("href",
    "/api/experiments/noise-spectrum-xy/runs/0920_run/charts/scatter%201/export?format=pdf");
});

it("charts 缺失或为空时不渲染任何内容", () => {
  const view = render(<HistoryCharts experimentId="noise-spectrum-xy" runId="run" charts={undefined} />);
  expect(view.container).toBeEmptyDOMElement();
  view.unmount();
  const empty = render(<HistoryCharts experimentId="noise-spectrum-xy" runId="run" charts={{}} />);
  expect(empty.container).toBeEmptyDOMElement();
  expect(echartsInstance.setOption).not.toHaveBeenCalled();
});

it("替换集合按 static_name 全名收集，嵌套目录同名图不隐藏", () => {
  const replaced = replacedChartImages({ phase: chart({ static_name: "phase.png" }) });
  expect([...replaced]).toEqual(["phase.png"]);
  expect(isReplacedChartImage("phase.png", replaced)).toBe(true);
  expect(isReplacedChartImage("controls/v1/phase.png", replaced)).toBe(false);
  expect(isReplacedChartImage("results/phase.png", replaced)).toBe(false);
  expect(replacedChartImages(undefined).size).toBe(0);
  expect(chartExportUrl("a b", "run/1", "chart id", "pdf")).toBe(
    "/api/experiments/a%20b/runs/run%2F1/charts/chart%20id/export?format=pdf");
});
