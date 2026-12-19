import { CELL, END_X, LEAD_GAP, REACH, SIDE_X, type Box } from "./geometry";
import { BEAM, PUMP_CARRIER, PUMP_GATE, PUMP_LASER, PUMP_POWER } from "./pump";
import type { BeamGeometry } from "./types";

type Point = [number, number];
const path = (points: Point[]) => points.map(([x, y], index) => `${index ? "L" : "M"}${x} ${y}`).join(" ");

/** 一束光：宽的淡色光带、细的中心线、末端箭头；dashed 是还没有的光路。 */
export function Beam({ points, dashed }: { points: Point[]; dashed?: boolean }) {
  const [endX, endY] = points[points.length - 1], [fromX] = points[points.length - 2];
  const back = fromX < endX ? -1 : 1;
  const line = path([...points.slice(0, -1), [endX + back * 7, endY]]);
  return <g className={dashed ? "dashed" : undefined}>
    <path className="beam" d={path(points)} /><path className="ray" d={line} />
    <path className="head" d={`M${endX} ${endY}l${back * 10} -5v10Z`} />
  </g>;
}

/** Pump 光到气室的最后一段；Bell-Bloom 时与 Probe 并行，画在它旁边。 */
const toCell = (beam: BeamGeometry, from: Point, cy: number, beside: number): Point[] => beam === "mx"
  ? [from, [SIDE_X - CELL - 1, cy]] : [from, [from[0], cy + beside], [END_X + CELL + 1, cy + beside]];

/** 所选实验需要、但现在没有的 Pump 光路。 */
export function NeededPump({ beam, cy }: { beam: BeamGeometry; cy: number }) {
  return <g className="sd-light tone-pump sd-needed" data-needed={beam}>
    <title>{`这个实验要 ${BEAM[beam].name}：${BEAM[beam].hint}`}</title>
    {beam === "mx" ? <><Beam dashed points={toCell("mx", [20, cy], cy, 0)} /><text x={20} y={cy - 12}>Pump 改到这里</text></>
      : <><Beam dashed points={toCell("bell-bloom", [945, cy - 104], cy, -9)} /><text x={996} y={cy - 112} textAnchor="end">Pump 改到这里</text></>}
  </g>;
}

/** Pump 链路各器件的中心；Mx 从左侧沿 Z 进，Bell-Bloom 从右侧并入 Probe 光。 */
const PLACES = {
  mx: { laser: [30, 0], aom: [80, 0], gate: [80, -46], label: [16, 27] },
  "bell-bloom": { laser: [955, 160], aom: [955, 122], gate: [906, 122], label: [936, 164] },
} satisfies Record<BeamGeometry, Record<string, Point>>;

type PumpPathProps = {
  /** 装置登记的光路；没登记时按 Mx 画并写明。 */
  beam?: BeamGeometry | null;
  cy: number;
  card: Box;
  mapped: (key: string) => boolean;
  dim: boolean;
  onSelect: (key: string) => void;
};

/** 现在的 Pump 光路：激光 → AOM → 气室，RF 开关决定 AOM 载波通不通。点器件打开对应的一路。 */
export function PumpPath({ beam, cy, card, mapped, dim, onSelect }: PumpPathProps) {
  const shown = beam ?? "mx", mx = shown === "mx";
  const at = ([x, y]: Point): Point => [x, cy + y];
  const { laser, aom, gate, label } = PLACES[shown];
  const [lx, ly] = at(laser), [ax, ay] = at(aom), [gx, gy] = at(gate), [tx, ty] = at(label);
  const hasAom = mapped(PUMP_CARRIER), hasGate = hasAom && mapped(PUMP_GATE);
  const box = (key: string, name: string, hint: string, [x, y]: Point, w: number) => <g className="sd-part" onClick={() => onSelect(key)}>
    <title>{hint}</title><rect x={x - w / 2} y={y - 10} width={w} height={20} rx={4} /><text x={x} y={y + 4} textAnchor="middle">{name}</text>
  </g>;
  const exit: Point = hasAom ? mx ? [ax + 17, ay] : [ax, ay - 10] : mx ? [lx + 14, ly] : [lx, ly - 11];
  return <g className={`sd-light tone-pump${dim ? " dim" : ""}`} data-beam={beam ?? "unknown"}>
    <path className="sd-leader" d={mx ? path([[lx, card.y + card.h], [lx, ly - 11]])
      : path([[card.x + card.w - 14, card.y], [card.x + card.w - 14, cy + REACH + LEAD_GAP - 10], [lx, cy + REACH + LEAD_GAP - 10], [lx, ly + 11]])} />
    {mx && hasAom && <path className="sd-leader" d={path([[ax, card.y + card.h], [ax, (hasGate ? gy : ay) - 10]])} />}
    {hasAom && <path className="link" d={mx ? `M${lx + 14} ${ly}H${ax - 17}` : `M${lx} ${ly - 11}V${ay + 10}`} />}
    {hasGate && <path className="sd-leader" d={mx ? `M${gx} ${gy + 10}V${ay - 10}` : `M${gx + 24} ${gy}H${ax - 17}`} />}
    <Beam points={toCell(shown, exit, cy, 5.5)} dashed={!beam} />
    {!mx && <path className="combiner" d={`M${ax - 7} ${cy - 1.5}l14 14`}><title>Pump 与 Probe 在这里合成一束</title></path>}
    <rect className="source" x={lx - 14} y={ly - 11} width={28} height={22} rx={4} onClick={() => onSelect(mapped(PUMP_LASER) ? PUMP_LASER : PUMP_POWER)}><title>Pump 激光器</title></rect>
    {hasAom && box(PUMP_CARRIER, "AOM", "声光调制器：Pump 光移频后进气室，移频量就是载波频率；没有载波就没有光", [ax, ay], 34)}
    {hasGate && box(PUMP_GATE, "RF 开关", "时序信号控制 AOM 载波的通断：一直通是连续泵浦，按拉莫尔频率开关是周期泵浦", [gx, gy], 48)}
    <text x={tx} y={ty} textAnchor={mx ? "start" : "end"}>Pump 光</text>
    {!beam && <text x={tx} y={ty + 15}>光路没登记</text>}
  </g>;
}
