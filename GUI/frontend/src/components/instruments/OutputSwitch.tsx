import { useState } from "react";

import { changeText, type Change } from "../units";

/** 输出开关：关闭点一下就写入；打开要再确认一次，并写明以什么数值打开。 */
export function OutputSwitch({ on, openWith, busy = false, offDisabled = false, onDisabled = false, onSet }: {
  on: boolean;
  /** 打开时的数值，如「5 kHz · 0.2 Vpp」；没有能打开的数值时不传，打开按钮不可用。 */
  openWith?: string;
  busy?: boolean;
  offDisabled?: boolean;
  onDisabled?: boolean;
  onSet: (output: boolean) => void;
}) {
  /** 点「打开输出」时的数值；之后数值变了，先前的确认不再算数。 */
  const [asked, setAsked] = useState<string>();
  const canOpen = !onDisabled && Boolean(openWith);
  const asking = canOpen && asked === openWith;
  const set = (output: boolean) => { setAsked(undefined); onSet(output); };

  return <div className={`output-switch${on ? " on" : ""}`}>
    <span><i aria-hidden="true">{on ? "●" : "○"}</i>输出{on ? "开着" : "关着"}</span>
    {on && <button type="button" className="secondary" disabled={busy || offDisabled} onClick={() => set(false)}>关闭输出</button>}
    {!on && !asking && <button type="button" className="secondary" disabled={busy || !canOpen} onClick={() => setAsked(openWith)}>{busy ? "写入中…" : "打开输出"}</button>}
    {!on && asking && <div role="group" aria-label="确认打开输出">
      <p>将以 {openWith} 打开输出</p>
      <button type="button" disabled={busy} onClick={() => set(true)}>确认打开</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => setAsked(undefined)}>取消</button>
    </div>}
  </div>;
}

/** 还没写进仪器的改动；没有改动时说明与仪器一致。 */
export function PendingChanges({ changes }: { changes: Change[] }) {
  return <p className={changes.length ? "generator-pending" : "generator-synced"} role="status">
    {changes.length ? `未应用：${changes.map(changeText).join("；")}` : "与仪器一致"}
  </p>;
}
