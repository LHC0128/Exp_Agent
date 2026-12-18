import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../../api";
import { InstrumentsPage } from "../../pages/InstrumentsPage";
import type { ControlTarget, LockinOutputSnapshot } from "../../types/api";

vi.mock("../../api", () => ({ api: vi.fn() }));
vi.mock("../JobActivity", () => ({ useJobActivity: () => ({ hardwareBusy: false, activeJobs: [] }) }));
const mockApi = vi.mocked(api);

const target: ControlTarget = {
  mapping_key: "Y_magnetic_field", label: "Y方向磁场", description: "", kind: "lockin_output",
  device_id: "mfli_dev30661", device_label: "MFLI", model: "MFLI", short_resource: "dev32501",
  endpoint: { kind: "signal_output", index: 0 }, shared_mapping_keys: [],
  safety: { min: -1, max: 1, description: "取 Y_magnetic_field、mfli_dev30661_signal_output_0 的交集" }, read_only: false,
};
const snapshot = (patch: Partial<LockinOutputSnapshot> = {}): LockinOutputSnapshot => ({
  type: "LOCKIN_SIGNAL_OUTPUT", id: "mfli_dev30661", label: "MFLI", resource: "", short_resource: "dev32501",
  options: {}, model: "MFLI", mapping_key: "Y_magnetic_field", output_index: 0, enabled: false, offset_v: 0,
  range_v: 1, autorange: false, load: "HiZ", differential: false, add: false,
  mixers: [{ index: 1, enabled: true, amplitude_peak_v: 0.25, oscillator: 0, frequency_hz: 1234.5 }],
  amplitude_vpp: 0.5, frequency_hz: 1234.5, mod_enabled: null,
  safety_keys: ["Y_magnetic_field", "mfli_dev30661_signal_output_0"], writable: true, ...patch,
});

beforeEach(() => {
  mockApi.mockReset();
  mockApi.mockImplementation(async (url, options) => {
    if (url === "/api/control-targets") {
      return { device_library_revision: "lib", physical_mapping_revision: "map", targets: [target] } as never;
    }
    if (url === "/api/control-targets/Y_magnetic_field/refresh") {
      return { target, snapshot: snapshot(), read_at: "2026-12-18T00:00:00Z" } as never;
    }
    if (url === "/api/control-targets/Y_magnetic_field/lockin-output" && options?.method === "PUT") {
      const { settings } = JSON.parse(String(options.body));
      const enabled = settings.offset_v !== undefined && settings.offset_v !== 0;
      return { target, snapshot: snapshot({ enabled, offset_v: settings.offset_v ?? 0, mixers: [], amplitude_vpp: 0, frequency_hz: null }),
        read_at: "2026-12-18T00:00:01Z" } as never;
    }
    throw new Error(`未预期的接口: ${url}`);
  });
});
afterEach(cleanup);

describe("设备控制页的锁相信号输出卡片", () => {
  it("显示 Signal Output 端点，回读幅度频率，写直流偏置走 lockin-output 接口", async () => {
    render(<MemoryRouter initialEntries={["/instruments?view=control"]}><InstrumentsPage /></MemoryRouter>);
    expect(await screen.findByText("MFLI · Signal Output 1")).toBeInTheDocument();
    expect(screen.getByText("-1 ～ 1 V")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "读取" }));
    expect(await screen.findByText(/正弦 0\.5 Vpp · 1234\.5 Hz/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "关闭输出" })).toBeDisabled();

    fireEvent.change(screen.getByLabelText("直流偏置 (V)"), { target: { value: "0.3" } });
    fireEvent.click(screen.getByRole("button", { name: "应用直流并开启输出" }));
    await waitFor(() => expect(screen.getByText(/输出 开 · 偏置 0\.3 V/)).toBeInTheDocument());
    const [, options] = mockApi.mock.calls.find(([url]) => String(url).endsWith("/lockin-output"))!;
    expect(JSON.parse(String(options?.body))).toEqual({
      device_library_revision: "lib", physical_mapping_revision: "map", settings: { offset_v: 0.3 },
    });

    fireEvent.click(screen.getByRole("button", { name: "关闭输出" }));
    await waitFor(() => expect(screen.getByText(/输出 关/)).toBeInTheDocument());
    const last = mockApi.mock.calls.filter(([url]) => String(url).endsWith("/lockin-output")).at(-1)!;
    expect(JSON.parse(String(last[1]?.body)).settings).toEqual({ output: false });
  });

  it("限值未登记时只读并说明缺失的键", async () => {
    mockApi.mockImplementation(async (url) => {
      if (url === "/api/control-targets") {
        return { device_library_revision: "lib", physical_mapping_revision: "map",
          targets: [{ ...target, safety: { description: "未登记" } }] } as never;
      }
      return { target, snapshot: snapshot({ writable: false }), read_at: "2026-12-18T00:00:00Z" } as never;
    });
    render(<MemoryRouter initialEntries={["/instruments?view=control"]}><InstrumentsPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "读取" }));
    expect(await screen.findByText(/只读：安全限值未登记完整/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "归零并关闭输出" })).toBeDisabled();
    expect(screen.getByLabelText("直流偏置 (V)")).toBeDisabled();
  });
});
