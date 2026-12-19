import { describe, expect, it } from "vitest";

import { formatSi } from "../units";
import { ago, changeText, changeTone, deviceRows, formatValue, headline, monitorSummary, quantityValue, routeRecords } from "./monitor";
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
      ["CH1", "on", ["Z_magnetic_field"]], ["CH2", "shut", []], ["sigouts 0", "on", ["Y_magnetic_field"]], ["demods 0", "none", []],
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

  it("变更写物理量名，打开输出用提醒色，收尾用灰色", () => {
    const [change] = MONITOR.changes;
    expect(changeText(change)).toBe("Z方向磁场 · 输出 → 开");
    expect(changeText({ ...change, mappings: [], quantity: "frequency", value: 5000 })).toBe("王湾z CH1 · 频率 → 5 kHz");
    expect([changeTone(change), changeTone({ ...change, phase: "shutdown" }), changeTone({ ...change, value: false })]).toEqual(["warn", "muted", "accent"]);
  });
});

describe("监控状态一句话", () => {
  const titleOf = (id: string) => id === "rf_sensitivity_aw" ? "RF 灵敏度" : undefined;
  const summary = (extra: object) => monitorSummary({ ...MONITOR, ...extra }, NOW, titleOf);

  it("运行中、安全收尾、没有任务", () => {
    expect(summary({})).toEqual({ tone: "work", title: "正在运行 RF 灵敏度", detail: "阶段 scan · 1 s 前上报" });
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
