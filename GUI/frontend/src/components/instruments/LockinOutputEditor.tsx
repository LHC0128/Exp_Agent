import { useEffect, useState } from "react";

import { api } from "../../api";
import type { ControlRoute, ControlTargetResponse, LockinOutputSnapshot } from "../../types/api";
import { Field } from "../FormFields";
import { Status } from "../Status";
import { errorText, formatSi, trim, type Change } from "../units";
import { OutputSwitch, PendingChanges } from "./OutputSwitch";

type Mode = "sine" | "dc";
type Draft = { mode: Mode; frequency: string; amplitude: string; offset: string };
type OutputSettings = { output?: boolean; offset_v?: number; frequency_hz?: number; amplitude_vpp?: number };

const MODES: Array<[Mode, string]> = [["sine", "正弦"], ["dc", "直流"]];
const modeName = (mode: Mode) => mode === "sine" ? "正弦" : "直流";

/** 回读电压带单精度尾数，取 6 位有效数字；频率留 10 位。 */
const VOLT_DIGITS = 6;
const HZ_DIGITS = 10;
const hz = (value: number | null) => value === null ? "未填" : formatSi(value, "Hz", HZ_DIGITS);
const volts = (value: number | null, unit = "V") => value === null ? "未填" : formatSi(value, unit, VOLT_DIGITS);

/** 空值与非数值返回 null。 */
function parse(text: string): number | null {
  const value = Number(text);
  return text.trim() && Number.isFinite(value) ? value : null;
}

/** 回读转成表单：有正在用的正弦分量按正弦，否则偏置非 0 按直流，都没有按正弦。 */
function draftOf(snapshot: LockinOutputSnapshot): Draft {
  const active = snapshot.mixers.find(mixer => mixer.enabled && mixer.amplitude_peak_v !== 0);
  const mixer = active ?? snapshot.mixers.find(item => item.index === 1) ?? snapshot.mixers[0];
  return {
    mode: active || snapshot.offset_v === 0 ? "sine" : "dc",
    frequency: mixer ? trim(mixer.frequency_hz, HZ_DIGITS) : "",
    amplitude: trim(snapshot.amplitude_vpp, VOLT_DIGITS),
    offset: trim(snapshot.offset_v, VOLT_DIGITS),
  };
}

const valuesOf = (draft: Draft) => ({
  frequency: parse(draft.frequency), amplitude: parse(draft.amplitude), offset: parse(draft.offset),
});

/** 数值框：单位写在框内，改动后高亮。 */
function Param({ label, unit, value, dirty, disabled, onChange }: {
  label: string; unit: string; value: string; dirty: boolean; disabled: boolean;
  onChange: (value: string) => void;
}) {
  return <div className={`generator-param${dirty ? " dirty" : ""}`}>
    <div className="generator-param-input">
      <Field label={label} type="text" value={value} disabled={disabled} onChange={onChange} />
      <span className="generator-unit">{unit}</span>
    </div>
  </div>;
}

/** 映射为物理量的锁相信号输出（线圈驱动）：写正弦或直流、开关输出，写后回读。 */
export function LockinOutputEditor({ snapshot, route, limitText, onSaved, onError }: {
  snapshot: LockinOutputSnapshot;
  route: ControlRoute;
  limitText?: string;
  onSaved: (value: ControlTargetResponse) => void;
  onError: (reason: unknown) => void;
}) {
  const [draft, setDraft] = useState(() => draftOf(snapshot));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => setDraft(draftOf(snapshot)), [snapshot]);

  const send = async (settings: OutputSettings) => {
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
    } catch (reason) { setError(errorText(reason)); onError(reason); } finally { setBusy(false); }
  };

  const saved = draftOf(snapshot);
  const was = valuesOf(saved);
  const now = valuesOf(draft);
  const edit = (patch: Partial<Draft>) => setDraft(current => ({ ...current, ...patch }));
  const readOnly = !snapshot.writable;
  const disabled = busy || readOnly;
  const sine = draft.mode === "sine";

  const dirty = {
    mode: draft.mode !== saved.mode,
    frequency: now.frequency !== was.frequency,
    amplitude: now.amplitude !== was.amplitude,
    offset: now.offset !== was.offset,
  };
  const changes: Change[] = [
    ...(dirty.mode ? [{ name: "波形", from: modeName(saved.mode), to: modeName(draft.mode) }] : []),
    ...(sine && dirty.frequency ? [{ name: "频率", from: hz(was.frequency), to: hz(now.frequency) }] : []),
    ...(sine && dirty.amplitude ? [{ name: "幅度", from: volts(was.amplitude, "Vpp"), to: volts(now.amplitude, "Vpp") }] : []),
    ...(dirty.offset ? [{ name: sine ? "偏置" : "电平", from: volts(was.offset), to: volts(now.offset) }] : []),
  ];

  /** 不能写入的原因；电压是否超限由后端判断。 */
  const problem = () => {
    if (now.offset === null) return `${sine ? "偏置" : "电平"}要填数值。`;
    if (!sine) return now.offset !== 0 ? "" : snapshot.enabled ? "要输出 0 V，请用「关闭输出」。" : "电平为 0 V，没有可打开的输出。";
    if (now.frequency === null || now.frequency <= 0) return "频率要大于 0。";
    if (now.frequency > snapshot.max_frequency_hz) return `频率最高 ${hz(snapshot.max_frequency_hz)}。`;
    if (now.amplitude === null || now.amplitude <= 0) return "幅度要大于 0。";
    return "";
  };
  const blocked = problem();
  const dcWhileOff = !sine && !snapshot.enabled;

  const settings = (): OutputSettings => sine
    ? { frequency_hz: now.frequency!, amplitude_vpp: now.amplitude!, offset_v: now.offset! } : { offset_v: now.offset! };
  const openWith = sine
    ? `${hz(now.frequency)} · ${volts(now.amplitude, "Vpp")}${now.offset ? ` · 偏置 ${volts(now.offset)}` : ""}`
    : `直流 ${volts(now.offset)}`;

  return <>
    <div className="workspace-head"><div><Status tone={snapshot.enabled ? "work" : "ok"}>{snapshot.enabled ? "OUTPUT ON" : "OUTPUT OFF"}</Status><h2>{snapshot.label}</h2><p>{snapshot.model} · Signal Output {snapshot.output_index + 1}</p></div></div>
    {error && <div className="alert error">{error}</div>}
    <section className="panel generator-panel" aria-label={`Signal Output ${snapshot.output_index + 1}`}>
      <OutputSwitch on={snapshot.enabled} openWith={blocked ? undefined : openWith} busy={busy}
        offDisabled={readOnly} onDisabled={readOnly}
        onSet={output => void send(output ? { ...settings(), output } : { output })} />
      {readOnly && <div className="alert">
        {`只读：${snapshot.model === "MFLI" ? `安全限值未登记完整（${snapshot.safety_keys.join("、")}）` : "驱动层只支持 MFLI 信号输出"}。`}
      </div>}
      <div className={`generator-segment${dirty.mode ? " dirty" : ""}`} role="radiogroup" aria-label="波形">
        {MODES.map(([mode, label]) => (
          <button key={mode} type="button" role="radio" aria-checked={draft.mode === mode} className={draft.mode === mode ? "active" : ""}
            disabled={disabled} onClick={() => edit({ mode })}>{label}</button>
        ))}
      </div>
      <div className="generator-params">
        {sine && <>
          <Param label="频率" unit="Hz" value={draft.frequency} dirty={dirty.frequency}
            disabled={disabled} onChange={frequency => edit({ frequency })} />
          <Param label="幅度" unit="Vpp" value={draft.amplitude} dirty={dirty.amplitude}
            disabled={disabled} onChange={amplitude => edit({ amplitude })} />
        </>}
        <Param label={sine ? "偏置" : "电平"} unit="V" value={draft.offset} dirty={dirty.offset}
          disabled={disabled} onChange={offset => edit({ offset })} />
      </div>
      {sine && snapshot.shared_demods.length > 0 && <p className="lockin-output-note">
        改频率会同时改锁相读出（{snapshot.shared_demods.map(index => `Demod ${index + 1}`).join("、")}）的参考频率，因为用的是同一个振荡器。
      </p>}
      {limitText && <p className="lockin-output-note">限值 {limitText}{sine && "，偏置 ± 幅度的一半都要在内"}</p>}
      {!readOnly && (blocked || dcWhileOff) && <p className="lockin-output-note">{blocked || "输出关着，打开时一并写入。"}</p>}
      {snapshot.enabled && changes.length > 0 && !blocked && <p className="lockin-output-note">写入时输出会短暂关断，写完再打开。</p>}
      <div className="generator-footer">
        <PendingChanges changes={changes} />
        <div className="generator-footer-actions">
          <button type="button" className="secondary" disabled={busy || !changes.length} onClick={() => setDraft(saved)}>撤销</button>
          <button type="button" disabled={disabled || !changes.length || Boolean(blocked) || dcWhileOff}
            onClick={() => void send(settings())}>{busy ? "应用中…" : "应用并回读"}</button>
        </div>
      </div>
      <details className="generator-advanced">
        <summary>回读明细</summary>
        <p className="lockin-output-note">
          量程 {volts(snapshot.range_v)}{snapshot.autorange ? "（自动）" : ""} · 负载 {snapshot.load} · {snapshot.differential ? "差分" : "单端"}{snapshot.add ? " · 叠加外部输入" : ""}
          {snapshot.mod_enabled !== null && ` · MF-MOD ${snapshot.mod_enabled ? "开" : "关"}`}
        </p>
        {snapshot.mixers.map(mixer => <p className="lockin-output-note" key={mixer.index}>
          混频分量 {mixer.index + 1} {mixer.enabled ? "开" : "关"} · {volts(2 * mixer.amplitude_peak_v, "Vpp")} · 振荡器 {mixer.oscillator + 1}（{hz(mixer.frequency_hz)}）
        </p>)}
        <p className="lockin-output-note">限值取 {snapshot.safety_keys.join(" 与 ")} 的交集</p>
      </details>
    </section>
  </>;
}
