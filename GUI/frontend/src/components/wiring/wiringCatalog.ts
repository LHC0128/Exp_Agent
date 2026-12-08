import type { DevicePortProfile, WiringObject, WiringSetting } from "./wiringTypes";

/** 端口档案与 objects 合并出的器件目录；规则与服务端解析保持一致。 */
export type CatalogDevice = {
  name: string;
  source: "profile" | "object";
  /** 规范端口写法；有分组时为「分组 / 端口名」。 */
  ports: string[];
  /** 可接受的写法到规范写法的映射；端口名在器件内唯一时才接受简写。 */
  lookup: Record<string, string>;
  /** 端口规范写法到可选模式名。 */
  portModes: Record<string, string[]>;
  /** 端口规范写法到档案记录的方向；未确认、可切换但未选模式、双向端口为 null。 */
  portDirections: Record<string, PortDirection>;
  /** 端口规范写法到「模式名 → 方向」。 */
  portModeDirections: Record<string, Record<string, PortDirection>>;
  /** 设置项名到可选值。 */
  settings: Record<string, string[]>;
};

export type PortDirection = "in" | "out" | null;

export type WiringCatalog = {
  devices: Record<string, CatalogDevice>;
  /** 按出现顺序的器件名，供下拉保持稳定顺序。 */
  order: string[];
  issues: string[];
};

export function portLabel(group: string, name: string) {
  return group.trim() ? `${group} / ${name}` : name;
}

function profileDevice(profile: DevicePortProfile): CatalogDevice {
  const ports = profile.ports ?? [];
  const labels = ports.map(port => portLabel(port.group ?? "", port.name ?? ""));
  const counts = new Map<string, number>();
  for (const port of ports) counts.set(port.name, (counts.get(port.name) ?? 0) + 1);
  const lookup: Record<string, string> = {};
  for (const label of labels) lookup[label] = label;
  ports.forEach((port, index) => {
    // 端口名在器件内唯一时才接受简写，避免歧义写法被静默接受。
    if (counts.get(port.name) === 1) lookup[port.name] ??= labels[index];
  });
  const portModes: Record<string, string[]> = {};
  const portDirections: Record<string, PortDirection> = {};
  const portModeDirections: Record<string, Record<string, PortDirection>> = {};
  ports.forEach((port, index) => {
    const modes = port.modes ?? [];
    const modeDirections: Record<string, PortDirection> = {};
    for (const mode of modes) modeDirections[mode.name] = mode.direction === "in" || mode.direction === "out" ? mode.direction : null;
    portModeDirections[labels[index]] = modeDirections;
    if (modes.length) portModes[labels[index]] = modes.map(mode => mode.name).filter(Boolean);
    const selected = modes.find(mode => mode.id === port.selected_mode);
    portDirections[labels[index]] = port.direction === "in" || port.direction === "out" ? port.direction
      : port.direction === "switchable" ? modeDirections[selected?.name ?? ""] ?? null
        : null;
  });
  return { name: profile.name, source: "profile", ports: labels, lookup, portModes, portDirections, portModeDirections, settings: {} };
}

function objectDevice(object: WiringObject): CatalogDevice {
  const ports = object.ports ?? [];
  const lookup: Record<string, string> = {};
  for (const port of ports) lookup[port] = port;
  for (const port of ports) {
    const separator = port.indexOf(" / ");
    if (separator < 0) continue;
    const bare = port.slice(separator + 3);
    // 与服务端一致：去掉分组前缀的简写在器件内唯一时才接受。
    if (ports.filter(other => other.endsWith(` / ${bare}`)).length === 1) lookup[bare] ??= port;
  }
  const settings: Record<string, string[]> = {};
  for (const spec of object.settings ?? []) settings[spec.name] = [...spec.options];
  return { name: object.name, source: "object", ports: [...ports], lookup, portModes: {}, portDirections: {}, portModeDirections: {}, settings };
}

/**
 * 端口在当前方案里的方向：方案设置里选定的模式优先，其次是档案记录。
 * 未建档器件没有方向信息，返回 null。
 */
export function portDirection(device: CatalogDevice | undefined, port: string, settings: readonly WiringSetting[]): PortDirection {
  if (!device) return null;
  const canonical = device.lookup[port] ?? port;
  const override = settings.find(setting => setting.device === device.name && (device.lookup[setting.item] ?? setting.item) === canonical);
  if (override) {
    const modeDirection = device.portModeDirections[canonical]?.[override.value];
    if (modeDirection) return modeDirection;
  }
  return device.portDirections[canonical] ?? null;
}

export function buildCatalog(profiles: DevicePortProfile[], objects: WiringObject[]): WiringCatalog {
  const devices: Record<string, CatalogDevice> = {};
  const order: string[] = [];
  const issues: string[] = [];
  for (const profile of profiles ?? []) {
    const device = profileDevice(profile);
    if (devices[device.name]) {
      issues.push(`器件名「${device.name}」在端口档案中重复，无法按名字引用。`);
      continue;
    }
    devices[device.name] = device;
    order.push(device.name);
  }
  for (const object of objects ?? []) {
    if (devices[object.name]) {
      issues.push(`器件名「${object.name}」与端口档案或已有器件重名，无法按名字引用。`);
      continue;
    }
    devices[object.name] = objectDevice(object);
    order.push(object.name);
  }
  return { devices, order, issues };
}

/** 把写法改写成规范端口名；目录里没有该器件或端口时原样返回，由服务端报告问题。 */
export function resolvePort(catalog: WiringCatalog, device: string, port: string): string {
  return catalog.devices[device]?.lookup[port] ?? port;
}

/** 可作为设置项的候选项：端口档案里带模式的端口，objects 里声明的设置项。 */
export function settingItems(device: CatalogDevice | undefined): string[] {
  if (!device) return [];
  const ports = device.ports.filter(port => device.portModes[port]?.length);
  return [...ports, ...Object.keys(device.settings)];
}

/** 设置项的候选取值；端口取模式名，设置项取声明的选项。 */
export function settingOptions(device: CatalogDevice | undefined, item: string): string[] {
  if (!device || !item) return [];
  const port = device.lookup[item];
  if (port !== undefined) return device.portModes[port] ?? [];
  return device.settings[item] ?? [];
}
