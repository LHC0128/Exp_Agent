import { useState } from "react";

import { useSetups } from "../setups/SetupContext";
import { errorText } from "../units";
import { BEAM, type PumpState } from "./pump";
import type { BeamGeometry } from "./types";

/** Pump 详情里的光路：现在怎样泵浦、登记的是哪种光路、改完光路后更新登记。 */
export function BeamBlock({ setupId, beam, state, running }: { setupId?: string | null; beam?: BeamGeometry | null; state?: PumpState; running?: string }) {
  const { registry, update } = useSetups();
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState("");
  const save = async (next: BeamGeometry) => {
    setSaving(true); setFailure("");
    try { await update(setupId!, { beam_geometry: next }); }
    catch (reason) { setFailure(errorText(reason)); }
    finally { setSaving(false); }
  };
  return <section aria-label="光路">
    <h3>光路</h3>
    <p><strong>{beam ? BEAM[beam].name : "没登记"}</strong>{beam && `，${BEAM[beam].hint}`}</p>
    {state && <p>{state.text}：{state.hint}。</p>}
    <div className="sd-beam">{(Object.keys(BEAM) as BeamGeometry[]).filter(key => key !== beam).map(key =>
      <button type="button" className="secondary" key={key} title={BEAM[key].hint} disabled={!registry || !setupId || saving || Boolean(running)} onClick={() => void save(key)}>登记为 {BEAM[key].name}</button>)}</div>
    <p className="muted">改完实际光路再登记；只改记录，不动仪器。</p>
    {failure && <p className="alert error" role="alert">没有登记成功：{failure}</p>}
  </section>;
}
