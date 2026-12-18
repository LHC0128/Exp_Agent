import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SetupTopologyPage, splitQuantities, type SetupTopologyReport } from "./SetupTopologyPage";

const DG_CAPS = ["dc", "sine", "burst", "infinite_burst", "arbitrary", "am"];
const wiring = (status: "confirmed" | "unconfirmed" | "mismatch" | "unprofiled", extra = {}) => ({
  status, reason: `${status} 的原因`, port: null, expected: [], path: [], peers: [], coil_sources: [],
  matches_current: null, confirmed_on: status === "confirmed" || status === "mismatch" ? "2026-12-18" : null, ...extra,
});

const report: SetupTopologyReport = {
  setup_id: "default", setup_label: "王湾装置", wiring_revision: "r1", wiring_confirmed_on: "2026-12-18", issues: [],
  capability_labels: { dc: "直流", sine: "正弦", burst: "Burst", infinite_burst: "无限 Burst", arbitrary: "任意波", am: "AM 调制", mfmod: "MF-MOD 调相" },
  quantities: [
    {
      key: "Z_magnetic_field", label: "Z方向磁场", aliases: [], instrument: "signal_generator", device_id: "dg_z",
      device_label: "王湾z", model: "DG4000", endpoint: { kind: "channel", index: 1 }, endpoint_text: "DG4000 dg_z CH1",
      backend: "dg_channel", capabilities: DG_CAPS,
      coils: [{ id: "z14", registered: true, label: "Z 向小线圈（14 匝）", axis: "z", resistance_ohm: 0.47 }], coil_confirmed: true,
      loop: { id: "z-dg", registered: true, label: "Z 通道 DG 直驱", status: "recorded", since: "2026-12-18", note: null,
        series: [{ name: "阻尼电阻", ohm: 10 }, { name: "采样电阻", ohm: 10 }], series_ohm: 20 },
      wiring: wiring("confirmed", {
        port: { device: "王湾z", port: "ch1 / CH1 Output" },
        path: [{ device: "阻尼电阻", port: "A" }, { device: "阻尼电阻", port: "B" }, { device: "Z 方向线圈", port: "端 1" }],
      }),
    },
    {
      key: "Y_magnetic_field", label: "Y方向磁场", aliases: ["rf_coil"], instrument: "signal_generator", device_id: "dg_xy",
      device_label: "王湾xy", model: "DG4000", endpoint: { kind: "channel", index: 2 }, endpoint_text: "DG4000 dg_xy CH2",
      backend: "dg_channel", capabilities: DG_CAPS,
      coils: [{ id: "hh-y", registered: true, label: "亥姆霍兹线圈 y", axis: "y", resistance_ohm: null }], coil_confirmed: false,
      loop: { id: "y-dg", registered: true, label: "Y 通道 DG 驱动", status: "recalled", since: null, note: null,
        series: [{ name: "串联电阻", ohm: null }], series_ohm: null },
      wiring: wiring("mismatch", { port: { device: "王湾xy", port: "ch2 / CH2 Output" }, reason: "线圈接在 MFLI 锁相放大器 / Signal Output / V" }),
    },
    {
      key: "lockin_demod0", label: "锁相解调", aliases: [], instrument: "lockin_amplifier", device_id: "mfli",
      device_label: "MFLI", model: "MFLI", endpoint: { kind: "demod", index: 0 }, endpoint_text: "MFLI mfli Demod 1（demod/0）",
      backend: null, capabilities: null, coils: [], coil_confirmed: null, loop: null, wiring: wiring("unprofiled"),
    },
  ],
  experiments: [
    { id: "coil-constant-calibration", title: "线圈常数标定", runnable: false, keys: ["Y_magnetic_field"],
      errors: ["Y_magnetic_field 接线与映射不一致：线圈接在 MFLI 锁相放大器；改法：按映射改接线后更新 current"],
      warnings: [], drives: [{ key: "Y_magnetic_field", needs: ["sine"], have: DG_CAPS, missing: [] }] },
    { id: "rf-sensitivity-aw", title: "RF 灵敏度", runnable: true, keys: ["X_magnetic_field"], errors: [],
      warnings: ["当前接线未确认"], drives: [] },
  ],
};

function mockFetch(body: unknown, status = 200) {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const renderPage = () => render(<MemoryRouter><SetupTopologyPage /></MemoryRouter>);
const row = (key: string) => document.querySelector<HTMLElement>(`[data-key="${key}"]`)!;

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("装置拓扑页", () => {
  it("每个物理量一行：驱动端口、线圈与回路、能力徽标、接线核对", async () => {
    const fetchMock = mockFetch(report);
    renderPage();
    await screen.findByRole("heading", { name: "装置拓扑" });
    await screen.findByText("王湾装置");
    expect(fetchMock).toHaveBeenCalledWith("/api/setup-topology", expect.anything());
    expect(screen.getByText("当前接线 2026-12-18 对照背板确认")).toBeInTheDocument();

    const drives = screen.getByRole("region", { name: "磁场与驱动" });
    expect(within(drives).getAllByRole("row")).toHaveLength(3);
    const z = within(row("Z_magnetic_field"));
    expect(z.getByText("DG4000 dg_z CH1")).toBeInTheDocument();
    expect(z.getByText("Z 向小线圈（14 匝）")).toBeInTheDocument();
    expect(z.getByText(/阻尼电阻 10 Ω \+ 采样电阻 10 Ω，合计 20 Ω/)).toBeInTheDocument();
    expect(z.getByLabelText("Z_magnetic_field 接线通路")).toHaveTextContent(
      "王湾z / ch1 / CH1 Output → 阻尼电阻 / A → 阻尼电阻 / B → Z 方向线圈 / 端 1");
    expect(z.getByText("已确认")).toBeInTheDocument();
    expect(z.getByText("无限 Burst")).toBeInTheDocument();
    expect(z.queryByText("confirmed 的原因")).not.toBeInTheDocument();

    const y = within(row("Y_magnetic_field"));
    expect(y.getByText("与映射不一致")).toBeInTheDocument();
    expect(y.getByText("线圈接在 MFLI 锁相放大器 / Signal Output / V")).toBeInTheDocument();
    expect(y.getByText("别名 rf_coil")).toBeInTheDocument();
    expect(y.getByText(/串联电阻 阻值未登记/)).toBeInTheDocument();
    expect(y.getByText("线圈归属为回忆记录，待复核")).toBeInTheDocument();

    const others = screen.getByRole("region", { name: "其他物理量" });
    expect(within(row("lockin_demod0")).getByText("无法核对")).toBeInTheDocument();
    expect(within(others).getByText("unprofiled 的原因")).toBeInTheDocument();
  });

  it("实验默认只列不能运行的，切换后看全部", async () => {
    mockFetch(report);
    renderPage();
    const section = await screen.findByRole("region", { name: "实验可运行性" });
    expect(within(section).getByRole("link", { name: "线圈常数标定" })).toHaveAttribute("href", "/experiments/coil-constant-calibration");
    expect(within(section).getByText(/改法：按映射改接线/)).toBeInTheDocument();
    expect(within(section).queryByText("RF 灵敏度")).not.toBeInTheDocument();
    expect(screen.getByText("实验能运行 1/2")).toBeInTheDocument();
    fireEvent.click(within(section).getByRole("button", { name: "全部 2" }));
    expect(within(section).getByRole("link", { name: "RF 灵敏度" })).toBeInTheDocument();
    expect(within(section).getByText("1 条提示")).toBeInTheDocument();
  });

  it("读取失败显示原因", async () => {
    mockFetch({ detail: "设备映射或设备库无法解析：坏了" }, 500);
    renderPage();
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("装置拓扑读取失败：设备映射或设备库无法解析：坏了"));
  });

  it("标了线圈或声明了驱动能力的键归入磁场与驱动", () => {
    const { drives, others } = splitQuantities(report.quantities ?? []);
    expect(drives.map(item => item.key)).toEqual(["Z_magnetic_field", "Y_magnetic_field"]);
    expect(others.map(item => item.key)).toEqual(["lockin_demod0"]);
  });
});
