import { describe, expect, it } from "vitest";

import { routeRecords, snapshotRecord, type RouteRecord } from "./monitor";
import { pumpState } from "./pump";
import { MONITOR, NOW } from "./testData";
import type { DeviceSnapshot } from "../../types/api";

const read = (patch: object) => snapshotRecord({ type: "DG900", channels: [{ output: true, shape: "DC", frequency: 1000, amplitude: 1, offset: 5, voltage_unit: "VPP", ...patch }] } as unknown as DeviceSnapshot,
  new Date(NOW * 1000).toISOString())!;
const CARRIER = read({ shape: "SINusoid", frequency: 1e8, offset: 0 });
const OFF = read({ output: false });
const state = (gate: RouteRecord | undefined, carrier: RouteRecord | undefined = CARRIER, power?: RouteRecord) =>
  pumpState(new Map([["Pump_modulation", carrier], ["Time_sequence", gate], ["Pump_laser_power", power]].filter(([, record]) => record) as [string, RouteRecord][]));

describe("泵浦状态", () => {
  it.each<[string, object, string]>([
    ["高电平", { offset: 5 }, "连续泵浦"],
    ["低电平", { offset: 0 }, "没有光"],
    ["脉冲按脉宽和频率算占空比", { shape: "PULSe", frequency: 120e3, offset: 2.5, pulse_width: 1.667e-6 }, "周期泵浦 20%"],
    ["方波", { shape: "SQUare", frequency: 20, offset: 2.5, square_duty: 50 }, "周期泵浦 50%"],
    ["占空比没读到", { shape: "SQUare", frequency: 20, offset: 2.5 }, "周期泵浦"],
  ])("门控是%s", (_, gate, text) => expect(state(read(gate))?.text).toBe(text));

  it("说明里写出门控的频率", () => {
    expect(state(read({ shape: "PULSe", frequency: 120e3, pulse_width: 1.667e-6 }))?.hint).toBe("门控是脉冲，按 120 kHz 开关，占空比 20%");
  });

  it("载波、门控、光功率任一关着就没有光，说明是哪一路", () => {
    expect([state(read({}), OFF), state(OFF), state(read({}), CARRIER, OFF)].map(item => [item?.lit, item?.hint])).toEqual([
      [false, "AOM 载波关着，没有 Pump 光"], [false, "门控关着，没有 Pump 光"], [false, "光功率设定关着，没有 Pump 光"],
    ]);
  });

  it("激光器没出光时，后面几路都开着也没有 Pump 光", () => {
    const laser = (laser_emission: boolean) => snapshotRecord({ type: "DLC_PRO", laser_emission, current_actual_ma: 250 } as unknown as DeviceSnapshot, new Date(NOW * 1000).toISOString())!;
    const lit = (on: boolean) => pumpState(new Map([["probe_laser", laser(on)], ["Pump_modulation", CARRIER], ["Time_sequence", read({})]]));
    expect(lit(false)).toMatchObject({ lit: false, hint: "激光器没有出光，没有 Pump 光" });
    expect(lit(true)?.text).toBe("连续泵浦");
  });

  it("记录不够、电平说不准或波形认不出时不下结论", () => {
    expect([state(undefined), state(read({ offset: 1.4 })), state(read({ shape: "USER" }))]).toEqual([undefined, undefined, undefined]);
  });

  it("光功率设定是 0 V 时没有光；开着 Burst 时写明", () => {
    expect(state(read({}), CARRIER, read({ offset: 0 }))).toMatchObject({ lit: false, hint: "光功率设定是 0 V，没有 Pump 光" });
    const burst = state(read({ shape: "PULSe", frequency: 120e3, pulse_width: 1.667e-6, burst: { enabled: true } }));
    expect([burst?.text, burst?.hint]).toEqual(["周期泵浦 Burst", "门控是脉冲，按 120 kHz 开关，占空比 20%；开着 Burst，只在每次触发后的一段时间有光"]);
  });

  describe("按程序记录推断", () => {
    const entry = (channel: number, key: string, quantity: string, value: unknown, at: number) =>
      ({ channel, quantity, set: { value, method: "set_x", timestamp: NOW + at, phase: "run" }, read: null, mappings: [{ key, label: key }] });
    const gate = (quantity: string, value: unknown, at = 0) => entry(2, "Time_sequence", quantity, value, at);
    const recorded = (...gates: ReturnType<typeof gate>[]) => pumpState(routeRecords([{ ...MONITOR.devices[0], entries: [
      entry(1, "Pump_modulation", "output", true, 0), gate("output", true), ...gates] }]));
    const PULSE = [gate("apply_wave", { shape: "PULSe", freq: 120e3, amp: 5, offset: 2.5 }), gate("pulse_dcycle", 20)];

    it("脉冲", () => expect(recorded(...PULSE)?.hint).toBe("门控是脉冲，按 120 kHz 开关，占空比 20%"));
    it("DG900 的直流只记电平，也认得出来", () => expect(recorded(gate("dc_voltage", 5))?.text).toBe("连续泵浦"));
    it("先脉冲后直流，按后写的算", () => {
      expect(recorded(...PULSE, gate("dc_voltage", 5, 1))?.text).toBe("连续泵浦");
      expect(recorded(...PULSE, gate("dc_voltage", 0, 1))?.lit).toBe(false);
    });
  });
});
