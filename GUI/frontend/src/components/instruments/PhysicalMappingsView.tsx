import { useEffect, useRef, useState } from "react";

import { api } from "../../api";
import { useSetups } from "../setups/SetupContext";
import {
  aliasKeys, deviceOptionLabel, endpointIndices, endpointKinds, endpointLabel, linkedMappingKeys,
  MAPPING_KEY_ALIASES, switchMappingDevice, visibleMappings,
} from "./mappingDevices";
import type {
  DeviceLibraryDocument,
  EndpointKind,
  MappingConstraints,
  PhysicalMappingConfig,
  PhysicalMappingsDocument as MappingDocument,
} from "../../types/api";

type PhysicalMappingsDocument = MappingDocument & { setup_id: string; setup_label: string };
const clone = <T,>(value: T): T => structuredClone(value);
const ENDPOINT_KIND_LABELS: Record<EndpointKind, string> = {
  channel: "通道", demod: "解调读出", laser_channel: "激光通道", signal_output: "信号输出",
};

/** 读出锁相全系统一台，在设备库统一切换；signal_output 端点是线圈驱动接线，可逐行改设备。 */
function readoutLockin(config: PhysicalMappingConfig) {
  return config.instrument === "lockin_amplifier" && config.endpoint?.kind !== "signal_output";
}

export function PhysicalMappingsView() {
  const { setupEpoch } = useSetups();
  const currentEpoch = useRef(setupEpoch);
  currentEpoch.current = setupEpoch;
  const loadSequence = useRef(0);
  const [document, setDocument] = useState<PhysicalMappingsDocument>();
  const [library, setLibrary] = useState<DeviceLibraryDocument>();
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [newKey, setNewKey] = useState("");
  const [newInstrument, setNewInstrument] = useState("signal_generator");
  const [newDeviceId, setNewDeviceId] = useState("");
  const [newEndpointKind, setNewEndpointKind] = useState<EndpointKind>("channel");
  const [newEndpointIndex, setNewEndpointIndex] = useState("");
  const [newDescription, setNewDescription] = useState("");

  const load = async () => {
    const sequence = ++loadSequence.current;
    const epoch = currentEpoch.current;
    setDocument(undefined); setLibrary(undefined); setError("");
    try {
      const [mappings, devices] = await Promise.all([
        api<PhysicalMappingsDocument>("/api/physical-mappings"),
        api<DeviceLibraryDocument>("/api/device-library"),
      ]);
      if (sequence !== loadSequence.current || epoch !== currentEpoch.current) return;
      setDocument(mappings);
      setLibrary(devices);
    } catch (reason) {
      if (sequence === loadSequence.current && epoch === currentEpoch.current) setError(String(reason));
    }
  };
  useEffect(() => { void load(); return () => { loadSequence.current += 1; }; }, [setupEpoch]);

  const updateMapping = (key: string, update: Partial<PhysicalMappingConfig>) => {
    if (!document) return;
    const next = clone(document);
    // 别名与本名必须绑定同一端点，隐藏的别名条目随本名一起改。
    for (const member of [key, ...aliasKeys(document, key)]) next.mapping[member] = { ...next.mapping[member], ...update };
    setDocument(next);
  };
  const updateEndpointKind = (key: string, kind: EndpointKind) => {
    const config = document?.mapping[key];
    if (!config || !library) return;
    const [index] = endpointIndices(library.devices[config.device_id], kind);
    if (index === undefined) { setError(`设备 ${config.device_id} 没有可用的 ${ENDPOINT_KIND_LABELS[kind]}`); return; }
    updateMapping(key, { endpoint: { kind, index } });
    setError("");
  };
  const switchDevice = (key: string, deviceId: string) => {
    if (!document || !library) return;
    try {
      setDocument({ ...document, ...switchMappingDevice(document, library.devices, linkedMappingKeys(document, key), deviceId) });
      setError("");
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
  };
  const updateGroup = (kind: keyof MappingConstraints, name: string, value: string) => {
    if (!document) return;
    const next = clone(document);
    next.constraints[kind][name] = value.split(",").map((item) => item.trim()).filter(Boolean);
    setDocument(next);
  };
  const addGroup = (kind: keyof MappingConstraints) => {
    if (!document) return;
    const next = clone(document);
    let index = 1;
    while (next.constraints[kind][`group_${index}`]) index += 1;
    next.constraints[kind][`group_${index}`] = [];
    setDocument(next);
  };
  const removeGroup = (kind: keyof MappingConstraints, name: string) => {
    if (!document) return;
    const next = clone(document);
    delete next.constraints[kind][name];
    setDocument(next);
  };
  const addMapping = () => {
    if (!document || !library) return;
    const key = newKey.trim();
    if (!key) { setError("请填写物理量键名"); return; }
    if (MAPPING_KEY_ALIASES[key]) { setError(`${key} 是 ${MAPPING_KEY_ALIASES[key]} 的别名，不单独建映射`); return; }
    if (document.mapping[key]) { setError(`物理量 ${key} 已存在`); return; }
    const device = library.devices[newDeviceId];
    if (!device) { setError("请选择设备"); return; }
    const endpointIndex = Number(newEndpointIndex);
    const endpoint = newEndpointIndex !== "" && Number.isFinite(endpointIndex) && endpointIndex >= 0
      ? { kind: newEndpointKind, index: endpointIndex }
      : undefined;
    const next = clone(document);
    next.mapping[key] = {
      instrument: newInstrument,
      device_id: newDeviceId,
      label: key,
      description: newDescription.trim(),
      ...(endpoint ? { endpoint } : {}),
    };
    setDocument(next);
    setNewKey(""); setNewDeviceId(""); setNewEndpointIndex(""); setNewDescription("");
    setError("");
  };
  const save = async () => {
    if (!document || !library) return;
    const mappingKeys = new Set(Object.keys(document.mapping));
    for (const member of Object.values(document.constraints.shared_channel_groups).flat()) {
      if (!mappingKeys.has(member)) {
        setError(`共享通道组成员“${member}”不是已存在的物理量键`);
        return;
      }
    }
    for (const member of Object.values(document.constraints.colocation_groups).flat()) {
      if (!mappingKeys.has(member)) {
        setError(`同机组成员“${member}”不是已存在的物理量键`);
        return;
      }
    }
    const epoch = currentEpoch.current;
    setSaving(true);
    setError("");
    try {
      const result = await api<PhysicalMappingsDocument>("/api/physical-mappings", {
        method: "PUT",
        body: JSON.stringify({
          base_revision: document.revision,
          mapping: document.mapping,
          constraints: document.constraints,
        }),
      });
      if (epoch === currentEpoch.current) setDocument(result);
    } catch (reason) {
      if (epoch === currentEpoch.current) setError(String(reason));
    } finally {
      setSaving(false);
    }
  };

  if (!document || !library) return <div className="empty">{error ? <p className="alert error" role="alert">{error}<button className="secondary" onClick={() => void load()}>重新加载</button></p> : <p>正在读取物理量映射…</p>}</div>;
  return (
    <div className="config-view">
      <div className="config-toolbar">
        <div><h2>物理量映射</h2><p className="setup-editing-label">正在编辑：{document.setup_label}</p><p>修订 {document.revision.slice(0, 10)}</p></div>
        <div><button className="secondary" onClick={() => void load()}>重新加载</button><button onClick={() => void save()} disabled={saving}>{saving ? "正在保存…" : "保存全部映射"}</button></div>
      </div>
      {error && <div className="alert error">{error}</div>}
      <p className="muted">USB 与网络设备统一选择；切换设备会联动同机组和共享通道组，保留通道号，保存全部映射后生效。信号源通道可在不同实验中复用，同一次实验独立使用的物理量不能占用同一通道。</p>
      <section className="mapping-add">
        <div className="section-head"><h3>新增物理量</h3></div>
        <div className="mapping-add-form">
          <label><span>物理量键</span><input value={newKey} placeholder="例如 probe_detuning" onChange={(event) => setNewKey(event.target.value)} /></label>
          <label><span>设备类型</span><select value={newInstrument} onChange={(event) => { setNewInstrument(event.target.value); setNewDeviceId(""); setNewEndpointKind(endpointKinds(event.target.value)[0]); setNewEndpointIndex(""); }}>
            <option value="signal_generator">信号发生器</option>
            <option value="gs200">Yokogawa GS200</option>
            <option value="keithley_6221">Keithley 6221</option>
            <option value="sds_acquisition">示波器</option>
            <option value="lockin_amplifier">锁相放大器（HF2 / MFLI）</option>
            <option value="tec_controller">TEC</option>
            <option value="toptica_dlc_pro">DLC pro</option>
          </select></label>
          <label><span>设备</span><select value={newDeviceId} onChange={(event) => { setNewDeviceId(event.target.value); setNewEndpointIndex(""); }}>
            <option value="">选择设备</option>
            {Object.entries(library.devices)
              .filter(([, device]) => device.instrument === newInstrument)
              .map(([id, device]) => <option key={id} value={id}>{deviceOptionLabel(device)}</option>)}
          </select></label>
          {endpointKinds(newInstrument).length > 1 && <label><span>端点类型</span><select value={newEndpointKind} onChange={(event) => { setNewEndpointKind(event.target.value as EndpointKind); setNewEndpointIndex(""); }}>
            {endpointKinds(newInstrument).map((kind) => <option key={kind} value={kind}>{ENDPOINT_KIND_LABELS[kind]}</option>)}
          </select></label>}
          <label><span>端点（可选）</span><select value={newEndpointIndex} onChange={(event) => setNewEndpointIndex(event.target.value)}>
            <option value="">设备级</option>
            {endpointIndices(library.devices[newDeviceId], newEndpointKind).map((index) => (
              <option key={index} value={index}>{endpointLabel(newEndpointKind, index)}</option>
            ))}
          </select></label>
          <label><span>说明</span><input value={newDescription} onChange={(event) => setNewDescription(event.target.value)} /></label>
          <button className="secondary" onClick={addMapping}>添加物理量</button>
        </div>
      </section>
      <div className="mapping-table">
        <div className="mapping-row mapping-header"><span>物理量</span><span>设备</span><span>端点</span><span>说明</span></div>
        {visibleMappings(document.mapping).map(([name, key, config]) => {
          const candidates = Object.entries(library.devices).filter(([, device]) => device.instrument === config.instrument);
          const selected = library.devices[config.device_id];
          const kinds = endpointKinds(config.instrument);
          const indices = config.endpoint ? endpointIndices(selected, config.endpoint.kind) : [];
          return (
            <div className="mapping-row" key={key}>
              <div><strong>{config.label || name}</strong><small>{name}</small></div>
              <select aria-label={`${name} 设备`} value={config.device_id} disabled={readoutLockin(config)} title={readoutLockin(config) ? "读出锁相在设备库的锁相放大器卡片中统一切换" : undefined} onChange={event => switchDevice(key, event.target.value)}>
                {candidates.map(([id, device]) => <option value={id} key={id}>{deviceOptionLabel(device)}</option>)}
              </select>
              {config.endpoint ? (
                <span className="mapping-endpoint">
                  {kinds.length > 1 && <select aria-label={`${name} 端点类型`} value={config.endpoint.kind} onChange={(event) => updateEndpointKind(key, event.target.value as EndpointKind)}>
                    {kinds.map((kind) => <option value={kind} key={kind}>{ENDPOINT_KIND_LABELS[kind]}</option>)}
                  </select>}
                  <select aria-label={`${name} 端点`} value={config.endpoint.index} onChange={(event) => updateMapping(key, { endpoint: { ...config.endpoint!, index: Number(event.target.value) } })}>
                    {indices.map((index) => <option value={index} key={index}>{endpointLabel(config.endpoint!.kind, index)}</option>)}
                  </select>
                </span>
              ) : <span className="muted">无端点</span>}
              <p>{config.description || ""}</p>
            </div>
          );
        })}
      </div>
      {(["shared_channel_groups", "colocation_groups"] as const).map((kind) => (
        <section className="constraint-section" key={kind}>
          <div className="section-head"><h3>{kind === "shared_channel_groups" ? "共享通道组" : "同机组"}</h3><button className="secondary" onClick={() => addGroup(kind)}>新增组</button></div>
          {Object.entries(document.constraints[kind]).map(([name, members]) => (
            <div className="constraint-row" key={name}><strong>{name}</strong><input value={members.join(", ")} onChange={(event) => updateGroup(kind, name, event.target.value)} /><button className="icon-button" title="删除组" onClick={() => removeGroup(kind, name)}>×</button></div>
          ))}
        </section>
      ))}
    </div>
  );
}
