import { describe, expect, it } from "vitest";

import { formatSi } from "../units";
import type { DeviceSnapshot } from "../../types/api";
import { ago, deviceRows, formatValue, headline, monitorSummary, quantityValue, routeRecords, snapshotRecord } from "./monitor";
import { MONITOR, NOW } from "./testData";
import type { MonitorEntry } from "./types";

const entry = (quantity: string, value: unknown, at = NOW): MonitorEntry =>
  ({ channel: 1, quantity, set: { value, method: "set_x", timestamp: at, phase: "run" }, read: null, mappings: [] });

describe("按物理量归类", () => {
  it("同一路的设置合成一条，读回不同时另写", () => {
    const z = routeRecords(MONITOR.devices).get("Z_magnetic_field")!;
    expect(z).toMatchObject({ state: "on", headline: "5 kHz 2.92 Vpp", updated: NOW - 1 });
    expect(z.items).toContainEqual({ name: "幅度", value: "2.92", read: "2.9199" });
    expect(z.items).toContainEqual({ name: "输出", value: "开" });
  });

  it("锁相信号输出按 sigouts/<n>/on 判开关", () => {
    expect(routeRecords(MONITOR.devices).get("Y_magnetic_field")).toMatchObject({ state: "on", headline: "0.2 V" });
  });

  it("按通道或节点分行；收尾关闭单独标记，解调器 enable 不算输出", () => {
    const rows = deviceRows(MONITOR.devices);
    expect(rows.map(row => [row.where, row.state, row.keys])).toEqual([
      ["CH1", "on", ["Z_magnetic_field"]], ["CH2", "shut", []], ["信号输出 1", "on", ["Y_magnetic_field"]], ["demods 0", "none", []],
    ]);
  });

  it("Burst 和调制打开不算输出打开", () => {
    const device = { ...MONITOR.devices[0], entries: [entry("output", false), entry("burst_state", true), entry("mod_state", true)] };
    expect(deviceRows([device])[0].state).toBe("off");
  });

  it("设备库里没有的设备写明地址", () => {
    expect(deviceRows([{ ...MONITOR.devices[0], known: false }])[0].device).toBe("王湾z（设备库里没有，USB0::A）");
  });
});

describe("一行写得下的输出值", () => {
  it.each<[string, MonitorEntry[], string]>([
    ["电流源", [entry("current", 0.15)], "150 mA"],
    ["方波", [entry("shape", "SQUare"), entry("frequency", 20), entry("amplitude", 5)], "方波 20 Hz 5 Vpp"],
    ["直流", [entry("shape", "DC"), entry("frequency", 1000), entry("offset", 0.0123)], "12.3 mV"],
    ["幅度单位", [entry("amplitude", -10), entry("voltage_unit", "DBM")], "-10 dBm"],
    ["锁相正弦加偏置", [entry("/dev1/sigouts/0/amplitudes/1", 0.06), entry("/dev1/sigouts/0/enables/1", 1), entry("/dev1/sigouts/0/offset", 0.02)], "60 mVpk 偏置 20 mV"],
    ["采样率", [entry("/dev1/demods/0/rate", 13390)], "采样 13.39 kSa/s"],
    ["认不出的设置", [entry("timebase_scale", 0.001)], "timebase_scale 0.001"],
  ])("%s", (_, entries, text) => expect(headline(entries)).toBe(text));

  it("没有设置时为空", () => expect(headline([])).toBe(""));

  it("一次配好的波形按各项的名字拆开，之后单独改的那一项算数", () => {
    const applied = entry("apply_wave", { shape: "PULSe", freq: 120e3, amp: 5, offset: 2.5 }, NOW - 5);
    expect(headline([applied, entry("frequency", 100e3)])).toBe("脉冲 100 kHz 5 Vpp 偏置 2.5 V");
    // 早先的记录没有把 freq、amp 展开：不拿更早写的频率充数。
    expect(headline([entry("frequency", 100e3, NOW - 9), entry("apply_wave", { shape: "PULSe", kwargs: "<dict>" })])).toBe("脉冲");
  });
});

describe("数值与时间", () => {
  it("格式化数值、布尔、多参数和缺值", () => {
    expect(formatValue(0.1 + 0.2)).toBe("0.3");
    expect(formatValue(true)).toBe("开");
    expect(formatValue({ shape: "SIN", frequency: 1000, kwargs: {} })).toBe("shape=SIN · frequency=1000");
    expect(formatValue(null)).toBe("—");
    expect([formatSi(0.8, "Vpp"), formatSi(0.06, "Vpk"), formatSi(1e8, "Hz"), formatSi(0, "V")]).toEqual(["0.8 Vpp", "60 mVpk", "100 MHz", "0 V"]);
    expect([quantityValue("frequency", 5000.25), quantityValue("shape", "SINusoid"), quantityValue("output", 0), quantityValue("output", null), quantityValue("/dev1/sigouts/0/enables/1", 1)]).toEqual(["5.00025 kHz", "正弦", "关", "—", "开"]);
  });

  it("时间：秒、分，没有时间时写明", () => {
    expect([ago(NOW - 5, NOW), ago(NOW - 180, NOW), ago(null, NOW)]).toEqual(["5 s 前", "3 分前", "时间不明"]);
  });
});

describe("仪器回读写成图上的一行", () => {
  const at = new Date(NOW * 1000).toISOString();
  it.each<[string, object, string | undefined, string | undefined]>([
    ["信号源正弦", { type: "DG4000", channels: [{ output: true, shape: "SINusoid", frequency: 5000, amplitude: 2.92, offset: 0, voltage_unit: "Vpp" }] }, "on", "5 kHz 2.92 Vpp"],
    ["信号源直流", { type: "DG900", channels: [{ output: false, shape: "DC", frequency: 1000, amplitude: 1, offset: 0.5, voltage_unit: "VPP" }] }, "off", "0.5 V"],
    ["电流源", { type: "GS200", output: true, current_ma: 190 }, "on", "190 mA"],
    ["锁相输出正弦", { type: "LOCKIN_SIGNAL_OUTPUT", enabled: true, offset_v: 0, amplitude_vpp: 0.2, frequency_hz: 5000 }, "on", "5 kHz 0.2 Vpp"],
    ["锁相输出没有正弦", { type: "LOCKIN_SIGNAL_OUTPUT", enabled: false, offset_v: 0, amplitude_vpp: 0, frequency_hz: 5000 }, "off", "0 V"],
    ["锁相输出开着调制", { type: "LOCKIN_SIGNAL_OUTPUT", enabled: true, offset_v: 0, amplitude_vpp: 0, frequency_hz: null, mod_enabled: true }, "on", "0 V 调制开"],
    ["温控", { type: "TEC103", enabled: true, actual_temperature_c: 99.8 }, "on", "实际温度 (°C) 99.8"],
    ["示波器不标", { type: "SDS" }, undefined, undefined],
  ])("%s", (_, snapshot, state, text) => {
    const record = snapshotRecord(snapshot as unknown as DeviceSnapshot, at);
    expect([record?.state, record?.headline, record?.updated, record?.live]).toEqual([state, text, record && NOW, record && true]);
  });
});

describe("监控状态一句话", () => {
  const titleOf = (id: string) => id === "rf_sensitivity_aw" ? "RF 灵敏度" : undefined;
  const summary = (extra: object) => monitorSummary({ ...MONITOR, ...extra }, NOW, titleOf);

  it("运行中、安全收尾、没有任务", () => {
    expect(summary({})).toEqual({ tone: "work", name: "RF 灵敏度", title: "正在运行 RF 灵敏度", detail: "阶段 scan · 1 s 前上报" });
    expect(summary({ phase: "shutdown" }).detail).toBe("正在安全收尾 · 1 s 前");
    expect(summary({ job: null }).title).toBe("还没有运行记录");
  });

  it("结束后区分本次会话与上次存盘，没收到最终状态时写明", () => {
    const job = { ...MONITOR.job!, status: "completed" };
    expect(summary({ job, final: true })).toMatchObject({ tone: "ok", title: "最近一次运行：RF 灵敏度 已完成" });
    expect(summary({ job, final: true, restored: true }).title).toBe("上次存盘的记录：RF 灵敏度 已完成");
    expect(summary({ job: { ...job, status: "failed" } })).toMatchObject({ tone: "bad", detail: expect.stringContaining("可能不完整") });
  });
});
