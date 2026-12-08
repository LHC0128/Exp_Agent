import { checklistItems } from "./wiringChecklist";
import { linkText, type WiringComparison, type WiringLink } from "./wiringTypes";

const text = (link: WiringLink) => linkText({
  a: link.a, b: link.b, kind: link.kind === "internal" ? "internal" : "cable",
  label: link.label ?? "", cable: link.cable ?? null, note: link.note ?? null,
});

/** 按仪器分组的拆 / 接 / 设清单，每项可勾选；内部信号只列出变化，不进清单。 */
export function WiringDiffPanel({ comparison, source, ticked, onToggle }: {
  comparison: WiringComparison;
  source: string;
  ticked: ReadonlySet<string>;
  onToggle: (id: string, checked: boolean) => void;
}) {
  const { diff, checklist } = comparison;
  const items = checklistItems(checklist);
  const count = (action: string) => items.filter(item => item.action === action).length;
  const internal = [
    ...(diff.internal_remove ?? []).map(link => `移除 ${text(link)}`),
    ...(diff.internal_add ?? []).map(link => `新增 ${text(link)}`),
  ];
  return <div className="wiring-diff" aria-label="接线清单">
    <p className="wiring-diff-source">{source}</p>
    <p className="wiring-diff-summary">
      拆 {count("remove")} · 接 {count("add")} · 设 {count("set")}；保持不变 {(diff.keep ?? []).length} 条连线
    </p>
    {items.length === 0 && <p>当前接线已满足目标，无需改动。</p>}
    {(checklist.groups ?? []).map(group => <section key={group.device} className="wiring-checklist-group" aria-label={group.device}>
      <h4>{group.device}</h4>
      <ul>{(group.items ?? []).map(item => <li key={item.id} className={`wiring-checklist-item ${item.action}`}>
        <label>
          <input type="checkbox" checked={ticked.has(item.id)} aria-label={`${group.device}：${item.text}`}
            onChange={event => onToggle(item.id, event.target.checked)} />
          <span>{item.text}</span>
        </label>
      </li>)}</ul>
    </section>)}
    {internal.length > 0 && <section aria-label="内部信号变化（不涉及插拔）">
      <h4>内部信号变化（不涉及插拔）</h4>
      <ul>{internal.map((item, index) => <li key={`internal-${index}`}>{item}</li>)}</ul>
    </section>}
  </div>;
}
