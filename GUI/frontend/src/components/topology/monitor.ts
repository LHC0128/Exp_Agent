import type { DeviceSnapshot } from "../../types/api";
import { formatSi, trim } from "../units";
import type { MonitorDevice, MonitorEntry, MonitorResponse } from "./types";

/** 输出开关：信号源与电流源的 output、激光 emission、锁相 sigouts/<n>/on。Burst、调制、解调器的开关不算输出。 */
const OUTPUT_SWITCH = /^(output|emission|laser_emission|sigouts\/\d+\/on)$/;

export type OutputState = "on" | "off" | "shut" | "none";
/** 图标与文字同时区分状态。 */
export const OUTPUT_STATE: Record<OutputState, { mark: string; text: string; hint: string }> = {
  on: { mark: "●", text: "开", hint: "输出开着" },
  off: { mark: "○", text: "关", hint: "输出关着" },
  shut: { mark: "■", text: "收尾关", hint: "实验结束时由安全收尾关闭" },
  none: { mark: "–", text: "已设置", hint: "有设置记录，没有输出开关" },
};

const SHAPES: [RegExp, string][] = [[/^sin/i, "正弦"], [/^squ/i, "方波"], [/^ramp/i, "斜波"], [/^puls/i, "脉冲"], [/^nois/i, "噪声"],
  [/^harm/i, "谐波"], [/^(user|cust|arb)/i, "任意波"], [/^dc$/i, "直流"]];

export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "开" : "关";
  if (typeof value === "number") return Number.isFinite(value) && !Number.isInteger(value) ? trim(value, 6) : String(value);
  if (typeof value === "object") {
    return Object.entries(value as Record<string, unknown>).filter(([name]) => name !== "kwargs")
      .map(([name, item]) => `${name}=${formatValue(item)}`).join(" · ");
  }
  return String(value);
}

/** 信号源幅度，单位随 voltage_unit 设置，没有记录时为 Vpp。 */
function amplitudeText(value: number, unit: unknown): string {
  if (unit === "DBM") return `${trim(value, 4)} dBm`;
  return formatSi(value, unit === "VRMS" ? "Vrms" : "Vpp");
}

/** 锁相信号输出里正弦分量的开关；整路输出仍由 sigouts/<n>/on 决定。 */
const MIXER_SWITCH = /^sigouts\/\d+\/enables\/\d+$/;
/** 锁相节点去掉 /devXXXX/ 前缀，其余保持方法名去前缀后的写法。 */
const shortQuantity = (quantity: string) => quantity.replace(/^\/[^/]+\//, "");
/** 仪器设置项的中文名与单位；幅度的单位随 voltage_unit 变，由调用方另写。 */
const QUANTITIES: [RegExp, string, string?][] = [
  [OUTPUT_SWITCH, "输出"], [/^frequency$/, "频率", "Hz"], [/^amplitude$/, "幅度"], [/^(sigouts\/\d+\/)?offset$/, "偏置", "V"], [/^dc_voltage$/, "直流电压", "V"],
  [/^(shape|apply_wave)$/, "波形"], [/^(pulse|square)_dcycle$/, "占空比 (%)"], [/^pulse_width$/, "脉宽", "s"], [/^current$/, "电流", "A"], [/^phase(_adjust)?$/, "相位 (°)"], [/^burst_state$/, "Burst"], [/^mod_state$/, "调制"],
  [/^output_load$/, "负载"], [/^voltage_unit$/, "幅度单位"], [/^sigouts\/\d+\/amplitudes\/\d+$/, "正弦幅度", "Vpk"], [MIXER_SWITCH, "正弦"], [/^sigouts\/\d+\/range$/, "量程", "V"],
  [/^demods\/\d+\/rate$/, "采样率", "Sa/s"], [/^demods\/\d+\/timeconstant$/, "时间常数", "s"], [/^demods\/\d+\/order$/, "滤波阶数"],
  [/^actual_temperature_c$/, "实际温度 (°C)"], [/^laser_current_ma$/, "激光电流 (mA)"], [/^laser_temperature_c$/, "激光温度 (°C)"],
];
const describe = (quantity: string) => QUANTITIES.find(([pattern]) => pattern.test(shortQuantity(quantity)));
const quantityName = (quantity: string) => describe(quantity)?.[1] ?? shortQuantity(quantity);

function shapeName(value: unknown): string | undefined {
  const text = value && typeof value === "object" ? (value as Record<string, unknown>).shape : value;
  return SHAPES.find(([pattern]) => pattern.test(String(text ?? "")))?.[1];
}

/** 一项设置的值：开关写开关，有单位的带单位，波形写中文名。 */
export function quantityValue(quantity: string, value: unknown): string {
  const name = shortQuantity(quantity);
  if ((OUTPUT_SWITCH.test(name) || MIXER_SWITCH.test(name)) && value !== null && value !== undefined) return isOn(value) ? "开" : "关";
  if (name === "shape" || name === "apply_wave") return shapeName(value) ?? formatValue(value);
  const unit = describe(quantity)?.[2];
  return unit && typeof value === "number" ? formatSi(value, unit, 6) : formatValue(value);
}

/** 设置值与回读值中较新的一条。 */
function latest(entry: MonitorEntry): { value: unknown; timestamp: number; phase?: string | null } | undefined {
  const { set, read } = entry;
  const stamp = set && read ? (read.timestamp > set.timestamp ? read : set) : set ?? read;
  return stamp ? { value: stamp.value, timestamp: stamp.timestamp, phase: set?.phase } : undefined;
}

const isSwitch = (entry: MonitorEntry) => OUTPUT_SWITCH.test(shortQuantity(entry.quantity));
const isOn = (value: unknown) => value === true || value === 1;

function outputState(entries: MonitorEntry[]): OutputState {
  const switches = entries.filter(isSwitch).flatMap(entry => latest(entry) ?? []);
  if (!switches.length) return "none";
  if (switches.some(item => isOn(item.value))) return "on";
  return switches.some(item => item.phase === "shutdown") ? "shut" : "off";
}

type RecordItem = { name: string; value: string; read?: string };

function recordItems(entries: MonitorEntry[]): RecordItem[] {
  return entries.map(entry => {
    const name = quantityName(entry.quantity);
    if (isSwitch(entry)) return { name, value: quantityValue(entry.quantity, latest(entry)?.value) };
    const value = quantityValue(entry.quantity, entry.set ? entry.set.value : entry.read?.value);
    const read = entry.set && entry.read ? quantityValue(entry.quantity, entry.read.value) : undefined;
    return read !== undefined && read !== value ? { name, value, read } : { name, value };
  });
}

type Stamped = { value: unknown; timestamp: number };
/** 一次配好波形的 apply_wave 写了好几项，按各项的名字拆开。 */
const APPLIED = { shape: "shape", freq: "frequency", amp: "amplitude", offset: "offset" };

/** 各项的当前值；同一项写过几次时取最新的一次。 */
function currentValues(entries: MonitorEntry[]): Map<string, Stamped> {
  const found = new Map<string, Stamped>();
  const put = (name: string, item: Stamped) => { if (item.timestamp >= (found.get(name)?.timestamp ?? 0)) found.set(name, item); };
  for (const entry of entries) {
    const item = latest(entry);
    if (!item) continue;
    const name = shortQuantity(entry.quantity);
    const { value, timestamp } = item;
    // DG900 的 setup_dc 只记下电平，不另记波形；写过直流电平就是直流。读回的电平只是偏置，不算。
    if (name === "dc_voltage" && entry.set) put("shape", { value: "DC", timestamp: entry.set.timestamp });
    if (name !== "apply_wave" || value === null || typeof value !== "object") put(name, item);
    else for (const [from, to] of Object.entries(APPLIED)) {
      // 旧记录里这些值没有展开，记下「不知道」，免得把更早写的频率当成现在的。
      if (from in value) put(to, { value: (value as Record<string, unknown>)[from], timestamp });
      else if ("kwargs" in value) put(to, { value: undefined, timestamp });
    }
  }
  return found;
}

/** 一路波形的几个关键值；offset 是直流电平或偏置 (V)，duty 是占空比 (%)，burst 表示开着 Burst。 */
export type Wave = { shape?: string; frequency?: number; offset?: number; duty?: number; burst: boolean };

function waveOf(entries: MonitorEntry[]): Wave {
  const found = currentValues(entries);
  const pick = (...names: string[]) => names.filter(name => found.has(name)).sort((a, b) => found.get(b)!.timestamp - found.get(a)!.timestamp)[0];
  const number = (name: string | undefined) => { const value = name && found.get(name)?.value; return typeof value === "number" ? value : undefined; };
  const shape = shapeName(found.get(pick("shape", "apply_wave") ?? "")?.value);
  const frequency = number("frequency");
  let duty: number | undefined;
  if (shape === "方波") duty = number("square_dcycle");
  else if (shape === "脉冲") {
    const name = pick("pulse_dcycle", "pulse_width"), value = number(name);
    duty = name === "pulse_width" ? value !== undefined && frequency !== undefined ? value * frequency * 100 : undefined : value;
  }
  return { shape, frequency, offset: number(pick("offset", "dc_voltage")), duty, burst: Boolean(found.get("burst_state")?.value) };
}

/** 图上一行写得下的输出值：交流写频率与幅度，直流写电压，电流源写电流。 */
export function headline(entries: MonitorEntry[]): string {
  const found = currentValues(entries);
  const number = (name: string) => { const value = found.get(name)?.value; return typeof value === "number" ? value : undefined; };
  const newest = (...names: string[]) => names.filter(name => found.get(name))
    .sort((a, b) => found.get(b)!.timestamp - found.get(a)!.timestamp)[0];
  const current = number("current");
  if (current !== undefined) return formatSi(current, "A");
  const laser = number(newest("laser_current_ma", "laser_current_set_ma") ?? "");
  if (laser !== undefined) return `${trim(laser, 4)} mA`;
  const rate = [...found.keys()].find(name => /^demods\/\d+\/rate$/.test(name));
  if (rate && number(rate) !== undefined) return `采样 ${formatSi(number(rate)!, "Sa/s")}`;

  const shape = shapeName(found.get(newest("shape", "apply_wave") ?? "")?.value);
  const parts: string[] = [];
  if (shape !== "直流") {
    if (shape && shape !== "正弦") parts.push(shape);
    const frequency = number("frequency"), amplitude = number("amplitude");
    if (frequency !== undefined) parts.push(formatSi(frequency, "Hz"));
    if (amplitude !== undefined) parts.push(amplitudeText(amplitude, found.get("voltage_unit")?.value));
    for (const name of found.keys()) {
      const mixer = /^(sigouts\/\d+)\/amplitudes\/(\d+)$/.exec(name);
      if (mixer && number(name) !== undefined && number(`${mixer[1]}/enables/${mixer[2]}`) !== 0) parts.push(formatSi(number(name)!, "Vpk"));
    }
  }
  const sigoutOffset = [...found.keys()].find(name => /^sigouts\/\d+\/offset$/.test(name));
  const offset = number(newest("offset", "dc_voltage", ...(sigoutOffset ? [sigoutOffset] : [])) ?? "");
  if (offset !== undefined && (offset !== 0 || !parts.length)) parts.push(parts.length ? `偏置 ${formatSi(offset, "V")}` : formatSi(offset, "V"));
  if (parts.length) return parts.join(" ");
  const first = recordItems(entries.filter(entry => !isSwitch(entry)))[0];
  return first ? `${first.name} ${first.value}` : "";
}

const updatedAt = (entries: MonitorEntry[]) => Math.max(...entries.map(entry => latest(entry)?.timestamp ?? 0));

/** live 表示来自刚读的仪器，否则来自程序记录。 */
export type RouteRecord = { state: OutputState; headline: string; items: RecordItem[]; updated: number; live?: boolean; wave: Wave };
const toRecord = (entries: MonitorEntry[]): RouteRecord =>
  ({ state: outputState(entries), headline: headline(entries), items: recordItems(entries), updated: updatedAt(entries), wave: waveOf(entries) });

/** 按映射键归到各路；同一端口被多个键共用时每个键都有一份。 */
export function routeRecords(devices: MonitorDevice[]): Map<string, RouteRecord> {
  const groups = new Map<string, MonitorEntry[]>();
  for (const entry of devices.flatMap(device => device.entries)) {
    for (const { key } of entry.mappings) groups.set(key, [...(groups.get(key) ?? []), entry]);
  }
  return new Map(Array.from(groups, ([key, entries]) => [key, toRecord(entries)]));
}

/** 读到的仪器当前值里能标在图上的几项；示波器和锁相解调没有输出，不标。 */
function snapshotValues(snapshot: DeviceSnapshot): Record<string, unknown> | undefined {
  switch (snapshot.type) {
    case "DG4000": case "DG900": {
      const [{ output, shape, frequency, amplitude, offset, voltage_unit, square_duty, pulse_width, burst }] = snapshot.channels;
      const name = shapeName(shape);
      return {
        output, shape, frequency, amplitude, offset, voltage_unit: voltage_unit?.toUpperCase(),
        square_dcycle: name === "方波" ? square_duty : null, pulse_width: name === "脉冲" ? pulse_width : null,
        burst_state: burst?.enabled,
      };
    }
    case "GS200": case "6221": return { output: snapshot.output, current: snapshot.current_ma === null ? null : snapshot.current_ma / 1000 };
    case "LOCKIN_SIGNAL_OUTPUT": return {
      output: snapshot.enabled, offset: snapshot.offset_v, ...(snapshot.amplitude_vpp ? { amplitude: snapshot.amplitude_vpp, frequency: snapshot.frequency_hz } : {}),
    };
    case "TEC103": return { output: snapshot.enabled, actual_temperature_c: snapshot.actual_temperature_c };
    case "DLC_PRO": return { emission: snapshot.laser_emission, laser_current_ma: snapshot.current_actual_ma };
    default: return undefined;
  }
}

/** 把一次仪器回读写成和程序记录同样的形式，标在图上。 */
export function snapshotRecord(snapshot: DeviceSnapshot, readAt: string): RouteRecord | undefined {
  const values = snapshotValues(snapshot);
  const timestamp = Date.parse(readAt) / 1000;
  if (!values) return undefined;
  const record = toRecord(Object.entries(values).filter(([, value]) => value !== null && value !== undefined)
    .map(([quantity, value]) => ({ channel: null, quantity, set: null, read: { value, method: "", timestamp, phase: null }, mappings: [] })));
  // MF-MOD 开着时输出不只是混频分量的幅度与偏置。
  const modulated = snapshot.type === "LOCKIN_SIGNAL_OUTPUT" && snapshot.mod_enabled;
  return { ...record, live: true, headline: modulated ? `${record.headline} 调制开` : record.headline };
}

type DeviceRow = RouteRecord & { keys: string[]; where: string; device: string };

function rowKey(entry: MonitorEntry): string {
  if (entry.channel !== null) return `CH${entry.channel}`;
  const node = shortQuantity(entry.quantity).match(/^(\w+)\/(\d+)\//);
  if (!node) return "整机";
  return node[1] === "sigouts" ? `信号输出 ${Number(node[2]) + 1}` : `${node[1]} ${node[2]}`;
}

/** 按设备和通道分行，用来找图上没有的输出。 */
export function deviceRows(devices: MonitorDevice[]): DeviceRow[] {
  return devices.flatMap(device => {
    const groups = new Map<string, MonitorEntry[]>();
    for (const entry of device.entries) groups.set(rowKey(entry), [...(groups.get(rowKey(entry)) ?? []), entry]);
    return Array.from(groups, ([where, entries]) => ({
        ...toRecord(entries), where, device: device.known ? device.label : `${device.label}（设备库里没有，${device.resource || device.device_id || "地址不明"}）`,
        keys: Array.from(new Set(entries.flatMap(entry => entry.mappings).map(item => item.key))),
    }));
  });
}

export function ago(timestamp: number | null | undefined, now: number): string {
  if (!timestamp) return "时间不明";
  const seconds = Math.max(0, Math.round(now - timestamp));
  if (seconds < 60) return `${seconds} s 前`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分前`;
  const date = new Date(timestamp * 1000), today = new Date(now * 1000);
  const time = date.toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit" });
  return date.toDateString() === today.toDateString() ? time : `${date.getMonth() + 1}-${date.getDate()} ${time}`;
}

export const isActive = (data: MonitorResponse) => data.job?.status === "queued" || data.job?.status === "running";

/** 监控状态一句话；tone 决定颜色，文字本身说明状态。 */
export function monitorSummary(data: MonitorResponse, now: number, titleOf: (id: string) => string | undefined): { tone: "idle" | "work" | "ok" | "bad"; name: string; title: string; detail: string } {
  const { job } = data;
  if (!job) return { tone: "idle", name: "", title: "还没有运行记录", detail: "" };
  const id = job.kind.replace(/^experiment:/, "");
  const name = titleOf(id) ?? id.replace(/^script:/, "脚本 ");
  if (isActive(data)) {
    const detail = data.phase === "shutdown" ? `正在安全收尾 · ${ago(data.updated_at, now)}` : `阶段 ${job.stage} · ${data.updated_at ? `${ago(data.updated_at, now)}上报` : "还没有上报"}`;
    return { tone: "work", name, title: `正在运行 ${name}`, detail };
  }
  const verdict = job.status === "completed" ? "已完成" : job.status === "cancelled" ? "已取消" : "失败";
  const saved = data.restored ? "上次存盘的记录" : "最近一次运行";
  return {
    tone: job.status === "completed" ? "ok" : "bad", name, title: `${saved}：${name} ${verdict}`,
    detail: `${data.updated_at ? `记录于 ${ago(data.updated_at, now)}` : "没有上报仪器状态"}${data.updated_at && !data.final ? "，没收到最终状态，可能不完整" : ""}`,
  };
}
