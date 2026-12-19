import { useEffect } from "react";
import { Link } from "react-router-dom";

import { ControlTargetEditor } from "../instruments/ControlTargetEditor";
import type { ControlTargets } from "../instruments/useControlTargets";
import { ago, OUTPUT_STATE, type RouteRecord } from "./monitor";
import type { Quantity } from "./types";

/** 能直接在详情栏里改的几类；其余的留在仪器控制页。 */
const EDITABLE = new Set(["generator", "current_source", "lockin_output", "tec"]);
const ELSEWHERE: Record<string, string> = { laser: "激光电流、温度和出光", scope: "示波器设置", hf2: "锁相解调设置" };

/** 程序写入和读回时留下的记录，没有读仪器时用它。 */
function RecordFacts({ record, restored, now }: { record?: RouteRecord; restored: boolean; now: number }) {
  if (!record) return <p className="muted">没有程序记录。</p>;
  const state = OUTPUT_STATE[record.state];
  return <>
    <p><b className={`sd-state ${record.state}`}>{state.mark} {state.text}</b> {restored ? "上次存盘的记录，" : "程序记录，"}{ago(record.updated, now)}</p>
    <dl className="sd-facts">{record.items.map((item, index) => [<dt key={`t${index}`}>{item.name}</dt>, <dd key={`d${index}`} className="mono">{item.value}{item.read !== undefined && <small>（读回 {item.read}）</small>}</dd>])}</dl>
  </>;
}

/** 一路的控制：选中后自动读一次仪器；有实验在跑时只显示程序记录。 */
export function ControlBlock({ quantity, controls, running, record, restored, now }: {
  quantity: Quantity;
  controls: ControlTargets;
  /** 正在运行的实验名；undefined 表示还不知道有没有实验在跑，空串表示没有。 */
  running?: string;
  record?: RouteRecord;
  restored: boolean;
  now: number;
}) {
  const target = controls.catalog?.targets.find(item => item.mapping_key === quantity.key);
  const snapshot = controls.snapshots[quantity.key];
  const failure = controls.targetErrors[quantity.key];
  const editable = Boolean(target && EDITABLE.has(target.kind));
  const busy = Boolean(controls.busyKey) || controls.readingAll;
  const due = editable && running === "" && !snapshot && !failure && !busy;
  const { read, dismissError } = controls;
  // 只在「该读而还没读」时触发；read 和 target 每次渲染都是新对象，不作依赖。
  useEffect(() => { if (due && target) void read(target); }, [due, quantity.key]);

  const facts = <RecordFacts record={record} restored={restored} now={now} />;
  if (running) return <section aria-label="控制"><p className="sd-lock">正在运行「{running}」，这期间只能看，不能改。</p>{facts}</section>;
  if (!target) {
    return <section aria-label="控制">
      {controls.catalog ? <p className="muted">这一路不能在界面上控制。</p> : controls.error ? <p className="alert error" role="alert">读不到可控制的仪器：{controls.error}</p> : <p className="muted">正在读取仪器列表…</p>}
      {record && facts}
    </section>;
  }
  if (!editable) {
    return <section aria-label="控制"><p>{ELSEWHERE[target.kind]}在<Link to={`/instruments?view=control&target=${encodeURIComponent(quantity.key)}`}>仪器控制页</Link>操作。</p>{record && facts}</section>;
  }
  return <section aria-label="控制">
    <div className="sd-read">
      <span>{snapshot ? `仪器读数，${new Date(controls.readAt[quantity.key]).toLocaleTimeString("zh-CN", { hour12: false })}` : failure ? "没读到仪器" : "正在读取仪器…"}</span>
      <button type="button" className="secondary" disabled={busy} onClick={() => { dismissError(); void read(target); }}>重新读取</button>
    </div>
    {snapshot ? <div className="target-editor"><ControlTargetEditor key={quantity.key} target={target} snapshot={snapshot} controls={controls} compact /></div> : <>
      {Array.from(new Set([controls.error, failure])).filter(Boolean).map(text => <p key={text} className="alert error" role="alert">{text}</p>)}
      {facts}
    </>}
    {quantity.key === "Z_magnetic_field" && <Link className="sd-elsewhere" to="/tools#z-arbitrary-control">Z 任意波控制：预览、加载与触发 →</Link>}
  </section>;
}
