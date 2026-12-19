import { formatSi, trim } from "../units";
import type { RouteRecord } from "./monitor";
import type { BeamGeometry } from "./types";

/** 两种光路：主磁场沿 Z、Probe 沿 X 不变，只差 Pump 的方向。 */
export const BEAM: Record<BeamGeometry, { name: string; hint: string }> = {
  mx: { name: "Mx 光路", hint: "Pump 沿 Z，与 Probe 垂直" },
  "bell-bloom": { name: "Bell-Bloom 光路", hint: "Pump 沿 X，与 Probe 同向" },
};

/** Pump 链路上的几路：激光器、光功率、AOM 载波、RF 开关的门控。激光器的键名是登记时写错留下的，为了读历史数据不改。 */
export const PUMP_LASER = "probe_laser";
export const PUMP_POWER = "Pump_laser_power";
export const PUMP_CARRIER = "Pump_modulation";
export const PUMP_GATE = "Time_sequence";
export const PUMP_KEYS = new Set([PUMP_LASER, PUMP_POWER, PUMP_CARRIER, PUMP_GATE]);

export type PumpState = { lit: boolean; text: string; hint: string };

/** 门控电平：高于 2 V 当作开，低于 0.8 V 当作关（TTL），中间说不准。 */
const GATE_HIGH_V = 2, GATE_LOW_V = 0.8;

/** 由载波与门控的记录推断 Pump 是连续还是周期；记录不够时为 undefined。 */
export function pumpState(records: Map<string, RouteRecord>): PumpState | undefined {
  const [laser, power, carrier, gate] = [PUMP_LASER, PUMP_POWER, PUMP_CARRIER, PUMP_GATE].map(key => records.get(key));
  const closed = (record?: RouteRecord) => record?.state === "off" || record?.state === "shut";
  const dark = (why: string): PumpState => ({ lit: false, text: "没有光", hint: `${why}，没有 Pump 光` });
  if (closed(laser)) return dark("激光器没有出光");
  if (closed(carrier)) return dark("AOM 载波关着");
  if (closed(gate)) return dark("门控关着");
  if (closed(power)) return dark("光功率设定关着");
  if (power?.wave.shape === "直流" && power.wave.offset === 0) return dark("光功率设定是 0 V");
  if (carrier?.state !== "on" || gate?.state !== "on") return undefined;
  const { shape, frequency, offset, duty, burst } = gate.wave;
  if (shape === "直流" && offset !== undefined) {
    if (offset >= GATE_HIGH_V) return { lit: true, text: "连续泵浦", hint: `门控是 ${formatSi(offset, "V")} 直流，载波一直通` };
    return offset <= GATE_LOW_V ? dark(`门控是 ${formatSi(offset, "V")}`) : undefined;
  }
  if (shape !== "脉冲" && shape !== "方波") return undefined;
  const ratio = duty === undefined ? "" : `${trim(duty, 3)}%`;
  return {
    lit: true, text: ["周期泵浦", burst ? "Burst" : ratio].filter(Boolean).join(" "),
    hint: `门控是${shape}${frequency === undefined ? "" : `，按 ${formatSi(frequency, "Hz")} 开关`}${ratio && `，占空比 ${ratio}`}${burst ? "；开着 Burst，只在每次触发后的一段时间有光" : ""}`,
  };
}
