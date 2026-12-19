import { ago, changeText, changeTone, clock, deviceRows, formatValue, isActive, OUTPUT_STATE, type DeviceRow } from "./monitor";
import type { MonitorResponse, Quantity } from "./types";

const CHANGES_SHOWN = 60;

function Sparkline({ points }: { points: number[] }) {
  if (points.length < 2) return <svg className="sd-spark" viewBox="0 0 300 48" aria-hidden="true" />;
  const min = Math.min(...points), span = Math.max(...points) - min || 1;
  const line = points.map((value, index) =>
    `${index ? "L" : "M"}${((index / (points.length - 1)) * 300).toFixed(1)} ${(42 - ((value - min) / span) * 36).toFixed(1)}`).join(" ");
  return <svg className="sd-spark" viewBox="0 0 300 48" preserveAspectRatio="none" aria-hidden="true"><path className="grid" d="M0 12H300M0 24H300M0 36H300" /><path className="line" d={line} /></svg>;
}

const place = (row: DeviceRow) => row.where === "整机" ? row.device : `${row.device} ${row.where}`;

/** 图下方的监控记录：打开的输出、实验上报值、设置变更、没有对应物理量的设备。 */
export function MonitorPanels({ data, now, quantities, pointsOf }: {
  data: MonitorResponse; now: number; quantities: Quantity[]; pointsOf: (key: string) => number[];
}) {
  if (!data.job) return null;
  const rows = deviceRows(data.devices);
  const open = rows.filter(row => row.state === "on");
  const loose = rows.filter(row => !quantities.some(item => row.keys.includes(item.key)));
  const changes = [...data.changes].reverse().slice(0, CHANGES_SHOWN);
  const portOf = (row: DeviceRow) => quantities.find(item => row.keys.includes(item.key))?.short_text ?? place(row);
  return (
    <div className="sd-monitor">
      <section className="st-card wide" aria-label="打开的输出">
        <div className="st-card-head"><h2>{isActive(data) ? "现在打开的输出" : "最后记录为打开的输出"}</h2><span>{open.length} 路</span></div>
        {open.length === 0 ? <p className="st-note muted">没有记录为打开的输出。</p>
          : <ul className="sd-chips">{open.map(row => <li key={row.id}><b>● {row.label || place(row)}</b>{row.label && <span>{portOf(row)}</span>}{row.headline && <strong>{row.headline}</strong>}</li>)}</ul>}
      </section>
      <section className="st-card" aria-label="实验上报值">
        <div className="st-card-head"><h2>实验上报值</h2><span>曲线从打开本页算起</span></div>
        {data.values.length === 0 ? <p className="st-note muted">这次运行没有上报数值。</p>
          : <div className="sd-values">{data.values.map(value => (
            <div key={value.key}>
              <span>{value.label ?? value.key}</span><strong className={typeof value.value === "number" ? "mono" : undefined}>{formatValue(value.value)}{value.unit && <small> {value.unit}</small>}</strong>
              {typeof value.value === "number" && <Sparkline points={pointsOf(value.key)} />}
              <small className="muted">{ago(value.timestamp, now)}</small>
            </div>
          ))}</div>}
      </section>
      <section className="st-card" aria-label="设置变更记录">
        <div className="st-card-head"><h2>设置变更记录</h2><span>{data.changes_dropped ? `最近 ${data.changes.length} 条，另有 ${data.changes_dropped} 条没上报` : `${data.changes.length} 条`}</span></div>
        {changes.length === 0 ? <p className="st-note muted">没有设置变更。</p>
          : <ol className="sd-log" tabIndex={0} aria-label="设置变更，最新在前">{changes.map((change, index) => (
            <li key={`${change.timestamp}:${index}`}><time className="mono muted">{clock(change.timestamp)}</time><i className={changeTone(change)} /><span>{changeText(change)}{change.phase === "shutdown" && <small className="muted">（收尾）</small>}</span></li>
          ))}</ol>}
        {data.journal_dropped > 0 && <p className="st-note muted">另有 {data.journal_dropped} 条仪器调用没有记下来。</p>}
      </section>
      {loose.length > 0 && <section className="st-card wide" aria-label="没有对应物理量的记录">
        <div className="st-card-head"><h2>没有对应物理量的记录</h2><span>{loose.length} 项</span></div>
        <ul className="sd-loose">{loose.map(row => <li key={row.id}>
          <strong>{place(row)}</strong><span>{OUTPUT_STATE[row.state].mark} {OUTPUT_STATE[row.state].text}</span>
          <span className="muted">{row.items.map(item => `${item.name} ${item.value}`).join(" · ")}</span><time className="muted">{ago(row.updated, now)}</time>
        </li>)}</ul>
      </section>}
    </div>
  );
}
