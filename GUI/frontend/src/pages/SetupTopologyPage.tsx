import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { PageHead } from "../components/PageHead";
import type { components } from "../types/openapi";

import "./setupTopology.css";

export type SetupTopologyReport = components["schemas"]["SetupTopologyReport"];
type Quantity = components["schemas"]["TopologyQuantity"];
type Experiment = components["schemas"]["ExperimentRunnability"];
type Endpoint = components["schemas"]["WiringEndpoint"];
type WiringStatus = components["schemas"]["TopologyWiring"]["status"];

/** 接线核对状态：tone 对应 CSS 色调，hint 写在徽标的 title 上。 */
export const WIRING_STATUS: Record<WiringStatus, { label: string; tone: string; hint: string }> = {
  confirmed: { label: "已确认", tone: "ok", hint: "当前接线已对照背板确认，且与映射一致" },
  unconfirmed: { label: "未确认", tone: "warn", hint: "当前接线是草稿，尚未对照背板确认" },
  mismatch: { label: "与映射不一致", tone: "bad", hint: "已确认的当前接线与映射不一致" },
  unprofiled: { label: "无法核对", tone: "muted", hint: "端点没有对应的接线端口（未建档或不是输出端口）" },
};
const STATUS_ORDER: WiringStatus[] = ["mismatch", "unconfirmed", "unprofiled", "confirmed"];

const endpointText = (item: Endpoint) => `${item.device} / ${item.port}`;
const ohm = (value: number | null | undefined) => value === null || value === undefined ? "阻值未登记" : `${value} Ω`;

/** 磁场驱动键（标了线圈或被实验声明了驱动能力）排在前面，其余物理量另列。 */
export function splitQuantities(quantities: Quantity[]): { drives: Quantity[]; others: Quantity[] } {
  const isDrive = (item: Quantity) => (item.coils ?? []).length > 0 || item.capabilities !== null && item.capabilities !== undefined;
  return { drives: quantities.filter(isDrive), others: quantities.filter(item => !isDrive(item)) };
}

function StatusPill({ status }: { status: WiringStatus }) {
  const meta = WIRING_STATUS[status];
  return <span className={`st-pill ${meta.tone}`} title={meta.hint}>{meta.label}</span>;
}

function Capabilities({ item, labels }: { item: Quantity; labels: Record<string, string> }) {
  if (item.capabilities === null || item.capabilities === undefined) return <span className="muted">—</span>;
  if (item.capabilities.length === 0) return <span className="muted small">不经驱动层</span>;
  return <span className="st-caps">{item.capabilities.map(name => <span key={name} className="st-cap" title={name}>{labels[name] ?? name}</span>)}</span>;
}

function CoilLoop({ item }: { item: Quantity }) {
  const coils = item.coils ?? [];
  if (!coils.length && !item.loop) return <span className="muted">—</span>;
  return (
    <div className="st-stack">
      {coils.map(coil => (
        <span key={coil.id}>
          {coil.registered ? coil.label : <>{coil.id}<em className="st-flag">台账未登记</em></>}
          {coil.resistance_ohm !== null && coil.resistance_ohm !== undefined && <small className="muted"> · {coil.resistance_ohm} Ω</small>}
        </span>
      ))}
      {item.coil_confirmed === false && <small className="muted">线圈归属为回忆记录，待复核</small>}
      {item.loop && (
        <span className="st-loop">
          回路 {item.loop.registered ? item.loop.label : <>{item.loop.id}<em className="st-flag">台账未登记</em></>}
          {item.loop.registered && (
            <small className="muted">
              {" · "}{(item.loop.series ?? []).map(part => `${part.name} ${ohm(part.ohm)}`).join(" + ") || "无串联元件"}
              {item.loop.series_ohm !== null && item.loop.series_ohm !== undefined && `，合计 ${item.loop.series_ohm} Ω`}
            </small>
          )}
        </span>
      )}
    </div>
  );
}

function WiringCell({ item }: { item: Quantity }) {
  const { wiring } = item;
  const path = wiring.path ?? [];
  return (
    <div className="st-stack">
      <span><StatusPill status={wiring.status} />{wiring.confirmed_on && <small className="muted"> {wiring.confirmed_on} 确认</small>}</span>
      {wiring.port && path.length > 0 && (
        <span className="st-path mono small" aria-label={`${item.key} 接线通路`}>
          {[wiring.port, ...path].map(endpointText).join(" → ")}
        </span>
      )}
      {wiring.status !== "confirmed" && <small className="st-reason">{wiring.reason}</small>}
    </div>
  );
}

function QuantityTable({ title, items, labels }: { title: string; items: Quantity[]; labels: Record<string, string> }) {
  if (!items.length) return null;
  return (
    <section className="st-card" aria-label={title}>
      <div className="st-card-head"><h2>{title}</h2><span>{items.length} 项</span></div>
      <div className="st-table" role="table" aria-label={`${title}明细`}>
        <div className="st-row head" role="row">
          <span role="columnheader">物理量</span><span role="columnheader">驱动仪器与端口</span>
          <span role="columnheader">线圈与回路</span><span role="columnheader">驱动能力</span><span role="columnheader">接线核对</span>
        </div>
        {items.map(item => (
          <div className="st-row" role="row" key={item.key} data-key={item.key}>
            <span role="cell" className="st-stack">
              <strong>{item.label}</strong>
              <code className="small">{item.key}</code>
              {(item.aliases ?? []).length > 0 && <small className="muted">别名 {(item.aliases ?? []).join("、")}</small>}
            </span>
            <span role="cell" className="st-stack">
              <span>{item.device_label ?? item.device_id ?? "—"}{item.model && <small className="muted"> · {item.model}</small>}</span>
              <code className="small">{item.endpoint_text}</code>
              {item.wiring.port && <small className="muted">接线端口 {endpointText(item.wiring.port)}</small>}
            </span>
            <span role="cell"><CoilLoop item={item} /></span>
            <span role="cell"><Capabilities item={item} labels={labels} /></span>
            <span role="cell"><WiringCell item={item} /></span>
          </div>
        ))}
      </div>
    </section>
  );
}

function ExperimentRow({ item, labels }: { item: Experiment; labels: Record<string, string> }) {
  const warnings = item.warnings ?? [];
  const drives = item.drives ?? [];
  return (
    <div className={`st-exp ${item.runnable ? "ok" : "bad"}`} data-id={item.id}>
      <div className="st-exp-head">
        <Link to={`/experiments/${item.id}`}>{item.title}</Link>
        <code className="small muted">{item.id}</code>
        <span className={`st-pill ${item.runnable ? "ok" : "bad"}`}>{item.runnable ? "能运行" : "不能运行"}</span>
      </div>
      {(item.errors ?? []).length > 0 && <ul className="st-errors">{(item.errors ?? []).map(text => <li key={text}>{text}</li>)}</ul>}
      {drives.length > 0 && (
        <div className="st-drives">
          {drives.map(drive => (
            <span key={drive.key} className={drive.missing.length ? "missing" : undefined}>
              <code>{drive.key}</code> 需要 {drive.needs.map(name => labels[name] ?? name).join("、")}
              {drive.missing.length > 0 && <b> · 缺 {drive.missing.map(name => labels[name] ?? name).join("、")}</b>}
            </span>
          ))}
        </div>
      )}
      {warnings.length > 0 && (
        <details className="st-warnings">
          <summary>{warnings.length} 条提示</summary>
          <ul>{warnings.map(text => <li key={text}>{text}</li>)}</ul>
        </details>
      )}
    </div>
  );
}

export function SetupTopologyPage() {
  const [data, setData] = useState<SetupTopologyReport>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [onlyBlocked, setOnlyBlocked] = useState<boolean>();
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

  const labels = data?.capability_labels ?? {};
  const quantities = useMemo(() => data?.quantities ?? [], [data]);
  const { drives, others } = useMemo(() => splitQuantities(quantities), [quantities]);
  const experiments = data?.experiments ?? [];
  const blocked = experiments.filter(item => !item.runnable);
  const showBlocked = onlyBlocked ?? blocked.length > 0;
  const shown = showBlocked ? blocked : experiments;
  const counts = STATUS_ORDER.map(status => [status, quantities.filter(item => item.wiring.status === status).length] as const)
    .filter(([, count]) => count > 0);

  return (
    <div className="setup-topology">
      <PageHead eyebrow="SETUP TOPOLOGY" title="装置拓扑"
        description="每个物理量由哪台仪器哪个端口驱动、经哪条回路接到哪个线圈、接线是否已核对；各实验按当前映射与接线能否运行。只读，修改请到对应页面。"
        action={<div className="st-links">
          <Link to="/instruments">物理量映射</Link><Link to="/instruments/wiring">实验接线图</Link><Link to="/instruments/ports">设备端口建档</Link>
          <button type="button" className="secondary" onClick={() => void load()} disabled={loading}>{loading ? "读取中…" : "刷新"}</button>
        </div>} />
      {error && <div className="alert error" role="alert">装置拓扑读取失败：{error}</div>}
      {!data && !error && <p className="alert" role="status">正在读取装置拓扑…</p>}
      {data && <>
        <div className="st-summary" role="status" aria-label="装置拓扑概况">
          <div className={`st-banner ${data.wiring_confirmed_on ? "ok" : "warn"}`}>
            <i /><strong>{data.setup_label ?? data.setup_id ?? "未选择装置"}</strong>
            <span>{data.wiring_confirmed_on ? `当前接线 ${data.wiring_confirmed_on} 对照背板确认` : "当前接线未确认（草稿），接线核对只作提示"}</span>
          </div>
          <div className="st-counts">
            {counts.map(([status, count]) => <span key={status} className={WIRING_STATUS[status].tone}>{WIRING_STATUS[status].label} {count}</span>)}
            <span className={blocked.length ? "bad" : "ok"}>实验能运行 {experiments.length - blocked.length}/{experiments.length}</span>
          </div>
        </div>
        {(data.issues ?? []).length > 0 && (
          <div className="alert error" role="alert"><ul className="st-issues">{(data.issues ?? []).map(text => <li key={text}>{text}</li>)}</ul></div>
        )}
        <QuantityTable title="磁场与驱动" items={drives} labels={labels} />
        <QuantityTable title="其他物理量" items={others} labels={labels} />
        <section className="st-card" aria-label="实验可运行性">
          <div className="st-card-head">
            <h2>实验可运行性</h2>
            <div className="st-filter" role="group" aria-label="实验筛选">
              <button type="button" className={showBlocked ? "" : "secondary"} aria-pressed={showBlocked} onClick={() => setOnlyBlocked(true)}>不能运行 {blocked.length}</button>
              <button type="button" className={showBlocked ? "secondary" : ""} aria-pressed={!showBlocked} onClick={() => setOnlyBlocked(false)}>全部 {experiments.length}</button>
            </div>
          </div>
          <p className="st-note muted small">按映射预检（含驱动能力）与接线核对判断，不读实验参数、不连接仪器；运行前预检仍以实验页为准。</p>
          {shown.length ? <div className="st-exps">{shown.map(item => <ExperimentRow key={item.id} item={item} labels={labels} />)}</div>
            : <p className="st-note">{showBlocked ? "所有在用实验按当前映射与接线都能运行。" : "没有在用实验。"}</p>}
        </section>
      </>}
    </div>
  );
}
