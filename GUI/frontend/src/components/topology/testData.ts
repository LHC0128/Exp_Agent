import type { Coil, Experiment, MonitorResponse, Quantity, SetupTopologyReport } from "./types";

/** 测试用的装置数据，取自王湾装置接口返回的样例并删到够用。 */
const DG_CAPS = ["dc", "sine", "burst", "infinite_burst", "arbitrary", "am"];
const clock = { input: "参考时钟 / 10 MHz", source: { device: "独立 10 MHz 时钟源", port: "10 MHz 输出" }, key: null };

export const coil = (id: string, shape: string | null, axis: string, extra: Partial<Coil> = {}): Coil => ({
  id, label: id, axis, shape, turns: null, resistance_ohm: null, design_K: null, description: "", state: "idle", driven_by: [], parameters: [], ...extra,
});

export const quantity = (key: string, label: string, short_text: string, extra: Partial<Quantity> = {}): Quantity => ({
  key, label, short_text, aliases: [], instrument: "signal_generator", device_id: "dg", device_label: short_text, model: "DG4000",
  endpoint: { kind: "channel", index: 1 }, endpoint_text: `DG4000 ${key}`, backend: "dg_channel", capabilities: null, coils: [], coil_confirmed: null, loop: null,
  timing: { trigger: [], clock: null },
  wiring: { status: "consistent", reason: "有连线", port: null, expected: [], path: [], peers: [], coil_sources: [] }, ...extra,
});

const ref = (id: string, label: string, axis: string) => ({ id, registered: true, label, axis, resistance_ohm: null });

export const COILS: Coil[] = [
  coil("main", "stack", "z", { label: "主磁场线圈", turns: [94, 44, 24, 42, 42, 24, 44, 94], state: "connected", driven_by: ["main_magnetic_field"] }),
  coil("z14", "solenoid", "z", {
    label: "Z 向小线圈（14 匝）", turns: 14, resistance_ohm: 0.47, design_K: { value: 610, unit: "Hz/mA", note: null }, state: "connected", driven_by: ["Z_magnetic_field"],
    parameters: [
      { id: "p1", quantity: "直驱时的标定", value: 2.92, uncertainty: 0.03, unit: "Vpp", date: "2026-12-18", status: "recorded", applicable: true, reason: null },
      { id: "p2", quantity: "经功放时的标定", value: 1.5, uncertainty: null, unit: "Vpp", date: "2026-11-18", status: "recorded", applicable: false, reason: "回路换过" },
    ],
  }),
  coil("hh-x", "helmholtz", "x", { label: "亥姆霍兹线圈 x", turns: [5, 5] }),
  coil("hh-y", "helmholtz", "y", { label: "亥姆霍兹线圈 y", turns: [5, 5] }),
  coil("hh-z", "helmholtz", "z", { label: "亥姆霍兹线圈 z", turns: [5, 5] }),
  coil("cos-x", "cosine", "x", { label: "Cosine 线圈 X", state: "connected", driven_by: ["X_magnetic_field"] }),
  coil("cos-y", "cosine", "y", { wires: 12, label: "Cosine 线圈 Y", state: "connected", driven_by: ["Y_magnetic_field"] }),
];

export const QUANTITIES: Quantity[] = [
  quantity("main_magnetic_field", "GS200 主磁场（王湾，网络）", "GS200 主磁场电流源", {
    instrument: "gs200", model: "GS200", endpoint: null, capabilities: [], coils: [ref("main", "主磁场线圈", "z")], coil_confirmed: true,
  }),
  quantity("Z_magnetic_field", "Z方向磁场", "王湾z CH1", {
    capabilities: DG_CAPS, coils: [ref("z14", "Z 向小线圈（14 匝）", "z")], coil_confirmed: true,
    loop: { id: "z-dg", registered: true, label: "Z 通道直驱", status: "recorded", since: "2026-12-18", note: null, series_ohm: 70,
      series: [{ name: "源阻抗", ohm: 50 }, { name: "阻尼电阻", ohm: 10 }, { name: "采样电阻", ohm: 10 }] },
    timing: { trigger: [{ input: "CH1 External", source: { device: "王湾z", port: "CH2 Output" }, key: "Time_sequence_2" }], clock },
    wiring: { status: "consistent", reason: "一致", port: { device: "王湾z", port: "CH1 Output" }, expected: [], peers: [], coil_sources: [],
      path: [{ device: "阻尼电阻", port: "A" }, { device: "Z 方向线圈", port: "端 1" }] },
  }),
  quantity("Time_sequence_2", "时序信号2", "王湾z CH2", { timing: { trigger: [], clock } }),
  quantity("X_magnetic_field", "X方向磁场", "王湾xy CH1", { capabilities: DG_CAPS, coils: [ref("cos-x", "Cosine 线圈 X", "x")], coil_confirmed: true }),
  quantity("Y_magnetic_field", "Y方向磁场", "MFLI 锁相放大器 输出 1", {
    aliases: ["rf_coil"], instrument: "lockin_amplifier", model: "MFLI", endpoint: { kind: "signal_output", index: 0 },
    endpoint_text: "MFLI mfli_dev Signal Output 1（signal_output/0）", backend: "mfli_signal_output", capabilities: ["dc", "sine"],
    coils: [ref("cos-y", "Cosine 线圈 Y", "y")], coil_confirmed: true,
    loop: { id: "y-mfli", registered: true, label: "Y 通道 MFLI 驱动", status: "recalled", since: null, note: null, series: [{ name: "串联电阻", ohm: null }], series_ohm: null },
  }),
  quantity("Y_magnetic_field_AM", "Y方向磁场 AM", "XY方向AM信号 CH2", { wiring: { status: "unwired", reason: "没有连线", port: null, expected: [], path: [], peers: [], coil_sources: [] } }),
  quantity("Pump_laser_power", "Pump光功率", "光功率 CH1"),
  quantity("Pump_modulation", "Pump调制", "王湾pump CH1"),
  quantity("Time_sequence", "时序信号", "王湾pump CH2"),
  quantity("Temp_Switch", "温度开关信号", "王湾温控 CH2"),
  quantity("lockin_demod0", "锁相解调器 0（Demod 1，R/X/Y/Theta）", "MFLI 锁相放大器 Demod 1", {
    instrument: "lockin_amplifier", model: "MFLI", endpoint: { kind: "demod", index: 0 },
    wiring: { status: "unprofiled", reason: "端点 demod/0 不对应接线端口", port: null, expected: [], path: [], peers: [], coil_sources: [] },
  }),
  quantity("Probe_laser_power", "Probe光功率", "光功率 CH2"),
  quantity("probe_laser", "Pump 激光", "Pump 激光 Laser 1", { instrument: "toptica_dlc_pro", model: "DLC_PRO", endpoint: { kind: "laser_channel", index: 1 } }),
];

export const BLOCKED: Experiment = {
  id: "rf-sensitivity-aw", title: "RF 灵敏度（DirectAW）", runnable: false, warnings: [],
  keys: ["main_magnetic_field", "Z_magnetic_field", "Time_sequence_2", "X_magnetic_field", "Y_magnetic_field"],
  errors: ["需要 Y_magnetic_field 提供Burst、任意波（supports_arbitrary）；当前 Y_magnetic_field → MFLI mfli_dev Signal Output 1（signal_output/0），不支持；改法：把 Y_magnetic_field 改接到一台 DG 通道并更新映射"],
  drives: [
    { key: "Y_magnetic_field", needs: ["burst", "arbitrary"], have: ["dc", "sine"], missing: ["burst", "arbitrary"] },
    { key: "Z_magnetic_field", needs: ["sine"], have: DG_CAPS, missing: [] },
  ],
};

export const LABELS = { dc: "直流", sine: "普通正弦", burst: "Burst", infinite_burst: "外触发无限 Burst（supports_infinite_burst）", arbitrary: "任意波（supports_arbitrary）", am: "AM 调制" };

export const REPORT: SetupTopologyReport = {
  setup_id: "default", setup_label: "王湾装置", beam_geometry: "mx", wiring_revision: "r1", issues: [], quantities: QUANTITIES, coils: COILS, capability_labels: LABELS,
  experiments: [
    { id: "lia-scan", title: "锁相扫描", runnable: true, keys: ["lockin_demod0"], errors: [], warnings: [], drives: [] },
    BLOCKED,
    { id: "t2-calibration", title: "T2 标定", runnable: true, beam_geometry: "bell-bloom", keys: ["Pump_laser_power", "Pump_modulation", "Time_sequence"],
      errors: [], warnings: ["这个实验要 Bell-Bloom 光路，「王湾装置」登记的是 Mx 光路"], drives: [] },
  ],
};

export const NOW = 1_797_650_000;
const stamp = (value: unknown, phase = "run") => ({ value, method: "set_x", timestamp: NOW - 2, phase });
const Y = [{ key: "Y_magnetic_field", label: "Y方向磁场" }];
const Z = [{ key: "Z_magnetic_field", label: "Z方向磁场" }];

export const MONITOR: MonitorResponse = {
  job: { id: "j1", kind: "experiment:rf_sensitivity_aw", status: "running", stage: "scan", setup_id: "default", started_at: null, finished_at: null },
  phase: "run", final: false, restored: false, updated_at: NOW - 1,
  devices: [{
    key: "dg1", known: true, label: "王湾z", model: "DG4000", instrument: "signal_generator", device_type: "DG4000Instrument", resource: "USB0::A", device_id: null, mappings: Z,
    entries: [
      { channel: 1, quantity: "frequency", set: stamp(5000), read: null, mappings: Z },
      { channel: 1, quantity: "amplitude", set: stamp(2.92), read: { value: 2.9199, method: "get_amplitude", timestamp: NOW - 1 }, mappings: Z },
      { channel: 1, quantity: "output", set: stamp(true), read: null, mappings: Z },
      { channel: 2, quantity: "output", set: stamp(false, "shutdown"), read: null, mappings: [] },
    ],
  }, {
    key: "mfli", known: true, label: "MFLI", model: "MFLI", instrument: "lockin_amplifier", device_type: "MFLIInstrument", resource: "127.0.0.1", device_id: "dev1", mappings: [],
    entries: [
      { channel: null, quantity: "/dev1/sigouts/0/on", set: stamp(1), read: null, mappings: Y },
      { channel: null, quantity: "/dev1/sigouts/0/offset", set: stamp(0.2), read: null, mappings: Y },
      { channel: null, quantity: "/dev1/demods/0/enable", set: stamp(1), read: null, mappings: [] },
    ],
  }],
  values: [{ key: "k0", value: 52.3, unit: "1/s", label: "K0", timestamp: NOW - 1 }],
  changes: [{ timestamp: NOW - 3, device_key: "dg1", device_label: "王湾z", device_type: "DG4000Instrument", resource: "USB0::A", device_id: null,
    channel: 1, quantity: "output", value: true, phase: "run", mappings: Z }],
  changes_dropped: 0, journal_dropped: 0, mapping_error: null,
};
