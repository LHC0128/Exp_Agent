import { capabilityText, ohmText, WIRING_STATUS } from "./classify";
import type { Quantity } from "./types";

const endpointText = (item: { device: string; port: string }) => `${item.device} / ${item.port}`;

export function WiringPill({ quantity }: { quantity: Quantity }) {
  const meta = WIRING_STATUS[quantity.wiring.status];
  return <span className={`st-pill ${meta.tone}`} title={meta.hint}>{meta.label}</span>;
}

/** 沿接线从驱动端口到线圈的全部端口。 */
export function WiringPath({ quantity }: { quantity: Quantity }) {
  const { port, path = [] } = quantity.wiring;
  if (!port || !path.length) return null;
  return <span className="st-path mono" aria-label={`${quantity.label} 接线通路`}>{[port, ...path].map(endpointText).join(" → ")}</span>;
}

function CoilLoop({ item }: { item: Quantity }) {
  const coils = item.coils ?? [];
  if (!coils.length && !item.loop) return <span className="muted">—</span>;
  return (
    <div className="st-stack">
      {coils.map(coil => <span key={coil.id}>{coil.registered ? coil.label : <>{coil.id}<em className="st-flag">台账里没有</em></>}</span>)}
      {item.coil_confirmed === false && <small className="muted">接哪个线圈还没确认</small>}
      {item.loop && <small className="muted">
        {item.loop.registered ? item.loop.label : `${item.loop.id}（台账里没有）`}
        {item.loop.registered && `：${(item.loop.series ?? []).map(part => `${part.name} ${ohmText(part.ohm)}`).join(" + ") || "没有串联元件"}`}
        {typeof item.loop.series_ohm === "number" && `，合计 ${item.loop.series_ohm} Ω`}
      </small>}
    </div>
  );
}

/** 按物理量列出的完整信息。 */
export function QuantityTable({ items, labels }: { items: Quantity[]; labels: Record<string, string> }) {
  return (
    <div className="st-table" role="table" aria-label="明细表">
      <div className="st-row head" role="row">
        <span role="columnheader">物理量</span><span role="columnheader">仪器与端口</span><span role="columnheader">线圈与回路</span>
        <span role="columnheader">能输出什么</span><span role="columnheader">接线记录</span>
      </div>
      {items.map(item => (
        <div className="st-row" role="row" key={item.key}>
          <span role="cell" className="st-stack">
            <strong>{item.label}</strong><code className="small">{item.key}</code>
            {(item.aliases ?? []).length > 0 && <small className="muted">别名 {(item.aliases ?? []).join("、")}</small>}
          </span>
          <span role="cell" className="st-stack">
            <span>{item.device_label ?? item.device_id ?? "—"}{item.model && <small className="muted"> · {item.model}</small>}</span>
            <code className="small">{item.endpoint_text}</code>
          </span>
          <span role="cell"><CoilLoop item={item} /></span>
          <span role="cell">{item.capabilities?.length
            ? <span className="st-caps">{item.capabilities.map(name => <span key={name} className="st-cap" title={name}>{capabilityText(name, labels)}</span>)}</span>
            : <span className="muted">—</span>}</span>
          <span role="cell" className="st-stack">
            <span><WiringPill quantity={item} /></span><WiringPath quantity={item} />
            {item.wiring.status !== "consistent" && <small className="muted">{item.wiring.reason}</small>}
          </span>
        </div>
      ))}
    </div>
  );
}
