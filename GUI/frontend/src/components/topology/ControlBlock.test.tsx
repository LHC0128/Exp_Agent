import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useControlTargets } from "../instruments/useControlTargets";
import { ControlBlock } from "./ControlBlock";
import type { Quantity } from "./types";

type Call = { method: string; url: string; body: Record<string, unknown> };
const calls: Call[] = [];
const puts = () => calls.filter(item => item.method === "PUT").map(({ url, body }) => [url.split("/").at(-1), body.settings]);
const json = (body: unknown, status = 200, code = "") => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...code && { "X-Error-Code": code } } });

let snapshot: object;
let busy = false;
let captured: object;
const target = (key: string, kind: string) => ({ mapping_key: key, kind, label: key, description: "", device_id: "dev", device_label: "", model: "", short_resource: "",
  endpoint: null, shared_mapping_keys: [], safety: { min: -1, max: 1 }, read_only: false });
const base = { id: "dev", label: "", resource: "", short_resource: "", options: {} };

/** 一路的控制块；「切走」卸载它，模拟在图上点到别的一路。 */
function Panel({ name }: { name: string }) {
  const controls = useControlTargets();
  const [away, setAway] = useState(false);
  return <><button type="button" onClick={() => setAway(value => !value)}>切走</button>
    {!away && <ControlBlock quantity={{ key: name } as Quantity} controls={controls} running="" restored={false} now={0} />}</>;
}
function open(key: string, kind: string, first: object) {
  snapshot = first;
  vi.stubGlobal("fetch", vi.fn(async (input: string, options: RequestInit = {}) => {
    const url = String(input), method = options.method ?? "GET", body = options.body ? JSON.parse(String(options.body)) : {};
    calls.push({ method, url, body });
    if (url === "/api/control-targets") return json({ device_library_revision: "lib", physical_mapping_revision: "map", targets: [target(key, kind)] });
    if (url.startsWith("/api/jobs/")) return json(captured);
    if (busy) return json({ detail: "其他硬件任务正在运行" }, 409, "hardware_busy");
    if (url.endsWith("/lockin-capture")) return json(captured);
    return json({ target: target(key, kind), snapshot, read_at: "2026-12-19T00:00:00Z" });
  }));
  render(<MemoryRouter><Panel name={key} /></MemoryRouter>);
}
const button = (name: string) => screen.getByRole("button", { name });
const type = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

class Events { static last: Events; onmessage?: (event: { data: string }) => void; constructor() { Events.last = this; } close() {} }
beforeEach(() => { calls.length = 0; busy = false; vi.stubGlobal("EventSource", Events); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("锁相信号输出：选中即读，写正弦走 lockin-output 接口并显示新状态", async () => {
  const output = { ...base, type: "LOCKIN_SIGNAL_OUTPUT", model: "MFLI", mapping_key: "Y_magnetic_field", output_index: 0, enabled: false, offset_v: 0, range_v: 1, autorange: false,
    load: "HiZ", differential: false, add: false, mixers: [{ index: 1, enabled: true, amplitude_peak_v: 0.25, oscillator: 0, frequency_hz: 1234.5 }], amplitude_vpp: 0.5, frequency_hz: 1234.5,
    mod_enabled: null, shared_demods: [0], max_frequency_hz: 500000, safety_keys: [], writable: true };
  open("Y_magnetic_field", "lockin_output", output);
  fireEvent.click(await screen.findByRole("button", { name: "打开输出" }));
  snapshot = { ...output, enabled: true };
  fireEvent.click(button("确认打开"));
  expect(await screen.findByText("输出开着")).toBeInTheDocument();
  expect(calls.at(-1)).toEqual({ method: "PUT", url: "/api/control-targets/Y_magnetic_field/lockin-output", body: {
    device_library_revision: "lib", physical_mapping_revision: "map", settings: { frequency_hz: 1234.5, amplitude_vpp: 0.5, offset_v: 0, output: true } } });
});

describe("激光", () => {
  const LASER = { ...base, type: "DLC_PRO", controller_serial: "DLC-1", system_type: "DLC pro", system_label: "", firmware_version: "3.2", system_health_code: 0, system_health: "Ok",
    interlock_open: false, front_key_locked: false, emission: false, laser_type: "", laser_product_name: "", laser_enabled: true, laser_health_code: 0, laser_health: "Ok", laser_emission: false,
    laser_head_model: "", laser_head_serial: "H-1", current_set_ma: 100, current_actual_ma: 99, current_clip_ma: 150, current_clip_limit_ma: 150, min_current_ma: 0, max_current_ma: 120,
    temperature_set_c: 20, temperature_actual_c: 20, min_temperature_c: 18, max_temperature_c: 25, pzt_voltage_v: 60, pzt_actual_v: 60, min_pzt_voltage_v: 0, max_pzt_voltage_v: 100,
    scan_amplitude_vpp: 10, min_scan_amplitude_vpp: 0, max_scan_amplitude_vpp: 50, scan_frequency_hz: 10, scan_enabled: false, scan_unit: "V", scan_output_channel: 50,
    remote_emission_control_enabled: true, safety_keys: {}, state_known: true };

  it("写明限值；扫描开关和参数一起应用，包络超限不发送", async () => {
    open("probe_laser", "laser", LASER);
    expect(await screen.findByText("EMISSION OFF")).toBeInTheDocument();
    expect(screen.getByText(/电流 0～120 mA/)).toBeInTheDocument();
    type("扫描幅度 (Vpp)", "90");
    fireEvent.click(button("应用参数并回读"));
    expect(screen.getByText("扫描包络 15～105 V 超出 0～100 V。")).toBeInTheDocument();
    expect(puts()).toEqual([]);
    type("扫描幅度 (Vpp)", "20");
    fireEvent.click(screen.getByTitle("扫描启停"));
    fireEvent.click(button("应用参数并回读"));
    await waitFor(() => expect(puts()).toEqual([["laser", { current_set_ma: 100, temperature_set_c: 20, pzt_voltage_v: 60, scan_amplitude_vpp: 20, scan_enabled: true }]]));
  });

  it("开启出光要勾选、输入序列号、再确认一次，缺一步都不发送", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    open("probe_laser", "laser", LASER);
    expect(await screen.findByRole("button", { name: "开启 Emission" })).toBeDisabled();
    fireEvent.click(screen.getByLabelText(/已现场确认/));
    expect(button("开启 Emission")).toBeDisabled();
    type("输入 DLC-1 确认目标控制器", "DLC-1");
    fireEvent.click(button("开启 Emission"));
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(puts()).toEqual([]);
    confirm.mockReturnValue(true);
    fireEvent.click(button("开启 Emission"));
    await waitFor(() => expect(puts()).toEqual([["emission", { enabled: true, safety_acknowledged: true, confirm_emission_enable: true, confirmation_text: "DLC-1" }]]));
  });

  it("远程出光被配置禁止时不能勾选也不能开启", async () => {
    open("probe_laser", "laser", { ...LASER, remote_emission_control_enabled: false });
    expect(await screen.findByLabelText(/已现场确认/)).toBeDisabled();
    expect(screen.getByLabelText("输入 DLC-1 确认目标控制器")).toBeDisabled();
    expect(button("开启 Emission")).toBeDisabled();
  });
});

it("示波器：只发送改过的项，重新读取后显示仪器现在的值", async () => {
  const scope = { ...base, type: "SDS", idn: "", sampling_rate: 1e6, memory_depth: "1M", acquire_type: "NORMal", acquire_type_param: null, timebase_scale: 0.001, timebase_delay: 0,
    channels: [1, 2].map(number => ({ number, label: `CH${number}`, enabled: true, scale: 1, offset: 0, coupling: "DC", impedance: "ONEMeg", probe: 1 })), trigger: { mode: "AUTO", source: "C1", slope: "RISing", level: 0 } };
  open("scope_waveform", "scope", scope);
  await screen.findByLabelText("时基 (s/div)");
  expect(button("应用并回读")).toBeDisabled();
  type("时基 (s/div)", "0.002");
  fireEvent.change(screen.getAllByLabelText("量程 (V/div)")[1], { target: { value: "0.5" } });
  snapshot = { ...scope, timebase_scale: 0.002 };
  fireEvent.click(button("应用并回读"));
  await waitFor(() => expect(puts()).toEqual([["scope", { timebase_scale: 0.002, channels: [{ number: 2, scale: 0.5 }] }]]));
  snapshot = { ...scope, timebase_scale: 0.005 };
  await waitFor(() => expect(button("重新读取")).toBeEnabled());
  fireEvent.click(button("重新读取"));
  await waitFor(() => expect(screen.getByLabelText("时基 (s/div)")).toHaveValue(0.005));
});

describe("锁相解调", () => {
  const DEMOD = { ...base, type: "MFLI", demod_idx: 0, x: 0.1, y: 0, r: 0.1, phase: 0, frequency: 5000, enabled: true, sample_rate: 1000, time_constant: 0.001, order: 4, harmonic: 1, phase_shift: 0,
    oscillator: 0, shared_demodulators: [0], input_select: 0, capabilities: { demodulators: 1, oscillators: 1, voltage_inputs: 1, signal_outputs: 1, aux_outputs: 4, max_frequency_hz: 5e6,
      scope_channels: 1, scope_max_samples: 16384, scope_max_rate: 6e7, options: [] },
    signal_outputs: [{ index: 0, enabled: true, range_v: 1, offset_v: 0, amplitude_index: 1, amplitudes_peak_v: [0, 0.1], mixer_enabled: [false, true], load: "HiZ", differential: false, safety_key: "k", writable: true }], aux_outputs: [] };
  const job = (patch: object) => ({ id: "c1", kind: "lockin-capture", status: "running", stage: "run", message: "正在采集", percent: 10, events: [], created_at: "", ...patch });

  it("采集途中切走再回来、或重新读取被挡住，进度和结果都还在", async () => {
    captured = job({});
    open("lockin_demod0", "hf2", DEMOD);
    expect(await screen.findByText("Signal Output（1 路开着）")).toBeInTheDocument();
    fireEvent.click(button("开始采集"));
    expect(await screen.findByText("正在采集")).toBeInTheDocument();
    expect(button("应用并回读")).toBeDisabled();
    busy = true;
    fireEvent.click(button("重新读取"));
    expect(await screen.findByText("其他硬件任务正在运行")).toBeInTheDocument();
    expect(screen.getByText("正在采集")).toBeInTheDocument();
    fireEvent.click(button("切走"));
    expect(screen.queryByText("正在采集")).not.toBeInTheDocument();
    fireEvent.click(button("切走"));
    expect(screen.getByText("正在采集")).toBeInTheDocument();
    captured = job({ status: "completed", message: "采集完成", result: { run_dir: "D:/data/x" } });
    await act(async () => Events.last.onmessage?.({ data: JSON.stringify({ done: true, status: "completed" }) }));
    expect(await screen.findByText("完整数据已保存：D:/data/x")).toBeInTheDocument();
  });

  it("写入失败后重读又被挡住时，不再显示旧读数", async () => {
    open("lockin_demod0", "hf2", DEMOD);
    await screen.findByLabelText("相移 (deg)");
    type("相移 (deg)", "30");
    const answer = vi.mocked(fetch), normal = answer.getMockImplementation()!;
    answer.mockImplementation(async (url, options: RequestInit = {}) => {
      if (options.method !== "PUT") return normal(url, options);
      busy = true;
      return json({ detail: "仪器操作失败" }, 502);
    });
    fireEvent.click(button("应用并回读"));
    expect(await screen.findByText("其他硬件任务正在运行")).toBeInTheDocument();
    expect(screen.getByText("没写成功。仪器操作失败")).toBeInTheDocument();
    expect(screen.queryByLabelText("相移 (deg)")).not.toBeInTheDocument();
  });
});
