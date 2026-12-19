import { TriangleAlert, Unplug } from "lucide-react";
import { useState, type KeyboardEvent } from "react";

import { coilCard, COIL_STATE, resistorText, shortLabel, timingLines, WIRING_STATUS, type Card, type DiagramModel, type ExperimentView } from "./classify";
import {
  BARREL, barrelArcs, cardLeaders, cardRows, cardSlots, CELL, coilMarks, DETECTOR_X, END_X, HOLE, layoutDiagram, LEAD_GAP, PROBE_X, REACH, SIDE_X, textLines, WIDTH,
  type CardId, type Leader, type Mark, type RowExtent, type View,
} from "./geometry";
import { ago, OUTPUT_STATE, type RouteRecord } from "./monitor";
import { pumpState } from "./pump";
import { Beam, NeededPump, PumpPath } from "./PumpPath";
import type { BeamGeometry, Coil, Quantity, Selection } from "./types";

type DiagramProps = {
  /** 装置登记的光路与所选实验需要的光路。 */
  beam?: BeamGeometry | null;
  needed?: BeamGeometry | null;
  model: DiagramModel;
  quantities: Quantity[];
  records: Map<string, RouteRecord>;
  now: number;
  timing: boolean;
  experiment?: ExperimentView;
  selection?: Selection;
  onSelect: (selection: Selection) => void;
};

/** 接在平衡探测器后面的读出；线圈电流示波器接在采样电阻上，不算。 */
const DETECTOR_KEYS = new Set(["lockin_demod0", "scope_waveform"]);

const cx = (...names: (string | false | undefined)[]) => names.filter(Boolean).join(" ");
type Gap = { missing: string; fix: string };
const gapText = (gap: Gap) => `✕ 缺 ${gap.missing}`;
const fixText = (gap: Gap) => `改法：${gap.fix}`;
const path = (points: [number, number][]) => points.map(([x, y], index) => `${index ? "L" : "M"}${x} ${y}`).join(" ");

function markShape(mark: Mark, key: string | number, className: string) {
  if (mark.kind === "rect") return <rect key={key} className={className} x={mark.x} y={mark.y} width={mark.w} height={mark.h} rx={Math.min(2, mark.w / 4, mark.h / 4)} />;
  if (mark.kind === "dot") return <circle key={key} className={className} cx={mark.x} cy={mark.y} r={mark.r} />;
  const ring = (r: number) => `M${-r} 0A${r} ${r} 0 1 0 ${r} 0A${r} ${r} 0 1 0 ${-r} 0Z`;
  return <path key={key} className={className} fillRule="evenodd" d={`${ring(mark.r + mark.width / 2)} ${ring(mark.r - mark.width / 2)}`} />;
}

/** 一个线圈在一个视图里的图形；键盘只停在它第一次出现的视图，另一处只响应鼠标。 */
function CoilShape({ coil, view, className, keyboard, onSelect, onHover }: {
  coil: Coil; view: View; className: string; keyboard: boolean; onSelect: () => void; onHover: (over: boolean) => void;
}) {
  const marks = coilMarks(coil, view);
  if (!marks.length) return null;
  const label = `${coil.label}，${COIL_STATE[coil.state]}`;
  const access = keyboard ? {
    role: "button", tabIndex: 0, "aria-label": label,
    onKeyDown: (event: KeyboardEvent) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelect(); } },
  } : { "aria-hidden": true as const };
  return (
    <g className={className} data-coil={coil.id} onClick={onSelect} onMouseEnter={() => onHover(true)} onMouseLeave={() => onHover(false)} {...access}>
      <title>{label}</title>
      {marks.map((mark, index) => markShape(mark, `hit${index}`, "sd-hit"))}
      {marks.map((mark, index) => markShape(mark, index, mark.part))}
    </g>
  );
}

function Resistor({ at: [x, y], label, side }: { at: [number, number]; label: NonNullable<ReturnType<typeof resistorText>>; side: Leader["label"] }) {
  return (
    <g className={cx("sd-resistor", !label.known && "unknown")}>
      <title>{label.hint}</title>
      <rect x={x - 5} y={y - 12} width={10} height={24} rx={1.5} />
      <text x={x + (side === "left" ? -11 : 11)} y={y + 4} textAnchor={side === "left" ? "end" : "start"}>{label.text}</text>
    </g>
  );
}

function Axes({ x, y, right, inward }: { x: number; y: number; right: string; inward: string }) {
  return (
    <g className="sd-axes" transform={`translate(${x} ${y})`} aria-hidden="true">
      <path d="M0 0H30M0 0V-30" markerEnd="url(#sd-axis-arrow)" /><path d="M0 0H30" markerEnd="url(#sd-axis-arrow)" />
      <circle r={5} />{inward === "⊗" ? <path d="M-3.4 -3.4L3.4 3.4M-3.4 3.4L3.4 -3.4" /> : <circle className="dot" r={1.6} />}
      <text x={38} y={4}>{right}</text><text x={-4} y={-38}>Y</text><text x={-18} y={5}>{right === "Z" ? "X" : "Z"}</text>
    </g>
  );
}

function Row({ quantity, record, now, timing, gap, dimmed, selected, related, onSelect, onHover }: {
  quantity: Quantity; record?: RouteRecord; now: number; timing?: string[]; gap?: Gap;
  dimmed: boolean; selected: boolean; related: boolean; onSelect: () => void; onHover: (over: boolean) => void;
}) {
  const state = record && OUTPUT_STATE[record.state];
  const { status } = quantity.wiring;
  const wiring = WIRING_STATUS[status];
  const spoken = [quantity.label, quantity.short_text, state && `${state.hint} ${record!.headline}`, status === "mismatch" || status === "unwired" ? wiring.hint : "",
    gap && `缺 ${gap.missing}`, dimmed && "所选实验不用"].filter(Boolean).join("，");
  return (
    <button type="button" className={cx("sd-row", dimmed && "dim", gap && "bad", selected && "selected", related && "related")}
      data-key={quantity.key} aria-pressed={selected} aria-label={spoken} onClick={onSelect}
      onMouseEnter={() => onHover(true)} onMouseLeave={() => onHover(false)} onFocus={() => onHover(true)} onBlur={() => onHover(false)}>
      <span className="name"><strong title={quantity.label}>{shortLabel(quantity)}</strong>{record && !(now - (record.updated ?? 0) < 60) && <time>{ago(record.updated, now)}</time>}</span>
      <span className="port" title={quantity.endpoint_text}>
        <span>{quantity.short_text}</span>
        {status === "mismatch" && <em className="bad" title={wiring.hint}><TriangleAlert size={12} aria-hidden="true" />对不上</em>}
        {status === "unwired" && <em title={wiring.hint}><Unplug size={12} aria-hidden="true" /></em>}
      </span>
      {record && state && <span className="record">
        <b className={record.state} title={state.hint}>{state.mark} {state.text}</b>
        <span className="value" title={record.headline}>{record.headline}</span>
      </span>}
      {timing?.map(line => <span className="timing" key={line} title={line}>{line}</span>)}
      {timing?.length === 0 && <span className="timing none">触发、时钟没有记录</span>}
      {gap && <span className="gap"><b>{gapText(gap)}</b><span>{fixText(gap)}</span></span>}
    </button>
  );
}

export function SetupDiagram({ beam, needed, model, quantities, records, now, timing, experiment, selection, onSelect }: DiagramProps) {
  const [hover, setHover] = useState<Selection>();
  const timingOf = (item: Quantity) => timing ? timingLines(item, quantities) : undefined;
  const slots = cardSlots(beam);
  const pump = pumpState(records);
  const together = beam === "bell-bloom";
  const extents = (card: Card) => card.rows.map((item): RowExtent => {
    const gap = experiment?.gaps.get(item.key);
    return { record: records.has(item.key), timing: timing ? Math.max(1, timingOf(item)!.length) : 0, alert: gap ? textLines(slots[card.id], gapText(gap)) + textLines(slots[card.id], fixText(gap)) : 0 };
  });
  const layout = layoutDiagram(Object.fromEntries(model.cards.map(card => [card.id, extents(card)])) as Record<CardId, RowExtent[]>, beam);
  const { cy, cards: boxes } = layout;
  const focus = hover ?? selection;

  const usesCoil = (key: string, coil: Coil) => (coil.driven_by ?? []).includes(key);
  const relatedCoil = (coil: Coil) => focus?.kind === "coil" ? focus.id === coil.id : focus ? usesCoil(focus.key, coil) : false;
  const relatedRow = (item: Quantity) => focus?.kind === "coil" && (item.coils ?? []).some(coil => coil.id === focus.id);
  const dimRow = (item: Quantity) => Boolean(experiment && !experiment.used.has(item.key));
  const dimCard = (card: Card) => Boolean(experiment) && card.rows.every(dimRow);
  const hoverOf = (target: Selection) => (over: boolean) => setHover(over ? target : undefined);

  const coilClass = (coil: Coil) => cx("sd-coil", coil.state, coilCard(model, coil) && `tone-${coilCard(model, coil)}`, relatedCoil(coil) && "related",
    selection?.kind === "coil" && selection.id === coil.id && "selected",
    Boolean(experiment) && !(coil.driven_by ?? []).some(key => experiment!.used.has(key)) && "dim");
  const coils = (view: View) => model.coils.map(coil => {
    const target: Selection = { kind: "coil", id: coil.id };
    return <CoilShape key={coil.id} coil={coil} view={view} className={coilClass(coil)} onHover={hoverOf(target)}
      keyboard={view === "side" || !coilMarks(coil, "side").length} onSelect={() => onSelect(target)} />;
  });
  const find = (slot: string) => model.coils.find(coil => `${coil.shape}-${coil.axis}` === slot);
  const caption = (slot: string, x: number, y: number, anchor: "start" | "middle" | "end" = "start") => {
    const coil = find(slot);
    return coil && <text className={cx("sd-caption", coilClass(coil))} x={x} y={y} textAnchor={anchor}>{coil.label.replace("线圈", "").replace(/\s+/g, " ").trim()}{coil.state === "connected" ? "" : ` · ${COIL_STATE[coil.state]}`}</text>;
  };
  const leaders = model.cards.flatMap(card => card.drive ? cardLeaders(card.id, card.coils, layout).map(item => ({ ...item, card, drive: card.drive! })) : []);
  const plain = (id: CardId) => cx("sd-leader", `tone-${id}`, dimCard(model.cards.find(card => card.id === id)!) && "dim");
  const has = (id: CardId) => model.cards.some(card => card.id === id && card.rows.length > 0);
  const dimOf = (id: CardId) => has(id) && dimCard(model.cards.find(card => card.id === id)!);
  const probeY = cy - (together ? 5.5 : 0);
  /** 垂直纸面、射向读者的光。 */
  const outward = (tone: "pump" | "probe", x: number, r: number) => <g className={cx("sd-light", `tone-${tone}`, dimOf(tone) && "dim")} aria-hidden="true">
    <title>{`${tone === "pump" ? "Pump" : "Probe"} 光垂直纸面，射向读者`}</title><circle className="out" cx={x} cy={cy} r={r} /><circle className="out dot" cx={x} cy={cy} r={2} />
  </g>;

  return (
    <svg className="sd-svg" viewBox={`0 0 ${WIDTH} ${layout.height}`} role="group" aria-label="装置剖面图：左边侧视，右边端视">
      <defs>
        <marker id="sd-axis-arrow" viewBox="0 0 8 8" refX="6" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 1L7 4L0 7Z" /></marker>
        <pattern id="sd-winding" width="5.2" height="5.2" patternUnits="userSpaceOnUse"><circle cx="2.6" cy="2.6" r="1.5" /></pattern>
      </defs>

      <g className="sd-titles">
        <text x={118} y={cy - 128}>侧视</text>
        <text x={598} y={cy - 140}>端视<tspan className="note" dx={6}>从 +Z 端看</tspan></text>
      </g>
      <Axes x={50} y={cy + 118} right="Z" inward="⊗" />
      <Axes x={656} y={cy + 128} right="X" inward="⊙" />

      <g transform={`translate(${SIDE_X} ${cy})`}>
        <rect className="sd-bore" x={-BARREL.half} y={-BARREL.inner} width={2 * BARREL.half} height={2 * BARREL.inner} />
        {[-BARREL.outer, BARREL.inner].flatMap(y => [-BARREL.half, HOLE.y].map(x =>
          <rect key={`${x}:${y}`} className="sd-wall" x={x} y={y} width={BARREL.half - HOLE.y} height={BARREL.outer - BARREL.inner} rx={1.5} />))}
        <circle className="sd-hole" r={HOLE.x}><title>桶壁通孔，Probe 光从这里穿过</title></circle>
        <text className="sd-caption" x={BARREL.half - 8} y={-BARREL.inner + 20} textAnchor="end">磁屏蔽桶</text>
        <line className="sd-center" x1={CELL} x2={BARREL.half + 18} y1={0} y2={0} />
        {coils("side")}
        {caption("cosine-x", BARREL.half + 6, -109)}
        {caption("helmholtz-y", 76, -28)}
        {caption("helmholtz-z", 42, -72)}
        {caption("helmholtz-x", 52, 58)}
      </g>
      <g transform={`translate(${END_X} ${cy})`}>
        {barrelArcs().map(arc => <path key={arc} className="sd-wall" d={arc} />)}
        {coils("end")}
      </g>

      {has("pump") && <PumpPath beam={beam} cy={cy} card={boxes.pump} mapped={key => quantities.some(item => item.key === key)} dim={dimOf("pump")}
        onSelect={key => onSelect({ kind: "quantity", key })} />}
      {beam && needed && needed !== beam && <NeededPump beam={needed} cy={cy} />}
      <g className={cx("sd-light tone-probe", dimOf("probe") && "dim")}>
        {has("probe") && <path className="sd-leader" d={path([[PROBE_X, boxes.probe.y], [PROBE_X, cy + 11]])} />}
        <rect className="source" x={PROBE_X - 14} y={cy - 11} width={28} height={22} rx={4} />
        <Beam points={[[PROBE_X - 14, probeY], [DETECTOR_X + 15, probeY]]} />
        <text x={996} y={cy - 18} textAnchor="end">Probe 光</text>
      </g>
      <g className="sd-cell">
        {[SIDE_X, END_X].map(x => <rect key={x} x={x - CELL} y={cy - CELL} width={2 * CELL} height={2 * CELL} rx={3} />)}
        {[SIDE_X, END_X].map(x => <text key={x} x={x} y={cy - CELL - 6} textAnchor="middle">气室</text>)}
      </g>
      {together && has("pump") ? <>{outward("probe", SIDE_X - 5, 4.6)}{outward("pump", SIDE_X + 5, 4.6)}</> : outward("probe", SIDE_X, 6)}
      {beam === "mx" && has("pump") && outward("pump", END_X, 6)}
      <g className={cx("sd-leader tone-readout", quantities.filter(item => DETECTOR_KEYS.has(item.key)).every(dimRow) && Boolean(experiment) && "dim")}>
        {has("readout") && <path className="sd-leader" d={path([[DETECTOR_X, boxes.readout.y], [DETECTOR_X, cy + 14]])} />}
        <rect className="sd-detector" x={DETECTOR_X - 14} y={cy - 14} width={28} height={28} rx={4} />
        <path className="sd-detector" d={`M${DETECTOR_X - 6} ${cy - 8}v16M${DETECTOR_X - 6} ${cy - 8}a8 8 0 0 1 0 16`} />
        <text className="sd-caption" x={DETECTOR_X} y={cy - 21} textAnchor="middle">平衡探测器</text>
      </g>
      {has("heat") && <g className={plain("heat")}>
        <path className="halo" d={path([[SIDE_X, boxes.heat.y], [SIDE_X, cy + CELL + 4]])} />
        <path className="sd-leader" d={path([[SIDE_X, boxes.heat.y], [SIDE_X, cy + CELL + 4]])} />
        <circle className="end" cx={SIDE_X} cy={cy + CELL + 4} r={3} />
      </g>}

      {leaders.map(({ card, coil, leader, drive }) => {
        const resistor = resistorText(drive);
        const [endX, endY] = leader.points[leader.points.length - 1];
        return (
          <g key={`${card.id}:${coil.id}`} data-leader={`${card.id}:${coil.id}`}
            className={cx("sd-leader", `tone-${card.id}`, coil.state === "candidate" && "candidate", relatedCoil(coil) && "related", experiment?.gaps.has(drive.key) && "bad", dimRow(drive) && "dim")}>
            <path className="halo" d={path(leader.points)} /><path className="sd-leader" d={path(leader.points)} />
            <circle className="end" cx={endX} cy={endY} r={3} />
            {resistor && leader.resistor && <Resistor at={leader.resistor} label={resistor} side={leader.label} />}
          </g>
        );
      })}

      <g className="sd-key" transform={`translate(${END_X} ${cy + REACH + LEAD_GAP / 2})`}>
        {find("cosine-x") && <g className={coilClass(find("cosine-x")!)}><circle className="wire" cx={-74} cy={-4} r={3.4} /><text x={-66} y={0}>Cosine X</text></g>}
        {find("cosine-y") && <g className={coilClass(find("cosine-y")!)}><rect className="wire" x={10} y={-7.2} width={6.4} height={6.4} /><text x={21} y={0}>Cosine Y</text></g>}
      </g>

      {model.cards.map(card => {
        const box = boxes[card.id];
        const slot = slots[card.id];
        const heights = cardRows(extents(card), slot.columns);
        return (
          <foreignObject key={card.id} x={box.x} y={box.y} width={box.w} height={box.h}>
            <div className={cx("sd-card", `tone-${card.id}`, dimCard(card) && card.rows.length > 0 && "dim", !card.rows.length && "unmapped")} role="group" aria-label={card.title} data-card={card.id}>
              <div className="head"><strong title={card.title}>{card.title}</strong>{card.id === "pump" && pump && <span className={cx("state", pump.lit && "lit")} title={pump.hint}>{pump.lit ? "●" : "○"} {pump.text}</span>}{card.rows.length > 0 && card.note && <span className="state">{card.note}</span>}{card.rows.length > 0 && card.notes.map(note => <em key={note}>{note}</em>)}</div>
              {card.rows.length === 0 ? <p>{card.notes.join("，")}</p>
                : <div className="rows" style={{ gridTemplateColumns: `repeat(${slot.columns}, minmax(0, 1fr))`, gridTemplateRows: heights.map(value => `${value}px`).join(" ") }}>
                  {card.rows.map(item => <Row key={item.key} quantity={item} record={records.get(item.key)} now={now} timing={timingOf(item)}
                    gap={experiment?.gaps.get(item.key)} dimmed={dimRow(item)} related={relatedRow(item)}
                    selected={selection?.kind === "quantity" && selection.key === item.key} onHover={hoverOf({ kind: "quantity", key: item.key })}
                    onSelect={() => onSelect({ kind: "quantity", key: item.key })} />)}
                </div>}
            </div>
          </foreignObject>
        );
      })}
    </svg>
  );
}
