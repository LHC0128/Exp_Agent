export const trim = (value: number, digits: number) => Number(value.toPrecision(digits)).toString();

/** 按量级选 m、k、M 前缀；0.1 以上的电压仍写成 V。 */
export function formatSi(value: number, unit: string, digits = 4): string {
  const size = Math.abs(value);
  const [scale, prefix] = size >= 1e6 ? [1e6, "M"] : size >= 1e3 ? [1e3, "k"] : size >= (unit.startsWith("V") ? 0.1 : 1) || size === 0 ? [1, ""] : size >= 1e-3 ? [1e-3, "m"] : [1e-6, "µ"];
  return `${trim(value / scale, digits)} ${prefix}${unit}`;
}

/** 报错只写内容，不带「Error:」前缀。 */
export const errorText = (reason: unknown) => reason instanceof Error ? reason.message : String(reason);

export type Change = { name: string; from: string; to: string };

/** 一项改动写成「频率 5 → 6 kHz」；两边单位不同时各写各的。 */
export function changeText({ name, from, to }: Change): string {
  const [value, unit] = from.split(" ", 2);
  return unit && to.endsWith(` ${unit}`) ? `${name} ${value} → ${to}` : `${name} ${from} → ${to}`;
}
