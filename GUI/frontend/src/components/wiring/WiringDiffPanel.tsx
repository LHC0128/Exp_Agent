import { linkText, type WiringDiff, type WiringLink } from "./wiringTypes";

function Section({ title, items, empty }: { title: string; items: string[]; empty: string }) {
  return <section aria-label={title}>
    <h4>{title}（{items.length}）</h4>
    {items.length ? <ul>{items.map((item, index) => <li key={`${title}-${index}`}>{item}</li>)}</ul> : <p>{empty}</p>}
  </section>;
}

const text = (link: WiringLink) => linkText({
  a: link.a, b: link.b, kind: link.kind === "internal" ? "internal" : "cable",
  label: link.label ?? "", cable: link.cable ?? null, note: link.note ?? null,
});

/** 拆 / 接 / 设三段差异；内部信号只列出变化，不进拆接清单。 */
export function WiringDiffPanel({ diff, source }: { diff: WiringDiff; source: string }) {
  const settings = (diff.settings ?? []).map(change =>
    `${change.device} / ${change.item}：${change.current_value || "未记录"} → ${change.target_value || "目标未要求"}`);
  const internal = [
    ...(diff.internal_remove ?? []).map(link => `移除 ${text(link)}`),
    ...(diff.internal_add ?? []).map(link => `新增 ${text(link)}`),
  ];
  return <div className="wiring-diff" aria-label="接线差异">
    <p className="wiring-diff-source">{source}</p>
    <div className="wiring-diff-columns">
      <Section title="拆" items={(diff.remove ?? []).map(text)} empty="无" />
      <Section title="接" items={(diff.add ?? []).map(text)} empty="无" />
      <Section title="设" items={settings} empty="无" />
    </div>
    {internal.length > 0 && <Section title="内部信号变化（不涉及插拔）" items={internal} empty="无" />}
    <p>保持不变：{(diff.keep ?? []).length} 条连线</p>
  </div>;
}
