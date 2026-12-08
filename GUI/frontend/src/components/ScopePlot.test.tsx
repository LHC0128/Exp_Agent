import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MarkAreaComponent, MarkLineComponent } from "echarts/components";
import { ScopePlot, type ScopeTrace } from "./ScopePlot";

const chart = vi.hoisted(() => ({ setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn() }));
const use = vi.hoisted(() => vi.fn());
vi.mock("echarts/core", () => ({ init: () => chart, use }));
beforeEach(() => {
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  chart.setOption.mockClear();
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("示波器量程标记", () => {
  const traces = [{ id: "capture", color: "#147d74", x: [0, 1, 2], y: [-2, 0, 3],
    rangeMin: -1, rangeMax: 1, overrange: true }];
  it("注册标记组件并使用有限坐标高亮超量程区域", () => {
    render(<ScopePlot traces={traces} mode="time" reset={0} />);
    expect(use.mock.calls[0][0]).toEqual(expect.arrayContaining([MarkLineComponent, MarkAreaComponent]));
    const option = chart.setOption.mock.lastCall?.[0];
    expect(option.series[0].markLine.data).toEqual([{ name: "Range min", yAxis: -1 }, { name: "Range max", yAxis: 1 }]);
    expect(option.series[0].markArea.data).toEqual([
      [{ name: "OVERRANGE", yAxis: -2 }, { yAxis: -1 }],
      [{ name: "OVERRANGE", yAxis: 1 }, { yAxis: 3 }],
    ]);
    expect(option.yAxis.min({ min: 0 })).toBe(-1);
    expect(option.yAxis.max({ max: 0 })).toBe(1);
  });
  it("切换频域清除标记，旧数据没有量程线", () => {
    const { rerender } = render(<ScopePlot traces={traces} mode="time" reset={0} />);
    rerender(<ScopePlot traces={traces} mode="frequency" reset={0} />);
    let option = chart.setOption.mock.lastCall?.[0];
    expect(option.series[0].markLine).toBeUndefined();
    expect(option.series[0].markArea).toBeUndefined();
    expect(chart.setOption.mock.lastCall?.[1]).toEqual({ notMerge: true });
    rerender(<ScopePlot traces={[{ id: "old", color: "#147d74", x: [0, 1], y: [0, 1] }]} mode="time" reset={0} />);
    option = chart.setOption.mock.lastCall?.[0];
    expect(option.series[0].markLine).toBeUndefined();
    expect(option.yAxis.min).toBeUndefined();
  });
});

describe("示波器图跟随界面主题", () => {
  const root = document.documentElement;
  const style = document.createElement("style");
  style.textContent = `
    :root { --series-1: #111111; --series-2: #222222; --border: #e0e0e0; --muted: #555555; }
    :root[data-theme="dark"] { --series-1: #aaaaaa; --series-2: #bbbbbb; --border: #303030; --muted: #999999; }
  `;
  const traces: ScopeTrace[] = [
    { id: "a", x: [0, 1], y: [0, 1] },
    { id: "b", x: [0, 1], y: [1, 0] },
    { id: "user", color: "#ff0000", x: [0, 1], y: [0, 0] },
  ];
  const lastOption = () => chart.setOption.mock.lastCall?.[0];
  beforeEach(() => { document.head.appendChild(style); root.dataset.theme = "light"; });
  afterEach(() => { style.remove(); delete root.dataset.theme; });

  it("未指定颜色的曲线取主题默认色，用户颜色保持不变", () => {
    render(<ScopePlot traces={traces} mode="time" reset={0} />);
    const series = lastOption().series;
    expect(series.map((s: { lineStyle: { color: string } }) => s.lineStyle.color)).toEqual(["#111111", "#222222", "#ff0000"]);
    expect(lastOption().yAxis.splitLine.lineStyle.color).toBe("#e0e0e0");
    expect(series[0].lineStyle.shadowBlur).toBeUndefined();
  });

  it("切换到暗色后重绘，网格与默认曲线换色并加辉光", async () => {
    render(<ScopePlot traces={traces} mode="time" reset={0} />);
    await act(async () => { root.dataset.theme = "dark"; await Promise.resolve(); });
    const option = lastOption();
    expect(option.series[0].lineStyle.color).toBe("#aaaaaa");
    expect(option.series[2].lineStyle.color).toBe("#ff0000");
    expect(option.series[0].lineStyle.shadowBlur).toBe(6);
    expect(option.yAxis.splitLine.lineStyle.color).toBe("#303030");
    expect(option.xAxis.axisLabel.color).toBe("#999999");
  });

  it("点数过多时暗色也不加辉光", () => {
    const many = Array.from({ length: 20001 }, (_, i) => i);
    root.dataset.theme = "dark";
    render(<ScopePlot traces={[{ id: "long", x: many, y: many }]} mode="time" reset={0} />);
    expect(lastOption().series[0].lineStyle.shadowBlur).toBeUndefined();
  });
});
