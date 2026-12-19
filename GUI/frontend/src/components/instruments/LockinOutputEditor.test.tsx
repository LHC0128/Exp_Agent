import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../../api";
import { InstrumentsPage } from "../../pages/InstrumentsPage";
import type { ControlTarget, LockinOutputSnapshot } from "../../types/api";
import { LockinOutputEditor } from "./LockinOutputEditor";

vi.mock("../../api", () => ({ api: vi.fn() }));
vi.mock("../JobActivity", () => ({ useJobActivity: () => ({ hardwareBusy: false, activeJobs: [] }) }));
const mockApi = vi.mocked(api);

const target: ControlTarget = {
  mapping_key: "Y_magnetic_field", label: "Y方向磁场", description: "", kind: "lockin_output",
  device_id: "mfli_dev30661", device_label: "MFLI", model: "MFLI", short_resource: "dev32501",
  endpoint: { kind: "signal_output", index: 0 }, shared_mapping_keys: [],
  safety: { min: -1, max: 1, description: "取 Y_magnetic_field、mfli_dev30661_signal_output_0 的交集" }, read_only: false,
};
/** 缺省：输出关着，正弦 0.5 Vpp、1234.5 Hz，与读出 Demod 1 共用振荡器。 */
const snapshot = (patch: Partial<LockinOutputSnapshot> = {}): LockinOutputSnapshot => ({
  type: "LOCKIN_SIGNAL_OUTPUT", id: "mfli_dev30661", label: "MFLI", resource: "", short_resource: "dev32501",
  options: {}, model: "MFLI", mapping_key: "Y_magnetic_field", output_index: 0, enabled: false, offset_v: 0,
  range_v: 1, autorange: false, load: "HiZ", differential: false, add: false,
  mixers: [{ index: 1, enabled: true, amplitude_peak_v: 0.25, oscillator: 0, frequency_hz: 1234.5 }],
  amplitude_vpp: 0.5, frequency_hz: 1234.5, mod_enabled: null, shared_demods: [0], max_frequency_hz: 500000,
  safety_keys: ["Y_magnetic_field", "mfli_dev30661_signal_output_0"], writable: true, ...patch,
});
/** 没有正弦分量，只剩偏置；振荡器仍在 1234.5 Hz。 */
const noSine = (patch: Partial<LockinOutputSnapshot> = {}) => snapshot({
  mixers: [{ index: 1, enabled: false, amplitude_peak_v: 0, oscillator: 0, frequency_hz: 1234.5 }],
  amplitude_vpp: 0, frequency_hz: null, ...patch,
});

const onSaved = vi.fn();
const onError = vi.fn();
const route = { mappingKey: "Y_magnetic_field", deviceLibraryRevision: "lib", physicalMappingRevision: "map" };
const show = (value: LockinOutputSnapshot) =>
  render(<LockinOutputEditor snapshot={value} route={route} limitText="-1 ～ 1 V" onSaved={onSaved} onError={onError} />);
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const button = (name: string) => screen.getByRole("button", { name });
const mode = (name: string) => screen.getByRole("radio", { name });
const sent = () => mockApi.mock.calls.map(([, options]) => JSON.parse(String(options?.body)).settings);

beforeEach(() => {
  mockApi.mockReset(); onSaved.mockReset(); onError.mockReset();
  mockApi.mockResolvedValue({ target, snapshot: snapshot(), read_at: "2026-12-19T00:00:00Z" } as never);
});
afterEach(cleanup);

describe("锁相信号输出面板：初始显示", () => {
  it("有正在用的正弦分量时按正弦显示，数值取回读", () => {
    show(snapshot({ offset_v: 0.1 }));
    expect(mode("正弦")).toBeChecked();
    expect(screen.getByLabelText("频率")).toHaveValue("1234.5");
    expect(screen.getByLabelText("幅度")).toHaveValue("0.5");
    expect(screen.getByLabelText("偏置")).toHaveValue("0.1");
    expect(screen.getByText("与仪器一致")).toBeInTheDocument();
    expect(screen.getByText(/限值 -1 ～ 1 V/)).toBeInTheDocument();
    expect(button("应用并回读")).toBeDisabled();
    expect(button("撤销")).toBeDisabled();
  });

  it("没有正弦分量时，偏置非 0 按直流，偏置为 0 按正弦并取混频分量的振荡器频率", () => {
    const { unmount } = show(noSine({ offset_v: 0.3, enabled: true }));
    expect(mode("直流")).toBeChecked();
    expect(screen.getByLabelText("电平")).toHaveValue("0.3");
    expect(screen.queryByLabelText("频率")).not.toBeInTheDocument();
    unmount();

    show(noSine());
    expect(mode("正弦")).toBeChecked();
    expect(screen.getByLabelText("频率")).toHaveValue("1234.5");
    expect(screen.getByText("幅度要大于 0。")).toBeInTheDocument();
    expect(button("打开输出")).toBeDisabled();
  });

  it("回读资料收在默认折叠的明细里", () => {
    show(snapshot());
    const details = screen.getByText("回读明细").closest("details")!;
    expect(details.open).toBe(false);
    expect(within(details).getByText(/量程 1 V · 负载 HiZ · 单端/)).toBeInTheDocument();
    expect(within(details).getByText(/混频分量 2 开 · 0\.5 Vpp · 振荡器 1（1\.2345 kHz）/)).toBeInTheDocument();
  });
});

describe("锁相信号输出面板：正弦", () => {
  it.each([true, false])("应用并回读不带开关，由后端保持现状（输出 %s）", async enabled => {
    show(snapshot({ enabled }));
    type("频率", "6000"); type("幅度", "0.2"); type("偏置", "0.1");
    expect(screen.getByRole("status")).toHaveTextContent("未应用：频率 1.2345 → 6 kHz；幅度 0.5 → 0.2 Vpp；偏置 0 → 0.1 V");
    expect(Boolean(screen.queryByText(/短暂关断/))).toBe(enabled);
    fireEvent.click(button("应用并回读"));
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
    expect(sent()).toEqual([{ frequency_hz: 6000, amplitude_vpp: 0.2, offset_v: 0.1 }]);
  });

  it("打开输出写明数值并再确认，发当前表单的数值", async () => {
    show(snapshot());
    type("频率", "5000"); type("幅度", "0.2"); type("偏置", "0.1");
    fireEvent.click(button("打开输出"));
    expect(screen.getByText("将以 5 kHz · 0.2 Vpp · 偏置 0.1 V 打开输出")).toBeInTheDocument();
    expect(mockApi).not.toHaveBeenCalled();
    fireEvent.click(button("确认打开"));
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
    expect(sent()).toEqual([{ frequency_hz: 5000, amplitude_vpp: 0.2, offset_v: 0.1, output: true }]);
  });

  it("关闭输出点一下就写入，只发 output: false", async () => {
    show(snapshot({ enabled: true }));
    type("幅度", "0.2");
    fireEvent.click(button("关闭输出"));
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
    expect(sent()).toEqual([{ output: false }]);
  });

  it.each([
    ["频率", "", "频率要大于 0。"], ["频率", "0", "频率要大于 0。"], ["频率", "500001", "频率最高 500 kHz。"],
    ["幅度", "", "幅度要大于 0。"], ["幅度", "-0.1", "幅度要大于 0。"], ["偏置", "", "偏置要填数值。"],
  ])("%s 填「%s」时不能应用也不能打开", (label, value, reason) => {
    show(snapshot());
    type(label, value);
    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(button("应用并回读")).toBeDisabled();
    expect(button("打开输出")).toBeDisabled();
    fireEvent.click(button("撤销"));
    expect(screen.getByText("与仪器一致")).toBeInTheDocument();
    expect(button("打开输出")).toBeEnabled();
  });

  it("读出与输出共用振荡器时说明会一起改参考频率", () => {
    const { unmount } = show(snapshot({ shared_demods: [0, 2] }));
    expect(screen.getByText(/改频率会同时改锁相读出（Demod 1、Demod 3）的参考频率/)).toBeInTheDocument();
    unmount();
    show(snapshot({ shared_demods: [] }));
    expect(screen.queryByText(/参考频率/)).not.toBeInTheDocument();
  });

  it("写入失败交给外层显示，面板保留输入", async () => {
    mockApi.mockRejectedValue(new Error("Y_magnetic_field=1.5 超出安全范围"));
    show(snapshot({ enabled: true }));
    type("幅度", "3");
    fireEvent.click(button("应用并回读"));
    await waitFor(() => expect(onError).toHaveBeenCalledOnce());
    expect(screen.getByLabelText("幅度")).toHaveValue("3");
  });
});

describe("锁相信号输出面板：直流", () => {
  it("输出开着时应用直流只发电平", async () => {
    show(noSine({ enabled: true, offset_v: 0.3 }));
    type("电平", "0.5");
    expect(screen.getByRole("status")).toHaveTextContent("未应用：电平 0.3 → 0.5 V");
    fireEvent.click(button("应用并回读"));
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
    expect(sent()).toEqual([{ offset_v: 0.5 }]);
  });

  it("从正弦换到直流时列出波形改动，只发直流电平", async () => {
    show(snapshot({ enabled: true, offset_v: 0.1 }));
    fireEvent.click(mode("直流"));
    expect(screen.getByRole("status")).toHaveTextContent("未应用：波形 正弦 → 直流");
    fireEvent.click(button("应用并回读"));
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
    expect(sent()).toEqual([{ offset_v: 0.1 }]);
  });

  it("输出关着时不能单独应用，打开时一并写入", async () => {
    show(noSine({ offset_v: 0.3 }));
    type("电平", "0.5");
    expect(screen.getByText("输出关着，打开时一并写入。")).toBeInTheDocument();
    expect(button("应用并回读")).toBeDisabled();
    fireEvent.click(button("打开输出"));
    expect(screen.getByText("将以 直流 0.5 V 打开输出")).toBeInTheDocument();
    fireEvent.click(button("确认打开"));
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
    expect(sent()).toEqual([{ offset_v: 0.5, output: true }]);
  });

  it("输出开着时电平改成 0，提示用关闭输出且不发请求", () => {
    show(noSine({ enabled: true, offset_v: 0.3 }));
    type("电平", "0");
    expect(screen.getByText("要输出 0 V，请用「关闭输出」。")).toBeInTheDocument();
    expect(button("应用并回读")).toBeDisabled();
    fireEvent.click(button("应用并回读"));
    expect(mockApi).not.toHaveBeenCalled();
  });
});

describe("锁相信号输出面板：只读与回读刷新", () => {
  it("限值未登记时只能关输出，并说明缺失的键", () => {
    show(snapshot({ writable: false, enabled: true }));
    expect(screen.getByText(/只读：安全限值未登记完整（Y_magnetic_field、mfli_dev30661_signal_output_0）/)).toBeInTheDocument();
    for (const label of ["频率", "幅度", "偏置"]) expect(screen.getByLabelText(label)).toBeDisabled();
    for (const name of ["撤销", "应用并回读"]) expect(button(name)).toBeDisabled();
    expect(button("关闭输出")).toBeEnabled();
    expect(mode("直流")).toBeDisabled();
  });

  it("HF2 信号输出只读", () => {
    const { unmount } = show(snapshot({ model: "HF2", writable: false, autorange: null, enabled: true }));
    expect(button("关闭输出")).toBeDisabled();
    unmount();
    show(snapshot({ model: "HF2", writable: false, autorange: null }));
    expect(screen.getByText(/只读：驱动层只支持 MFLI 信号输出/)).toBeInTheDocument();
    expect(button("打开输出")).toBeDisabled();
  });

  it("新的回读到来时表单跟着更新", () => {
    const { rerender } = show(snapshot());
    type("幅度", "0.2");
    rerender(<LockinOutputEditor snapshot={noSine({ enabled: true, offset_v: 0.3 })} route={route} onSaved={onSaved} onError={onError} />);
    expect(mode("直流")).toBeChecked();
    expect(screen.getByLabelText("电平")).toHaveValue("0.3");
    expect(screen.getByText("与仪器一致")).toBeInTheDocument();
  });

  it("在设备控制页里读取后写正弦，走 lockin-output 接口并刷新卡片", async () => {
    mockApi.mockImplementation(async (url, options) => {
      if (url === "/api/control-targets") {
        return { device_library_revision: "lib", physical_mapping_revision: "map", targets: [target] } as never;
      }
      if (url === "/api/control-targets/Y_magnetic_field/refresh") {
        return { target, snapshot: snapshot(), read_at: "2026-12-18T00:00:00Z" } as never;
      }
      if (url === "/api/control-targets/Y_magnetic_field/lockin-output" && options?.method === "PUT") {
        return { target, snapshot: snapshot({ enabled: true }), read_at: "2026-12-18T00:00:01Z" } as never;
      }
      throw new Error(`未预期的接口: ${url}`);
    });
    render(<MemoryRouter initialEntries={["/instruments?view=control"]}><InstrumentsPage /></MemoryRouter>);
    expect(await screen.findByText("MFLI · Signal Output 1")).toBeInTheDocument();
    expect(screen.getByText("-1 ～ 1 V")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "读取" }));
    fireEvent.click(await screen.findByRole("button", { name: "打开输出" }));
    fireEvent.click(button("确认打开"));
    expect(await screen.findByText("输出开着")).toBeInTheDocument();
    const [, options] = mockApi.mock.calls.find(([url]) => String(url).endsWith("/lockin-output"))!;
    expect(JSON.parse(String(options?.body))).toEqual({
      device_library_revision: "lib", physical_mapping_revision: "map",
      settings: { frequency_hz: 1234.5, amplitude_vpp: 0.5, offset_v: 0, output: true },
    });
  });
});
