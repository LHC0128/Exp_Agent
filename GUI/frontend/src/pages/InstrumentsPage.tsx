import { useEffect, useRef } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { ControlTargetEditor, limitText, WriteError } from "../components/instruments/ControlTargetEditor";
import { DeviceLibraryView } from "../components/instruments/DeviceLibraryView";
import { endpointLabel } from "../components/instruments/mappingDevices";
import { PhysicalMappingsView } from "../components/instruments/PhysicalMappingsView";
import { useControlTargets } from "../components/instruments/useControlTargets";
import { useJobActivity } from "../components/JobActivity";
import { PageHead } from "../components/PageHead";
import { SetupsView } from "../components/setups/SetupsView";

function DeviceControlView({ focusKey }: { focusKey: string | null }) {
  const controls = useControlTargets();
  const { catalog, snapshots, readAt, targetErrors, error, busyKey, readingAll, busy } = controls;
  const { hardwareBusy } = useJobActivity();
  const grid = useRef<HTMLDivElement>(null);
  // 从装置拓扑页点进来时直接翻到那一路。
  useEffect(() => {
    if (catalog && focusKey) grid.current?.querySelector(`[data-key="${CSS.escape(focusKey)}"]`)?.scrollIntoView?.({ block: "center" });
  }, [catalog, focusKey]);
  return (
    <>
      <div className="config-toolbar control-toolbar"><div><h2>设备控制</h2><p>物理量设置总览</p></div><button onClick={() => void controls.readAll()} disabled={!catalog || busy || hardwareBusy}>{readingAll ? "正在读取全部…" : hardwareBusy ? "其他硬件任务运行中" : "连接并读取全部"}</button></div>
      {error && <div className="alert error">{error}</div>}
      {hardwareBusy && <div className="alert">其他硬件任务正在运行，设备读取与写入暂不可用。</div>}
      <div className="control-target-grid" ref={grid}>
        {catalog?.targets.map((target) => {
          const snapshot = snapshots[target.mapping_key];
          const endpoint = target.endpoint ? target.endpoint.kind === "channel" ? `CH${target.endpoint.index}`
            : target.endpoint.kind === "signal_output" ? endpointLabel(target.endpoint.kind, target.endpoint.index)
            : `${target.endpoint.kind}${target.endpoint.index}` : "设备级";
          // 已读取的信号源由编辑器状态条显示安全范围，读取时间并入副标题。
          const compactGenerator = Boolean(snapshot) && (snapshot.type === "DG4000" || snapshot.type === "DG900");
          return <article className={`control-target-card kind-${target.kind}${snapshot ? " has-snapshot" : ""}`} key={target.mapping_key} data-key={target.mapping_key}>
            <header><div><h3>{target.label}</h3><small>{target.model} · {endpoint}{compactGenerator && readAt[target.mapping_key] ? ` · 读取于 ${new Date(readAt[target.mapping_key]).toLocaleTimeString()}` : ""}</small></div><button onClick={() => void controls.read(target)} disabled={busy || hardwareBusy}>{busyKey === target.mapping_key ? "读取中…" : "读取"}</button></header>
            {!compactGenerator && limitText(target) && <div className="target-limit">{limitText(target)}</div>}
            <WriteError target={target.mapping_key} controls={controls} />
            {targetErrors[target.mapping_key] && <div className="target-read-error">{targetErrors[target.mapping_key]}</div>}
            {target.mapping_key === "Z_magnetic_field" && <Link to="/tools#z-arbitrary-control">Z 任意波控制：预览、加载与触发 →</Link>}
            {!compactGenerator && readAt[target.mapping_key] && <small className="read-time">{new Date(readAt[target.mapping_key]).toLocaleTimeString()}</small>}
            {snapshot ? <div className="target-editor"><ControlTargetEditor target={target} snapshot={snapshot} controls={controls} /></div> : <div className="target-unread">未读取</div>}
          </article>;
        })}
      </div>
    </>
  );
}

type InstrumentView = "mapping" | "library" | "control" | "setups";

export function InstrumentsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedView = searchParams.get("view");
  const view: InstrumentView = requestedView === "mapping" || requestedView === "library" || requestedView === "setups" ? requestedView : "control";
  const setView = (next: InstrumentView) => setSearchParams(current => { current.set("view", next); return current; });
  return (
    <>
      <PageHead eyebrow="INSTRUMENTS" title="仪器控制" description="管理物理量绑定、设备资源和实时参数。" action={<div style={{ display: "flex", flexWrap: "wrap", gap: 16 }}><Link to="/instruments/ports">设备端口建档</Link><Link to="/topology">装置拓扑</Link></div>} />
      <div className="instrument-tabs" role="tablist">
        <button className={view === "mapping" ? "active" : ""} onClick={() => setView("mapping")}>物理量映射</button>
        <button className={view === "library" ? "active" : ""} onClick={() => setView("library")}>设备库</button>
        <button className={view === "control" ? "active" : ""} onClick={() => setView("control")}>设备控制</button>
        <button className={view === "setups" ? "active" : ""} onClick={() => setView("setups")}>装置</button>
      </div>
      <div>{view === "mapping" ? <PhysicalMappingsView /> : view === "library" ? <DeviceLibraryView /> : view === "setups" ? <SetupsView /> : <DeviceControlView focusKey={searchParams.get("target")} />}</div>
    </>
  );
}
