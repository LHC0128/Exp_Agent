import { linkText, settingText, type Plan } from "./wiringTypes";

/** 与服务端 `describe_chain` 相同的链路文本：按连线标签分组，供人和 agent 直接阅读。 */
export function describeChain(plan: Plan, title: string): string {
  const cables = plan.links.filter(link => link.kind === "cable");
  const internal = plan.links.filter(link => link.kind === "internal");
  const lines = [`${title}：${cables.length} 条连线，${plan.settings.length} 项设置`];
  const groups = new Map<string, typeof cables>();
  for (const link of cables) {
    const label = link.label || "未标注";
    const group = groups.get(label);
    if (group) group.push(link);
    else groups.set(label, [link]);
  }
  for (const label of [...groups.keys()].sort()) {
    lines.push(`[${label}]`);
    for (const link of [...groups.get(label)!].sort((a, b) => linkText(a).localeCompare(linkText(b)))) {
      lines.push(`  ${linkText(link)}`);
    }
  }
  if (plan.settings.length) {
    lines.push("[设置]");
    for (const setting of [...plan.settings].sort((a, b) => settingText(a).localeCompare(settingText(b)))) {
      lines.push(`  ${settingText(setting)}`);
    }
  }
  if (internal.length) {
    lines.push("[内部信号（非线缆）]");
    for (const link of [...internal].sort((a, b) => linkText(a).localeCompare(linkText(b)))) {
      lines.push(`  ${linkText(link)}`);
    }
  }
  return lines.join("\n");
}
