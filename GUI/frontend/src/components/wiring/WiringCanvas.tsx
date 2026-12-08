import type { KeyboardEvent, ReactNode } from "react";

import { PIN_SIZE, type Layout, type LayoutBox, type LayoutLink, type LayoutTrunk, type PinSide } from "./wiringLayout";
import { endpointKey, sameEndpoint, type WiringEndpoint } from "./wiringTypes";

function activate(event: KeyboardEvent, action: () => void) {
  if (event.key !== "Enter" && event.key !== " ") return;
  event.preventDefault();
  action();
}

const sideName: Record<PinSide, string> = { top: "输入", bottom: "输出", left: "左", right: "右" };

/** 简化画布：器件只留名称，端口画成小方块；不做拖拽定位。 */
export function WiringCanvas({ layout, selectedLink, pending, focusDevice = null, focusEndpoint = null, fitWidth = false, disabled, onPortClick, onLinkClick, onFocusDevice, onFocusEndpoint }: {
  layout: Layout;
  selectedLink: number | null;
  pending: WiringEndpoint | null;
  focusDevice?: string | null;
  focusEndpoint?: WiringEndpoint | null;
  fitWidth?: boolean;
  disabled: boolean;
  onPortClick: (endpoint: WiringEndpoint) => void;
  onLinkClick: (index: number) => void;
  onFocusDevice?: (device: string | null) => void;
  onFocusEndpoint?: (endpoint: WiringEndpoint | null) => void;
}) {
  // 悬停端口时只高亮它连的线，其次是悬停器件时高亮与它相连的线；其余淡化。
  const related = (link: LayoutLink) => {
    if (focusEndpoint) return sameEndpoint(link.a, focusEndpoint) || sameEndpoint(link.b, focusEndpoint);
    return focusDevice === null || link.devices.includes(focusDevice);
  };
  const trunkRelated = (trunk: LayoutTrunk) => trunk.linkIndexes.some(index => related(layout.links[index]));
  const control = (box: LayoutBox, endpoint: WiringEndpoint, side: PinSide, body: ReactNode) => {
    const pressed = pending !== null && sameEndpoint(pending, endpoint);
    const click = () => { if (!disabled) onPortClick(endpoint); };
    const repeated = box.pins.filter(pin => pin.port === endpoint.port).length > 1;
    return <g key={`${endpointKey(endpoint)}#${side}`} className={`wiring-pin-group${pressed ? " pending" : ""}`}
      role="button" tabIndex={disabled ? -1 : 0} aria-pressed={pressed}
      aria-label={`连接端口：${box.name} / ${endpoint.port}${repeated ? `（${sideName[side]}）` : ""}`}
      data-port-key={endpointKey(endpoint)} data-port-side={side}
      onClick={click} onKeyDown={event => activate(event, click)}
      onMouseEnter={() => onFocusEndpoint?.(endpoint)} onMouseLeave={() => onFocusEndpoint?.(null)}>
      <title>{`${box.name} / ${endpoint.port}（${sideName[side]}）`}</title>
      {body}
    </g>;
  };
  const pinControls = (box: LayoutBox) => box.pins.map(pin => {
    const endpoint = { device: box.name, port: pin.port };
    const inset = pin.side === "top" ? { x: pin.x - PIN_SIZE / 2, y: box.y }
      : pin.side === "bottom" ? { x: pin.x - PIN_SIZE / 2, y: box.y + box.height - PIN_SIZE }
        : pin.side === "left" ? { x: box.x, y: pin.y - PIN_SIZE / 2 }
          : { x: box.x + box.width - PIN_SIZE, y: pin.y - PIN_SIZE / 2 };
    return control(box, endpoint, pin.side, <>
      <rect className="wiring-pin-hit" x={inset.x - 4} y={inset.y - 4} width={PIN_SIZE + 8} height={PIN_SIZE + 8} />
      <rect className={`wiring-pin channel-${pin.channel}`} x={inset.x} y={inset.y} width={PIN_SIZE} height={PIN_SIZE} rx={3} />
    </>);
  });
  return <div className="wiring-canvas-section">
    <svg className={`wiring-canvas${fitWidth ? " fit" : ""}`} role="group" aria-label="接线画布"
      viewBox={`0 0 ${layout.width} ${layout.height}`} preserveAspectRatio="xMidYMin meet"
      width={fitWidth ? undefined : layout.width} height={fitWidth ? undefined : layout.height}>
      {layout.boxes.map(box => <g key={box.name} className={`wiring-box${box.name === focusDevice ? " focus" : ""}`} data-device={box.name}
        onMouseEnter={() => onFocusDevice?.(box.name)} onMouseLeave={() => onFocusDevice?.(null)}>
        <rect className="wiring-box-frame" x={box.x} y={box.y} width={box.width} height={box.height} rx={8} />
        <text className="wiring-box-title" x={box.x + box.width / 2} y={box.nameY + 5} textAnchor="middle">{box.name}</text>
      </g>)}
      {layout.trunks.map(trunk => <path key={`trunk-${trunk.key}`} className={`wiring-trunk tone-${trunk.tone}${trunkRelated(trunk) ? "" : " dim"}`} d={trunk.path} />)}
      {layout.links.map(link => {
        const selected = selectedLink === link.index;
        const click = () => { if (!disabled) onLinkClick(link.index); };
        return <g key={link.key} className={`wiring-line kind-${link.kind} tone-${link.tone}${selected ? " selected" : ""}${related(link) ? "" : " dim"}`}
          role="button" tabIndex={disabled ? -1 : 0} aria-pressed={selected}
          aria-label={`选择连线：${link.text}`}
          onClick={click} onKeyDown={event => activate(event, click)}>
          <path className="wiring-line-hit" d={link.path} />
          <path className="wiring-line-stroke" d={link.path} />
          {/* 标签只在选中时绘制：多条线共用同一中点时标签会叠在一起，完整标签在连线列表与链路文本里。 */}
          {selected && link.label && <text className="wiring-line-label" x={link.labelX} y={link.labelY - 6} textAnchor="middle">{link.label}</text>}
        </g>;
      })}
      {layout.boxes.map(box => <g key={`ports-${box.name}`}>{pinControls(box)}</g>)}
    </svg>
  </div>;
}
