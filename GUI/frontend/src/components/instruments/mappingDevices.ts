import type { DeviceConfig, EndpointKind, PhysicalMappingConfig, PhysicalMappingsDocument } from "../../types/api";

/** 物理量键别名 → 本名，与后端 instrument_config.MAPPING_KEY_ALIASES 一致；别名不单独显示。 */
export const MAPPING_KEY_ALIASES: Record<string, string> = { rf_coil: "Y_magnetic_field" };
/** 锁相各型号主信号输出个数，与后端 instrument_config._LOCKIN_SIGNAL_OUTPUTS 一致。 */
const LOCKIN_SIGNAL_OUTPUTS: Record<string, number> = { MFLI: 1, HF2: 2 };

export function endpointLabel(kind: string, index: number) {
  if (kind === "demod") return `Demod ${index}`;
  if (kind === "laser_channel") return `Laser ${index}`;
  if (kind === "signal_output") return `Signal Output ${index + 1}`;
  return `CH${index}`;
}

/** 设备类型可选的端点类型；锁相放大器既可作解调读出，也可用信号输出驱动线圈。 */
export function endpointKinds(instrument: string): EndpointKind[] {
  if (instrument === "lockin_amplifier") return ["demod", "signal_output"];
  if (instrument === "toptica_dlc_pro") return ["laser_channel"];
  return ["channel"];
}

/** 设备在该端点类型下可选的索引：信号输出按型号的输出个数，其余按设备库 capabilities.channels。 */
export function endpointIndices(device: DeviceConfig | undefined, kind: string): number[] {
  if (!device) return [];
  if (kind === "signal_output") {
    return Array.from({ length: LOCKIN_SIGNAL_OUTPUTS[device.model.toUpperCase()] ?? 0 }, (_, index) => index);
  }
  return (device.capabilities.channels as number[] | undefined) || [];
}

/** 列表显示的映射条目 ``[显示键, 文件中的键, 配置]``：本名已登记时隐藏别名，只登记别名时按本名显示。 */
export function visibleMappings(mapping: Record<string, PhysicalMappingConfig>) {
  return Object.entries(mapping).flatMap(([key, config]) => {
    const canonical = MAPPING_KEY_ALIASES[key] ?? key;
    return canonical !== key && mapping[canonical] ? [] : [[canonical, key, config] as const];
  });
}

/** 与 key 绑定同一端点的别名条目（后端要求别名与本名端点一致）。 */
export function aliasKeys(document: PhysicalMappingsDocument, key: string) {
  return Object.keys(document.mapping).filter(member => member !== key && MAPPING_KEY_ALIASES[member] === key);
}

export function deviceOptionLabel(device: DeviceConfig) {
  const serial = device.connection.serial_number || device.connection.device_id
    || (device.resource?.toUpperCase().startsWith("USB") ? device.resource.split("::")[3] : "");
  const address = device.resource || `${device.connection.host || ""}:${device.connection.port || ""}`;
  return `${device.label} · ${device.model} · ${address}${serial ? ` · ${serial}` : ""}`;
}

export function linkedMappingKeys(document: PhysicalMappingsDocument, key: string) {
  const members = new Set([key]);
  const groups = [...Object.values(document.constraints.colocation_groups),
    ...Object.values(document.constraints.shared_channel_groups)];
  let changed = true;
  while (changed) {
    changed = false;
    for (const group of groups) {
      if (!group.some(member => members.has(member))) continue;
      for (const member of group) {
        if (!members.has(member)) { members.add(member); changed = true; }
      }
    }
  }
  for (const member of [...members]) aliasKeys(document, member).forEach(alias => members.add(alias));
  return [...members];
}

export function switchMappingDevice(
  document: PhysicalMappingsDocument, devices: Record<string, DeviceConfig>, keys: string[], deviceId: string,
) {
  const device = devices[deviceId];
  for (const key of keys) {
    const mapping = document.mapping[key];
    if (!mapping) throw new Error(`组成员“${key}”不是已存在的物理量键`);
    if (!device || device.instrument !== mapping.instrument) {
      throw new Error(`目标设备不支持物理量 ${key} 的设备类型`);
    }
    if (mapping.endpoint && !endpointIndices(device, mapping.endpoint.kind).includes(mapping.endpoint.index)) {
      throw new Error(`设备 ${device.label} 缺少 ${key} 所需的 ${endpointLabel(mapping.endpoint.kind, mapping.endpoint.index)}，整组未切换`);
    }
  }
  const next = structuredClone(document);
  for (const key of keys) next.mapping[key].device_id = deviceId;
  return next;
}
