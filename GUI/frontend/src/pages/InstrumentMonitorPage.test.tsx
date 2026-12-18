import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { deviceRows, formatValue, InstrumentMonitorPage, switchState, type MonitorResponse } from "./InstrumentMonitorPage";

const now = Date.now() / 1000;
const stamp = (value: unknown, phase = "run") => ({ value, method: "set_x", timestamp: now - 2, phase });

const response: MonitorResponse = {
  job: { id: "j1", kind: "experiment:mx_standard_rf_phase_sensitivity", status: "running", stage: "scan",
    setup_id: null, started_at: null, finished_at: null },
  phase: "run", final: false, updated_at: now - 1,
  devices: [{
    key: "dg1", known: true, label: "DG4000 RF", model: "DG4000", instrument: "signal_generator",
    device_type: "DG4000Instrument", resource: "USB0::A", device_id: null,
    mappings: [{ key: "Y_magnetic_field", label: "Y方向磁场" }],
    entries: [
      { channel: 2, quantity: "amplitude", set: stamp(0.12), read: { value: 0.1199, method: "get_amplitude", timestamp: now - 1 },
        mappings: [{ key: "Y_magnetic_field", label: "Y方向磁场" }] },
      { channel: 2, quantity: "output", set: stamp(true), read: null, mappings: [{ key: "Y_magnetic_field", label: "Y方向磁场" }] },
      { channel: 1, quantity: "output", set: stamp(false, "shutdown"), read: null, mappings: [] },
    ],
  }, {
    key: "mfli", known: true, label: "MFLI", model: "MFLI", instrument: "lockin_amplifier",
    device_type: "MFLIInstrument", resource: "127.0.0.1", device_id: "dev1", mappings: [],
    entries: [{ channel: null, quantity: "/dev1/demods/0/rate", set: stamp(1000), read: null,
      mappings: [{ key: "lockin_r", label: "锁相 R" }] }],
  }],
  values: [{ key: "k0", value: 52.3, unit: "1/s", label: "K0", timestamp: now - 1 }],
  changes: [{ timestamp: now - 3, device_key: "dg1", device_label: "DG4000 RF", device_type: "DG4000Instrument",
    resource: "USB0::A", device_id: null, channel: 2, quantity: "output", value: true, phase: "run",
    mappings: [{ key: "Y_magnetic_field", label: "Y方向磁场" }] }],
  changes_dropped: 0, journal_dropped: 0, mapping_error: null,
};

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("仪器监控行整理", () => {
  it("按通道合并设置项，开关决定状态，收尾关闭单独标记", () => {
    const rows = deviceRows(response.devices[0]);
    const ch2 = rows.find(row => row.key === "CH2")!;
    expect(ch2).toMatchObject({ label: "Y方向磁场", state: "on" });
    expect(ch2.detail).toBe("amplitude 0.12（读 0.1199）");
    expect(rows.find(row => row.key === "CH1")).toMatchObject({ label: "CH1", state: "shut" });
  });

  it("锁相节点按解调器分行并去掉设备前缀", () => {
    const [row] = deviceRows(response.devices[1]);
    expect(row).toMatchObject({ key: "demods 0", label: "锁相 R", detail: "demods/0/rate 1000", state: "none" });
  });

  it("锁相信号输出（Y 线圈驱动）按 sigouts/<n>/on 的 0/1 判开关，电平进详情", () => {
    const y = [{ key: "Y_magnetic_field", label: "Y方向磁场" }];
    const device = { ...response.devices[1], entries: [
      { channel: null, quantity: "/dev1/sigouts/0/on", set: stamp(1), read: null, mappings: y },
      { channel: null, quantity: "/dev1/sigouts/0/offset", set: stamp(0.2), read: null, mappings: y },
      { channel: null, quantity: "/dev1/demods/0/enable", set: stamp(1), read: null, mappings: [] },
    ] };
    const rows = deviceRows(device);
    expect(rows.find(row => row.key === "sigouts 0")).toMatchObject({ label: "Y方向磁场", state: "on", detail: "sigouts/0/offset 0.2" });
    // 解调器 enable 是数据传输开关，不算输出。
    expect(rows.find(row => row.key === "demods 0")).toMatchObject({ state: "none" });
    expect(switchState("/dev1/sigouts/0/on", 0)).toBe(false);
    expect(switchState("/dev1/demods/0/enable", 1)).toBeUndefined();
  });

  it("格式化数值、布尔与多参数", () => {
    expect(formatValue(0.1 + 0.2)).toBe("0.3");
    expect(formatValue(true)).toBe("开");
    expect(formatValue({ shape: "SIN", frequency: 1000 })).toBe("shape=SIN · frequency=1000");
    expect(formatValue(null)).toBe("—");
  });
});

describe("仪器监控页", () => {
  it("显示运行横幅、打开的输出、上报值与变更记录", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(response),
      { status: 200, headers: { "content-type": "application/json" } })));
    render(<InstrumentMonitorPage />);
    expect(await screen.findByText("运行中 · mx_standard_rf_phase_sensitivity")).toBeTruthy();
    expect(screen.getByText("当前打开的输出")).toBeTruthy();
    expect(screen.getByText("52.3")).toBeTruthy();
    expect(screen.getByText("Y方向磁场 · output → 开")).toBeTruthy();
    expect(screen.getByText("收尾已关")).toBeTruthy();
  });

  it("没有任务时显示空状态", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ...response, job: null, devices: [],
      values: [], changes: [], phase: null, updated_at: null }), { status: 200, headers: { "content-type": "application/json" } })));
    render(<InstrumentMonitorPage />);
    expect(await screen.findByText("暂无记录")).toBeTruthy();
  });
});
