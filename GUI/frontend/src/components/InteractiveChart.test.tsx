import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { EChartsOption } from "echarts";
import { DataZoomComponent, GridComponent, LegendComponent, TitleComponent, TooltipComponent, VisualMapComponent } from "echarts/components";
import { LineChart, LinesChart, ScatterChart } from "echarts/charts";

import { InteractiveChart } from "./InteractiveChart";

const chart = vi.hoisted(() => ({ setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn() }));
const use = vi.hoisted(() => vi.fn());
const observer = vi.hoisted(() => ({
  callback: undefined as ResizeObserverCallback | undefined,
  observe: vi.fn(),
  disconnect: vi.fn(),
}));

vi.mock("echarts/core", () => ({ init: () => chart, use }));

beforeEach(() => {
  chart.setOption.mockClear();
  chart.resize.mockClear();
  chart.dispose.mockClear();
  observer.observe.mockClear();
  observer.disconnect.mockClear();
  observer.callback = undefined;
  vi.stubGlobal("ResizeObserver", class {
    constructor(callback: ResizeObserverCallback) { observer.callback = callback; }
    observe = observer.observe;
    disconnect = observer.disconnect;
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const option: EChartsOption = {
  title: { text: "<img src=x onerror=alert(1)>" },
  legend: { data: ["幅值", "相位"] },
  tooltip: { trigger: "axis" },
  grid: [{ left: 50 }, { right: 50 }],
  xAxis: [{ type: "value" }, { type: "category", data: ["a", "b"] }],
  yAxis: [{ type: "log", logBase: 10 }, { type: "value" }],
  dataZoom: [{ type: "inside", xAxisIndex: [0, 1] }],
  series: [
    { name: "幅值", type: "line", data: [[1, 2], [2, 3]] },
    { name: "相位", type: "scatter", data: [[1, 3], [2, 4]] },
  ],
};

describe("InteractiveChart", () => {
  it("注册折线/散点与交互组件，并保留多坐标轴、对数轴和缩放配置", () => {
    render(<InteractiveChart option={option} ariaLabel="历史交互图" />);
    expect(use.mock.calls[0][0]).toEqual(expect.arrayContaining([
      LineChart, LinesChart, ScatterChart, GridComponent, TooltipComponent, DataZoomComponent, LegendComponent, TitleComponent,
    ]));
    const applied = chart.setOption.mock.lastCall?.[0];
    expect(applied.grid).toHaveLength(2);
    expect(applied.xAxis[0]).toMatchObject({ type: "value" });
    expect(applied.yAxis[0]).toMatchObject({ type: "log", logBase: 10 });
    expect(applied.dataZoom[0]).toMatchObject({ type: "inside", xAxisIndex: [0, 1] });
    expect(applied.legend.data).toEqual(["幅值", "相位"]);
    expect(applied.tooltip.trigger).toBe("axis");
    expect(applied.series).toEqual(option.series);
    expect(chart.setOption.mock.lastCall?.[1]).toEqual({ notMerge: true });
  });

  it("双面板使用更高画布，单面板保持默认高度", () => {
    const { container, rerender } = render(<InteractiveChart option={option} ariaLabel="双面板" />);
    const host = container.querySelector<HTMLElement>(".interactive-chart");
    expect(host?.style.height).toBe("760px");

    rerender(<InteractiveChart option={{ series: [{ type: "line", data: [[1, 2]] }] }} ariaLabel="单面板" />);
    expect(container.querySelector<HTMLElement>(".interactive-chart")?.style.height).toBe("");
  });

  it("注册并保留散点颜色映射 visualMap 的 dimension=2 配置", () => {
    const coloredOption: EChartsOption = {
      visualMap: { dimension: 2, min: 0, max: 360, inRange: { color: ["#1f4fb0", "#d9730d"] } },
      series: [{ type: "scatter", data: [[1, 2, 0], [2, 3, 360]] }],
    };
    render(<InteractiveChart option={coloredOption} ariaLabel="相位散点图" />);
    expect(use.mock.calls[0][0]).toEqual(expect.arrayContaining([VisualMapComponent]));
    const applied = chart.setOption.mock.lastCall?.[0];
    expect(applied.visualMap).toMatchObject({ dimension: 2, min: 0, max: 360 });
    expect(applied.series).toEqual(coloredOption.series);
  });

  it("注册并保留 lines 误差线系列配置", () => {
    const linesOption: EChartsOption = {
      series: [{
        name: "误差线", type: "lines", coordinateSystem: "cartesian2d",
        data: [{ coords: [[1, 2], [2, 3]] }, { coords: [[2, 3], [3, 4]] }],
      }],
    };
    render(<InteractiveChart option={linesOption} ariaLabel="误差线图" />);
    expect(use.mock.calls[0][0]).toEqual(expect.arrayContaining([LinesChart]));
    const applied = chart.setOption.mock.lastCall?.[0];
    expect(applied.series).toEqual(linesOption.series);
  });

  it("option 只进入 canvas 配置，不把标题或富文本注入 DOM", () => {
    const { container } = render(<InteractiveChart option={option} ariaLabel="历史交互图" />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.innerHTML).not.toContain("onerror");
    expect(chart.setOption.mock.lastCall?.[0].title.text).toBe("<img src=x onerror=alert(1)>");
  });

  it("响应容器尺寸变化，更新 option，并在卸载时断开观察与销毁实例", () => {
    const { rerender, unmount } = render(<InteractiveChart option={option} ariaLabel="历史交互图" />);
    expect(observer.observe).toHaveBeenCalledTimes(1);
    act(() => observer.callback?.([], {} as ResizeObserver));
    expect(chart.resize).toHaveBeenCalledTimes(1);
    rerender(<InteractiveChart option={{ grid: [{}, {}], series: [] }} ariaLabel="历史交互图" />);
    expect(chart.setOption.mock.lastCall?.[0].series).toEqual([]);
    unmount();
    expect(observer.disconnect).toHaveBeenCalledTimes(1);
    expect(chart.dispose).toHaveBeenCalledTimes(1);
  });
});
