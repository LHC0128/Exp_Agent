import { Unplug } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { PageHead } from "../components/PageHead";
import { buildDiagram, COIL_STATE, experimentView, triggeredBy } from "../components/topology/classify";
import { DetailPanel } from "../components/topology/DetailPanel";
import { DriveReassignDialog } from "../components/topology/DriveReassignDialog";
import { ExperimentPanel, ExperimentPicker } from "../components/topology/ExperimentPanel";
import { ago, monitorSummary, OUTPUT_STATE, routeRecords } from "../components/topology/monitor";
import { MonitorPanels } from "../components/topology/MonitorPanels";
import { QuantityTable } from "../components/topology/QuantityTable";
import { SetupDiagram } from "../components/topology/SetupDiagram";
import type { Quantity, Selection, SetupTopologyReport } from "../components/topology/types";
import { useInstrumentMonitor } from "../components/topology/useInstrumentMonitor";

import "./setupTopology.css";

const sameSelection = (a: Selection | undefined, b: Selection) => JSON.stringify(a) === JSON.stringify(b);

export function SetupTopologyPage() {
  const [data, setData] = useState<SetupTopologyReport>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [experimentId, setExperimentId] = useState("");
  const [timing, setTiming] = useState(false);
  const [selection, setSelection] = useState<Selection>();
  const [reassigning, setReassigning] = useState<Quantity>();
  const figure = useRef<HTMLDivElement>(null);
  const monitor = useInstrumentMonitor();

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

  // 详情打开后图变窄、可横向滚动，把选中的那一路移到看得见的位置。
  useEffect(() => {
    if (!selection) return;
    const target = figure.current?.querySelector(selection.kind === "quantity" ? `[data-key="${selection.key}"]` : `[data-coil="${selection.id}"]`);
    target?.scrollIntoView?.({ block: "nearest", inline: "center", behavior: "smooth" });
  }, [selection]);

  const labels = data?.capability_labels ?? {};
  const quantities = useMemo(() => data?.quantities ?? [], [data]);
  const coils = useMemo(() => data?.coils ?? [], [data]);
  const model = useMemo(() => buildDiagram(quantities, coils), [quantities, coils]);
  const experiments = data?.experiments ?? [];
  const experiment = experiments.find(item => item.id === experimentId);
  const view = experiment && experimentView(experiment, quantities, labels);
  // 另一套装置的记录用同样的物理量名，叠上来会张冠李戴。
  const foreign = Boolean(monitor.data?.job?.setup_id && data?.setup_id && monitor.data.job.setup_id !== data.setup_id);
  const records = useMemo(() => routeRecords(foreign ? [] : monitor.data?.devices ?? []), [monitor.data, foreign]);
  const summary = monitor.data && monitorSummary(monitor.data, monitor.now, id => experiments.find(item => item.id === id.replace(/_/g, "-"))?.title);
  const mismatched = quantities.filter(item => item.wiring.status === "mismatch");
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
      <PageHead eyebrow="SETUP" title="装置拓扑" description="每路信号从哪台仪器出来、经过多大电阻、接到哪个线圈。点一路或一个线圈看详情。"
        action={<div className="st-links">
          <Link to="/instruments">物理量映射</Link><Link to="/instruments/ports">设备端口建档</Link>
          <button type="button" className="secondary" onClick={() => void load()} disabled={loading}>{loading ? "读取中…" : "刷新"}</button>
        </div>} />
      {error && <div className="alert error" role="alert">装置拓扑读取失败：{error}</div>}
      {!data && !error && <p className="alert" role="status">正在读取装置拓扑…</p>}
      {data && <>
        {(data.issues ?? []).length > 0 && <div className="alert error" role="alert"><ul className="st-issues">{(data.issues ?? []).map(text => <li key={text}>{text}</li>)}</ul></div>}
        {data.wiring_note && <p className="alert" role="note">{data.wiring_note}。</p>}
        {mismatched.length > 0 && <div className="alert error" role="alert">接线记录和映射对不上：{mismatched.map(item => item.label).join("、")}。点开那一路看原因。</div>}

        <div className="sd-toolbar">
          <ExperimentPicker experiments={experiments} value={experiment?.id ?? ""} onChange={setExperimentId} />
          {experiment && <span className={`st-pill ${experiment.runnable ? "ok" : "bad"}`}>{experiment.runnable ? "✓ 能运行" : `✕ 不能运行${view!.gaps.size ? `，缺 ${view!.gaps.size} 路能力` : ""}`}</span>}
          <label className="sd-switch"><input type="checkbox" role="switch" checked={timing} onChange={event => setTiming(event.target.checked)} />显示触发和时钟</label>
        </div>

        <div className={`sd-stage ${selection ? "with-detail" : ""}`}>
          <section className="st-card sd-figure" aria-label="装置图">
            <div className={`sd-status ${summary?.tone ?? "idle"}`} role="status">
              <strong>{data.setup_label ?? data.setup_id ?? "没选装置"}</strong>
              {monitor.error ? <span>监控记录读取失败：{monitor.error}</span>
                : foreign ? <span>最近的运行记录来自另一套装置，没有标在图上</span>
                  : summary ? <span><i />{summary.title} · {summary.detail}</span> : <span>正在读取监控记录…</span>}
              {!foreign && monitor.data?.job && <small>数值是程序的记录，不是仪器现在的读数</small>}
            </div>
            <div className="sd-scroll" ref={figure} tabIndex={0} role="region" aria-label="装置剖面图，可左右滚动">
              <SetupDiagram model={model} quantities={quantities} records={records} now={monitor.now} timing={timing} experiment={view}
                selection={selection} onSelect={select} />
            </div>
            <div className="sd-legend">
              <span className="coil connected"><i />接着</span><span className="coil candidate"><i />候选，没确认</span><span className="coil idle"><i />没接</span>
              <span className="resistor"><i />串联电阻</span><span className="resistor unknown"><i />阻值没登记</span>
              <span><Unplug size={13} aria-hidden="true" />接线记录里没有连线</span>
              {experiment && <span>变淡的是这个实验不用的</span>}
              <span className="last">示意，不按比例</span>
            </div>
            <div className="sd-outside" role="group" aria-label="不在图上">
              <h2>不在图上</h2>
              {model.trigger && chip(model.trigger, "共同外触发")}
              {model.otherQuantities.map(item => chip(item))}
              {model.otherCoils.map(({ coil, reason }) => <button type="button" key={coil.id} className="sd-chip" data-coil={coil.id}
                aria-pressed={selection?.kind === "coil" && selection.id === coil.id} onClick={() => select({ kind: "coil", id: coil.id })}>
                <small>线圈，{COIL_STATE[coil.state]}</small><strong>{coil.label}</strong><span>{reason}</span></button>)}
              {!model.trigger && !model.otherQuantities.length && !model.otherCoils.length && <span className="muted">没有</span>}
              {timing && model.trigger && <p className="muted">{model.trigger.label}（{model.trigger.short_text}）触发：{triggeredBy(model.trigger.key, quantities).map(item => item.label).join("、") || "接线记录里没有接到任何一路"}</p>}
            </div>
          </section>
          {selection && <DetailPanel key={JSON.stringify(selection)} selection={selection} quantities={quantities} coils={coils} labels={labels} records={records} now={monitor.now}
            restored={monitor.data?.restored ?? false} experiment={view} onSelect={setSelection} onReassign={setReassigning} onClose={() => setSelection(undefined)} />}
        </div>

        {experiment && <ExperimentPanel item={experiment} quantities={quantities} labels={labels} />}
        {monitor.data?.mapping_error && <div className="alert" role="alert">监控记录没能对应到物理量，按仪器地址显示：{monitor.data.mapping_error}</div>}
        {monitor.data && <MonitorPanels data={monitor.data} now={monitor.now} quantities={foreign ? [] : quantities} pointsOf={monitor.pointsOf} />}
        <details className="st-card sd-table"><summary>明细表（{quantities.length} 路）</summary><QuantityTable items={quantities} labels={labels} /></details>
      </>}
      {reassigning && <DriveReassignDialog quantity={reassigning} onClose={() => setReassigning(undefined)} onSaved={() => void load()} />}
    </div>
  );
}
