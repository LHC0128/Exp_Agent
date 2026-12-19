import { Link } from "react-router-dom";

import { capabilityText, plainText } from "./classify";
import type { BeamGeometry, Experiment, Quantity } from "./types";

/** 实验需要的光路和现在登记的不同；任一边没有登记时不算。 */
export const wrongBeam = (item: Experiment, beam?: BeamGeometry | null) => Boolean(beam && item.beam_geometry && item.beam_geometry !== beam);

/** 选实验的下拉框：不能运行的排在前面，其次是光路不对的。 */
export function ExperimentPicker({ experiments, beam, value, onChange }: { experiments: Experiment[]; beam?: BeamGeometry | null; value: string; onChange: (id: string) => void }) {
  const blocked = experiments.filter(item => !item.runnable);
  const astray = experiments.filter(item => item.runnable && wrongBeam(item, beam));
  const ready = experiments.filter(item => item.runnable && !wrongBeam(item, beam));
  const group = (label: string, items: Experiment[]) => items.length > 0 && <optgroup label={`${label}（${items.length}）`}>
    {items.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
  </optgroup>;
  return (
    <label className="sd-picker"><span>看某个实验</span>
      <select value={value} onChange={event => onChange(event.target.value)}>
        <option value="">全部信号（{blocked.length ? `${blocked.length} 个实验现在不能运行` : "实验都能运行"}）</option>
        {group("现在不能运行", blocked)}{group("要先改光路", astray)}{group("能运行", ready)}
      </select>
    </label>
  );
}

/** 所选实验在当前映射下能否运行、缺什么、怎么改。 */
export function ExperimentPanel({ item, quantities, labels }: { item: Experiment; quantities: Quantity[]; labels: Record<string, string> }) {
  const errors = item.errors ?? [], warnings = item.warnings ?? [], drives = item.drives ?? [];
  const nameOf = (key: string) => quantities.find(quantity => quantity.key === key)?.label ?? key;
  const unmapped = (item.keys ?? []).filter(key => !quantities.some(quantity => quantity.key === key));
  return (
    <section className="st-card sd-experiment" aria-label="所选实验">
      <div className="st-card-head">
        <h2>{item.title}</h2>
        <Link to={`/experiments/${item.id}`}>去实验页</Link>
      </div>
      {errors.length > 0 && <ul className="st-errors">{errors.map(text => {
        const [problem, fix] = plainText(text, quantities).split(/；?改法：/);
        return <li key={text}>{problem}{fix && <b>改法：{fix}</b>}</li>;
      })}</ul>}
      {unmapped.length > 0 && <p className="st-note">这套装置没有映射：{unmapped.map(key => <code key={key}>{key}</code>)}</p>}
      {drives.length > 0 && <ul className="st-drives">{drives.map(drive => (
        <li key={drive.key} className={drive.missing.length ? "missing" : undefined}>
          <strong>{drive.missing.length ? "✕" : "✓"} {nameOf(drive.key)}</strong> 要用 {drive.needs.map(name => capabilityText(name, labels)).join("、") || "—"}
        </li>
      ))}</ul>}
      {warnings.length > 0 && <div className="st-warnings"><strong>提醒（不影响运行）</strong><ul>{warnings.map(text => <li key={text}>{plainText(text, quantities)}</li>)}</ul></div>}
      <p className="st-note muted small">按映射判断，没有读实验参数，也没有连接仪器。</p>
    </section>
  );
}
