import { useEffect, useState } from "react";

import { api } from "../../api";
import type { ControlRoute, ControlTargetResponse, LockinOutputSnapshot } from "../../types/api";
import { Field } from "../FormFields";
import { Status } from "../Status";

const formatNumber = (value: number) => Number(value.toPrecision(6)).toString();

/** 映射为物理量的锁相信号输出（线圈驱动）：回读开关、偏置、幅度与频率，只写直流偏置与关闭输出。 */
export function LockinOutputEditor({ snapshot, route, limitText, onSaved, onError }: {
  snapshot: LockinOutputSnapshot;
  route: ControlRoute;
  limitText?: string;
  onSaved: (value: ControlTargetResponse) => void;
  onError: (reason: unknown) => void;
}) {
  const [offset, setOffset] = useState(snapshot.offset_v);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => setOffset(snapshot.offset_v), [snapshot]);

  const apply = async (settings: { offset_v?: number; output?: boolean }) => {
    setBusy(true); setError("");
    try {
      onSaved(await api<ControlTargetResponse>(
        `/api/control-targets/${encodeURIComponent(route.mappingKey)}/lockin-output`,
        { method: "PUT", body: JSON.stringify({
          device_library_revision: route.deviceLibraryRevision,
          physical_mapping_revision: route.physicalMappingRevision,
          settings,
        }) },
      ));
    } catch (reason) { setError(String(reason)); onError(reason); } finally { setBusy(false); }
  };

  const active = snapshot.mixers.filter(mixer => mixer.enabled && mixer.amplitude_peak_v !== 0);
  const readOnly = !snapshot.writable;
  return <>
    <div className="workspace-head"><div><Status tone={snapshot.enabled ? "work" : "ok"}>{snapshot.enabled ? "OUTPUT ON" : "OUTPUT OFF"}</Status><h2>{snapshot.label}</h2><p>{snapshot.model} · Signal Output {snapshot.output_index + 1}</p></div></div>
    {error && <div className="alert error">{error}</div>}
    <section className="panel">
      <div className="panel-head"><div><small>{snapshot.model} SIGNAL OUTPUT {snapshot.output_index + 1}</small><h3>输出 {snapshot.enabled ? "开" : "关"} · 偏置 {formatNumber(snapshot.offset_v)} V</h3></div></div>
      <p>
        量程 {formatNumber(snapshot.range_v)} V{snapshot.autorange ? "（自动）" : ""} · {snapshot.load} · {snapshot.differential ? "差分" : "单端"}{snapshot.add ? " · 叠加外部输入" : ""}
        {snapshot.mod_enabled !== null && ` · MF-MOD ${snapshot.mod_enabled ? "开" : "关"}`}
      </p>
      <p>
        {active.length
          ? `正弦 ${formatNumber(snapshot.amplitude_vpp)} Vpp · ${active.map(mixer => `${formatNumber(mixer.frequency_hz)} Hz（振荡器 ${mixer.oscillator}，混频 ${mixer.index}）`).join("、")}`
          : "无正弦分量（只有直流偏置）"}
      </p>
      <div className="form-grid">
        <Field label="直流偏置 (V)" value={offset} disabled={busy || readOnly} onChange={setOffset} />
      </div>
      <div className="alert">
        {readOnly
          ? `只读：${snapshot.model === "MFLI" ? `安全限值未登记完整（${snapshot.safety_keys.join("、")}）` : "驱动层只支持 MFLI 信号输出"}。`
          : `限值${limitText ? ` ${limitText}` : ""}，取 ${snapshot.safety_keys.join(" 与 ")} 的交集。写入直流偏置会关闭全部正弦分量；非零偏置开启输出，0 V 关闭输出。`}
      </div>
      <div className="panel-actions">
        <button disabled={busy || readOnly} onClick={() => void apply({ offset_v: offset })}>{busy ? "应用中…" : offset === 0 ? "归零并关闭输出" : "应用直流并开启输出"}</button>
        <button className="secondary" disabled={busy || readOnly || !snapshot.enabled} onClick={() => void apply({ output: false })}>关闭输出</button>
      </div>
    </section>
  </>;
}
