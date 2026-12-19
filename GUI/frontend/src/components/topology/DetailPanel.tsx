import { X } from "lucide-react";
import type { ReactNode } from "react";

import { canReassign, capabilityText, COIL_STATE, loopStatusText, ohmText, turnsText, type ExperimentView } from "./classify";
import { ago, OUTPUT_STATE, type RouteRecord } from "./monitor";
import { WiringPath, WiringPill } from "./QuantityTable";
import type { Coil, Feed, Quantity, Selection } from "./types";

type DetailProps = {
  selection: Selection;
  quantities: Quantity[];
  coils: Coil[];
  labels: Record<string, string>;
  records: Map<string, RouteRecord>;
  now: number;
  restored: boolean;
  experiment?: ExperimentView;
  onSelect: (selection: Selection) => void;
  onReassign: (quantity: Quantity) => void;
  onClose: () => void;
};

function Block({ title, children }: { title: string; children: ReactNode }) {
  return <section><h3>{title}</h3>{children}</section>;
}

/** 线圈的匝数、阻值、设计值与标定值。 */
function CoilFacts({ coil }: { coil: Coil }) {
  const parameters = coil.parameters ?? [];
  return (
    <>
      <dl className="sd-facts">
        <dt>{coil.wires ? "导线" : "匝数"}</dt><dd>{turnsText(coil)}</dd>
        <dt>阻值</dt><dd>{typeof coil.resistance_ohm === "number" ? ohmText(coil.resistance_ohm) : "没登记"}</dd>
        <dt>设计系数 K</dt><dd>{coil.design_K ? <span title={coil.design_K.note ?? undefined}>{coil.design_K.value} {coil.design_K.unit}</span> : "没登记"}</dd>
      </dl>
      {parameters.length === 0 ? <p className="muted">还没有标定值。</p> : <ul className="sd-parameters">{parameters.map(item => (
        <li key={item.id} className={item.applicable ? undefined : "off"}>
          <strong className="mono">{item.value}{item.uncertainty !== null && item.uncertainty !== undefined && ` ± ${item.uncertainty}`} {item.unit}</strong>
          {!item.applicable && <em>现在不适用</em>}
          <span>{item.quantity}</span>
          <small className="muted">{item.date ?? "没写日期"}{!item.applicable && ` · ${item.reason ?? "没写原因"}`}</small>
        </li>
      ))}</ul>}
      <details><summary>尺寸与来源说明</summary><p>{coil.description}</p>{coil.design_K?.note && <p>设计系数：{coil.design_K.note}</p>}</details>
    </>
  );
}

function QuantityDetail({ quantity, coils, quantities, labels, record, now, restored, experiment, onSelect, onReassign }:
  { quantity: Quantity; record?: RouteRecord } & Omit<DetailProps, "selection" | "records" | "onClose">) {
  const inventory = (quantity.coils ?? []).map(item => ({ item, coil: coils.find(coil => coil.id === item.id) }));
  const { loop, timing } = quantity;
  const gap = experiment?.gaps.get(quantity.key);
  const feed = (item: Feed) => {
    const source = quantities.find(other => other.key === item.key);
    return <>{item.source.device} / {item.source.port}{source && `（${source.label}）`}</>;
  };
  return (
    <>
      {gap && <div className="sd-gap" role="note"><b>✕ 所选实验需要：{gap.missing}</b><span>改法：{gap.fix}</span></div>}
      <Block title="从端口到线圈">
        <ol className="sd-chain">
          <li><small>仪器端口</small><strong>{quantity.short_text}</strong><span>{quantity.device_label ?? quantity.device_id ?? "设备没登记"}{quantity.model && ` · ${quantity.model}`}</span></li>
          {loop?.registered ? (loop.series ?? []).map((part, index) => <li key={index} className="part"><small>串联</small><span>{part.name}</span><strong className={part.ohm === null || part.ohm === undefined ? "missing" : undefined}>{ohmText(part.ohm)}</strong></li>)
            : loop && <li className="part"><small>回路</small><strong className="missing">台账里没有 {loop.id}</strong></li>}
          {inventory.map(({ item, coil }) => <li key={item.id}><small>线圈{quantity.coil_confirmed === false ? "（候选，没确认）" : ""}</small>
            {coil ? <button type="button" className="sd-link" onClick={() => onSelect({ kind: "coil", id: coil.id })}>{coil.label}</button> : <strong className="missing">{item.label ?? item.id}（台账里没有）</strong>}</li>)}
          {inventory.length === 0 && quantity.capabilities && <li><small>线圈</small><strong className="missing">没标接哪个线圈</strong></li>}
        </ol>
        {loop?.registered && <p className="muted">{loop.label}{loopStatusText(loop) && `（${loopStatusText(loop)}）`}{typeof loop.series_ohm === "number" && `，串联合计 ${loop.series_ohm} Ω`}</p>}
        {loop?.note && <details><summary>回路备注</summary><p>{loop.note}</p></details>}
        {canReassign(quantity) && <button type="button" onClick={() => onReassign(quantity)}>换端口</button>}
      </Block>
      <Block title="程序记录的设置">
        {record ? <>
          <p><b className={`sd-state ${record.state}`}>{OUTPUT_STATE[record.state].mark} {OUTPUT_STATE[record.state].text}</b> {restored ? "上次存盘的记录，" : ""}{ago(record.updated, now)}</p>
          <dl className="sd-facts">{record.items.map((item, index) => [<dt key={`t${index}`}>{item.name}</dt>, <dd key={`d${index}`} className="mono">{item.value}{item.read !== undefined && <small>（读回 {item.read}）</small>}</dd>])}</dl>
          <p className="muted">这是程序写入和读回时留下的记录，不是仪器现在的读数。</p>
        </> : <p className="muted">没有记录。</p>}
      </Block>
      {inventory.map(({ coil }) => coil && <Block key={coil.id} title={coil.label}><CoilFacts coil={coil} /></Block>)}
      {quantity.capabilities && quantity.capabilities.length > 0 && <Block title="这个端口能输出">
        <span className="st-caps">{quantity.capabilities.map(name => <span key={name} className="st-cap" title={labels[name] ?? name}>{capabilityText(name, labels)}</span>)}</span>
      </Block>}
      <Block title="接线记录">
        <p><WiringPill quantity={quantity} /></p><WiringPath quantity={quantity} />
        {quantity.wiring.status !== "consistent" && <p className="muted">{quantity.wiring.reason}</p>}
      </Block>
      <Block title="触发与时钟">
        <dl className="sd-facts">
          <dt>触发</dt><dd>{timing?.trigger?.length ? timing.trigger.map((item, index) => <div key={index}>{feed(item)}</div>) : "没有接线记录"}</dd>
          <dt>时钟</dt><dd>{timing?.clock ? feed(timing.clock) : "没有接线记录"}</dd>
        </dl>
      </Block>
      <Block title="配置键"><p><code>{quantity.key}</code>{(quantity.aliases ?? []).length > 0 && <span className="muted">，别名 {(quantity.aliases ?? []).join("、")}</span>}</p></Block>
    </>
  );
}

function CoilDetail({ coil, quantities, onSelect }: { coil: Coil; quantities: Quantity[]; onSelect: DetailProps["onSelect"] }) {
  const drivers = (coil.driven_by ?? []).map(key => ({ key, quantity: quantities.find(item => item.key === key) }));
  return (
    <>
      <Block title="接着什么">
        {drivers.length === 0 ? <p>没接任何信号。</p> : <ul className="sd-drivers">{drivers.map(({ key, quantity }) => <li key={key}>
          {quantity ? <button type="button" className="sd-link" onClick={() => onSelect({ kind: "quantity", key })}>{quantity.label}</button> : <code>{key}</code>}
          {quantity && <span className="muted">{quantity.short_text}</span>}
        </li>)}</ul>}
      </Block>
      <Block title="线圈资料"><CoilFacts coil={coil} /></Block>
    </>
  );
}

/** 图右侧的详情：一路信号的完整链，或一个线圈的资料。 */
export function DetailPanel(props: DetailProps) {
  const { selection, quantities, coils, onClose } = props;
  const quantity = selection.kind === "quantity" ? quantities.find(item => item.key === selection.key) : undefined;
  const coil = selection.kind === "coil" ? coils.find(item => item.id === selection.id) : undefined;
  if (!quantity && !coil) return null;
  return (
    <aside className="sd-detail" aria-label="详情" onKeyDown={event => { if (event.key === "Escape") onClose(); }}>
      <header>
        <div><h2>{quantity?.label ?? coil!.label}</h2>{coil && <span className={`sd-coil-state ${coil.state}`}>{COIL_STATE[coil.state]}</span>}</div>
        <button type="button" className="secondary" aria-label="关闭详情" onClick={onClose}><X size={16} aria-hidden="true" /></button>
      </header>
      {quantity ? <QuantityDetail {...props} quantity={quantity} record={props.records.get(quantity.key)} />
        : <CoilDetail coil={coil!} quantities={quantities} onSelect={props.onSelect} />}
    </aside>
  );
}
