import { Unplug } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { api } from "../api";
import { CONFIG_PAGES } from "../components/instruments/ConfigTabs";
import { WriteError } from "../components/instruments/ControlTargetEditor";
import { useControlTargets } from "../components/instruments/useControlTargets";
import { PageHead } from "../components/PageHead";
import { buildDiagram, COIL_STATE, experimentView, triggeredBy } from "../components/topology/classify";
import { ROOMY } from "../components/topology/ControlBlock";
import { DetailPanel } from "../components/topology/DetailPanel";
import { DriveReassignDialog } from "../components/topology/DriveReassignDialog";
import { ExperimentPanel, ExperimentPicker, wrongBeam } from "../components/topology/ExperimentPanel";
import { ago, deviceRows, isActive, monitorSummary, OUTPUT_STATE, routeRecords, snapshotRecord } from "../components/topology/monitor";
import { useSetups } from "../components/setups/SetupContext";
import { BEAM, PUMP_POWER } from "../components/topology/pump";
import { SetupDiagram } from "../components/topology/SetupDiagram";
import type { Quantity, Selection, SetupTopologyReport } from "../components/topology/types";
import { useInstrumentMonitor } from "../components/topology/useInstrumentMonitor";

import "./setupTopology.css";

const sameSelection = (a: Selection | undefined, b: Selection) => JSON.stringify(a) === JSON.stringify(b);

/** 有输出开关的几类控制目标。 */
const HAS_OUTPUT = new Set(["generator", "current_source", "laser", "lockin_output", "tec"]);

/** 次要入口的下拉菜单；点到或切到菜单外面就收起。 */
function MoreMenu({ children }: { children: ReactNode }) {
  const menu = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const close = (event: Event) => { if (menu.current && !menu.current.contains(event.target as Node)) menu.current.open = false; };
    document.addEventListener("pointerdown", close); document.addEventListener("focusin", close);
    return () => { document.removeEventListener("pointerdown", close); document.removeEventListener("focusin", close); };
  }, []);
  return <details className="sd-more" ref={menu}><summary>更多</summary><div>{children}</div></details>;
}

export function SetupTopologyPage() {
  const [data, setData] = useState<SetupTopologyReport>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [experimentId, setExperimentId] = useState("");
  const [timing, setTiming] = useState(false);
  // 旧的设备控制页地址会带着 target 跳过来，直接选中那一路。
  const [params] = useSearchParams();
  const [chosen, setSelection] = useState<Selection | undefined>(() => params.get("target") ? { kind: "quantity", key: params.get("target")! } : undefined);
  const [reassigning, setReassigning] = useState<Quantity>();
  const figure = useRef<HTMLDivElement>(null);
  const monitor = useInstrumentMonitor();
  const controls = useControlTargets();
  const { clear: clearReadings, load: loadTargets } = controls;

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const body = await api<SetupTopologyReport>("/api/setup-topology", { signal });
      if (signal?.aborted) return;
      setData(body);
      setError(undefined);
    } catch (reason) {
      if (!signal?.aborted) setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);
  // 控制目录的修订号变了，说明映射在别处改过，装置图跟着重取。
  const revision = controls.catalog && `${controls.catalog.device_library_revision}/${controls.catalog.physical_mapping_revision}`;
  const drawn = useRef(revision);
  useEffect(() => {
    if (drawn.current && revision && drawn.current !== revision) void load();
    drawn.current = revision ?? drawn.current;
  }, [revision, load]);
  // 切换装置或改了光路登记后，装置图与控制目录一起重取。
  const { registry } = useSetups();
  const registered = useRef(registry?.revision);
  useEffect(() => {
    if (registered.current && registry && registered.current !== registry.revision) { void load(); void loadTargets(); }
    registered.current = registry?.revision ?? registered.current;
  }, [registry, load, loadTargets]);

  const labels = data?.capability_labels ?? {};
  const quantities = useMemo(() => data?.quantities ?? [], [data]);
  const coils = useMemo(() => data?.coils ?? [], [data]);
  // 地址里的名字不一定是这套装置里有的。
  const exists = chosen && (chosen.kind === "quantity" ? quantities.some(item => item.key === chosen.key) : coils.some(item => item.id === chosen.id));
  const selection = exists ? chosen : undefined;
  // 详情打开后图变窄、可横向滚动，把选中的那一路移到看得见的位置。
  useEffect(() => {
    if (!selection) return;
    const target = figure.current?.querySelector(selection.kind === "quantity" ? `[data-key="${selection.key}"]` : `[data-coil="${selection.id}"]`);
    target?.scrollIntoView?.({ block: "nearest", inline: "center", behavior: "smooth" });
  }, [selection]);
  const model = useMemo(() => buildDiagram(quantities, coils), [quantities, coils]);
  const experiments = data?.experiments ?? [];
  const experiment = experiments.find(item => item.id === experimentId);
  const view = experiment && experimentView(experiment, quantities, labels);
  // 另一套装置的记录用同样的物理量名，叠上来会张冠李戴。
  const foreign = Boolean(monitor.data?.job?.setup_id && data?.setup_id && monitor.data.job.setup_id !== data.setup_id);
  const devices = useMemo(() => foreign ? [] : monitor.data?.devices ?? [], [monitor.data, foreign]);
  // 程序记录打底，刚读到的仪器值更新时盖在上面。
  const records = useMemo(() => {
    const result = routeRecords(devices);
    for (const [key, snapshot] of Object.entries(controls.snapshots)) {
      const reading = snapshotRecord(snapshot, controls.readAt[key]);
      if (reading && reading.updated >= (result.get(key)?.updated ?? 0)) result.set(key, reading);
    }
    return result;
  }, [devices, controls.snapshots, controls.readAt]);
  const titleOf = (id: string) => experiments.find(item => item.id === id.replace(/_/g, "-"))?.title;
  const summary = monitor.data && monitorSummary(monitor.data, monitor.now, titleOf);
  const active = Boolean(monitor.data && isActive(monitor.data));
  const running = active ? summary!.name : monitor.data || monitor.error ? "" : undefined;
  // 实验一开始，先前读到的值就作废；跑完后选中的那一路会重新读。两次轮询之间就跑完的靠任务号变化认出来。
  const jobId = monitor.data && (monitor.data.job?.id ?? "");
  const seenJob = useRef(jobId);
  useEffect(() => {
    if (active || (seenJob.current !== undefined && jobId !== seenJob.current)) clearReadings();
    seenJob.current = jobId;
  }, [active, jobId, clearReadings]);
  const opened = quantities.filter(item => records.get(item.key)?.state === "on");
  const openCount = new Set(opened.map(item => item.endpoint_text ?? item.key)).size;
  const strays = deviceRows(devices).filter(row => row.state === "on" && !quantities.some(item => row.keys.includes(item.key)));
  const unread = Object.entries(controls.targetErrors);
  // 有输出开关却没有记录也没读过的几路，不能当成关着。
  const switched = new Set(controls.catalog?.targets.filter(item => HAS_OUTPUT.has(item.kind)).map(item => item.mapping_key));
  const unknown = quantities.filter(item => switched.has(item.key) && !controls.targetErrors[item.key] && (records.get(item.key)?.state ?? "none") === "none");
  const labelOf = (key: string) => quantities.find(item => item.key === key)?.label ?? key;
  const selectedKey = selection?.kind === "quantity" ? selection.key : undefined;
  const roomy = ROOMY.has(controls.catalog?.targets.find(item => item.mapping_key === selectedKey)?.kind ?? "");
  const mismatched = quantities.filter(item => item.wiring.status === "mismatch");
  const beam = data?.beam_geometry;
  const astray = Boolean(experiment && wrongBeam(experiment, beam));
  const beamText = beam ? BEAM[beam].name : "光路没登记";
  const select = (target: Selection) => setSelection(current => sameSelection(current, target) ? undefined : target);
  const chip = (item: Quantity, note?: string) => {
    const record = records.get(item.key);
    return <button type="button" key={item.key} className={`sd-chip ${view && !view.used.has(item.key) ? "dim" : ""}`} data-key={item.key}
      aria-pressed={selection?.kind === "quantity" && selection.key === item.key} onClick={() => select({ kind: "quantity", key: item.key })}>
      {note && <small>{note}</small>}<strong>{item.label}</strong><span>{item.short_text}</span>
      {record && <span>{OUTPUT_STATE[record.state].mark} {OUTPUT_STATE[record.state].text} {record.headline} · {ago(record.updated, monitor.now)}</span>}
    </button>;
  };

  return (
    <div className="setup-topology">
      <PageHead eyebrow="SETUP" title="装置拓扑" description="点一路读它的当前值、改设置、看接线；点线圈看资料。" />
      {error && <div className="alert error" role="alert">装置拓扑读取失败：{error}</div>}
      {!data && !error && <p className="alert" role="status">正在读取装置拓扑…</p>}
      {data && <>
        {(data.issues ?? []).length > 0 && <div className="alert error" role="alert"><ul className="st-issues">{(data.issues ?? []).map(text => <li key={text}>{text}</li>)}</ul></div>}
        {data.wiring_note && <p className="alert" role="note">{data.wiring_note}。</p>}
        {mismatched.length > 0 && <div className="alert error" role="alert">接线记录和映射对不上：{mismatched.map(item => item.label).join("、")}。点开那一路看原因。</div>}

        <div className="sd-toolbar">
          <ExperimentPicker experiments={experiments} beam={beam} value={experiment?.id ?? ""} onChange={setExperimentId} />
          {experiment && !(experiment.runnable && astray) && <span className={`st-pill ${experiment.runnable ? "ok" : "bad"}`}>{experiment.runnable ? "✓ 能运行" : `✕ 不能运行${view!.gaps.size ? `，缺 ${view!.gaps.size} 路能力` : ""}`}</span>}
          {experiment && astray && <span className="st-pill warn">光路不对，要 {BEAM[experiment.beam_geometry!].name}</span>}
          <div className="sd-actions">
            <button type="button" className="secondary" disabled={!controls.catalog || Boolean(running) || controls.busy}
              onClick={() => void controls.readAll()}>{controls.readingAll ? "正在读取…" : "读取全部"}</button>
            <MoreMenu>
                <label className="sd-switch"><input type="checkbox" role="switch" checked={timing} onChange={event => setTiming(event.target.checked)} />显示触发和时钟</label>
                <nav aria-label="设备配置"><small>设备配置</small>{CONFIG_PAGES.map(([id, label, to]) => <Link key={id} to={to}>{label}</Link>)}</nav>
                <button type="button" className="sd-link" onClick={() => { void load(); void loadTargets(); }} disabled={loading}>{loading ? "读取中…" : "重新载入配置"}</button>
            </MoreMenu>
          </div>
        </div>

        <div className={`sd-stage ${selection ? "with-detail" : ""} ${roomy ? "roomy" : ""}`}>
          <section className="st-card sd-figure" aria-label="装置图">
            <div className={`sd-status ${summary?.tone ?? "idle"}`} role="status">
              <strong>{data.setup_label ?? data.setup_id ?? "没选装置"}</strong>
              {quantities.some(item => item.key === PUMP_POWER) && <button type="button" className="sd-link" title={beam ? `${BEAM[beam].hint}；点开可改登记` : "点开登记"}
                onClick={() => setSelection({ kind: "quantity", key: PUMP_POWER })}>{beamText}</button>}
              {records.size > 0 && <b className={openCount ? "on" : undefined} title={opened.map(item => item.label).join("、") || undefined}>{openCount ? `● ${openCount} 路开着` : unknown.length || unread.length ? "○ 已知的都关着" : "○ 都关着"}</b>}
              {records.size > 0 && unknown.length > 0 && <span title={unknown.map(item => item.label).join("、")}>另有 {unknown.length} 路没有记录</span>}
              {strays.length > 0 && <b className="on">● 另有 {strays.length} 路不在图上：{strays.map(row => `${row.device} ${row.where}`).join("、")}</b>}
              {unread.length > 0 && <b className="bad" title={unread.map(([key, text]) => `${labelOf(key)}：${text}`).join("\n")}>✕ {unread.length} 路没读到</b>}
              <small>{monitor.error ? `程序记录读取失败：${monitor.error}`
                : foreign ? "最近的运行记录来自另一套装置，没有标在图上"
                  : summary ? <>{active && <i />}{summary.title}{summary.detail && ` · ${summary.detail}`}</> : "正在读取程序记录…"}</small>
            </div>
            {controls.error && !selection && <div className="alert error" role="alert">{controls.error}</div>}
            {Object.keys(controls.writeErrors).filter(key => key !== selectedKey).map(key => <WriteError key={key} target={key} controls={controls} name={labelOf(key)} />)}
            <div className="sd-scroll" ref={figure} tabIndex={0} role="region" aria-label="装置剖面图，可左右滚动">
              <SetupDiagram beam={beam} needed={experiment?.beam_geometry} model={model} quantities={quantities} records={records} now={monitor.now} timing={timing} experiment={view}
                selection={selection} onSelect={select} />
            </div>
            <details className="sd-legend"><summary>图例</summary><div>
              <span className="coil connected"><i />接着</span><span className="coil candidate"><i />候选，没确认</span><span className="coil idle"><i />没接</span>
              <span className="resistor"><i />串联电阻</span><span className="resistor unknown"><i />阻值没登记</span>
              <span><Unplug size={13} aria-hidden="true" />接线记录里没有连线</span>
              {experiment && <span>变淡的是这个实验不用的</span>}
              <span>示意，不按比例</span>
            </div></details>
            {(model.trigger || model.otherQuantities.length > 0 || model.otherCoils.length > 0) && <div className="sd-outside" role="group" aria-label="不在图上">
              <h2>不在图上</h2>
              {model.trigger && chip(model.trigger, "共同外触发")}
              {model.otherQuantities.map(item => chip(item))}
              {model.otherCoils.map(({ coil, reason }) => <button type="button" key={coil.id} className="sd-chip" data-coil={coil.id}
                aria-pressed={selection?.kind === "coil" && selection.id === coil.id} onClick={() => select({ kind: "coil", id: coil.id })}>
                <small>线圈，{COIL_STATE[coil.state]}</small><strong>{coil.label}</strong><span>{reason}</span></button>)}
              {timing && model.trigger && <p className="muted">{model.trigger.label}（{model.trigger.short_text}）触发：{triggeredBy(model.trigger.key, quantities).map(item => item.label).join("、") || "接线记录里没有接到任何一路"}</p>}
            </div>}
          </section>
          {selection && <DetailPanel key={JSON.stringify(selection)} setup={data} selection={selection} quantities={quantities} coils={coils} labels={labels} records={records} now={monitor.now}
            restored={monitor.data?.restored ?? false} controls={controls} running={running} experiment={view} onSelect={setSelection} onReassign={setReassigning} onClose={() => setSelection(undefined)} />}
        </div>

        {experiment && <ExperimentPanel item={experiment} quantities={quantities} labels={labels} />}
        {monitor.data?.mapping_error && <div className="alert" role="alert">程序记录没能对应到物理量，图上没有标：{monitor.data.mapping_error}</div>}
      </>}
      {reassigning && <DriveReassignDialog quantity={reassigning} onClose={() => setReassigning(undefined)} onSaved={() => { void load(); void loadTargets(); }} />}
    </div>
  );
}
