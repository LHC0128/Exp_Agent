import type { ParameterLayout, ParameterValues, SchemaField } from "../types/api";

export { defaultParameterLayout } from "../components/workflow/parameterLayout";
export { loadLocalParameterLayout, parseArrayValue, validatedParameterLayout } from "../components/workflow/parameterLayout";

/** 按模型声明补齐兼容值并迁移旧等待，再按当前可见字段填回；不改历史文件。 */
export function historyParameterValues(fields: SchemaField[], values: ParameterValues): ParameterValues {
  const migrated = { ...values };
  for (const field of fields) {
    if (!(field.name in migrated) && "legacy_default" in field) migrated[field.name] = field.legacy_default ?? null;
  }
  const aliases = fields.find(field => field.name === "SYSTEM_SETTLE_S")?.legacy_defaults ?? {};
  if (!("SYSTEM_SETTLE_S" in migrated) && Object.keys(aliases).some(name => name in migrated)) {
    const durations = Object.entries(aliases).map(([name, fallback]) => name in migrated ? migrated[name] : fallback);
    if (durations.every(value => typeof value === "number" && Number.isFinite(value) && value >= 0)) {
      migrated.SYSTEM_SETTLE_S = Math.max(...durations as number[]);
    } else {
      // 非法历史值留空，由表单和预检拦截，避免偷偷使用当前默认等待。
      migrated.SYSTEM_SETTLE_S = null;
    }
  }
  return Object.fromEntries(fields.filter(field => field.name in migrated).map(field => [field.name, migrated[field.name]]));
}

/** 按分组和组内顺序比较两个参数布局是否一致。 */
export function sameParameterLayout(left: ParameterLayout, right: ParameterLayout): boolean {
  return left.basic.length === right.basic.length
    && left.advanced.length === right.advanced.length
    && left.basic.every((name, index) => name === right.basic[index])
    && left.advanced.every((name, index) => name === right.advanced[index]);
}

export type PreflightResult = {
  ok: boolean;
  errors: string[];
  acquisition?: { stage: string; acquisition_module: string; requested_rate_Sa_s: number; estimated_rate_Sa_s: number }[];
};

export function preflightMessage(result: PreflightResult, success: string): string {
  if (!result.ok) return result.errors.join("；");
  const stages = (result.acquisition ?? []).map(stage =>
    `${stage.stage}：${stage.acquisition_module.toUpperCase()}，请求 ${stage.requested_rate_Sa_s / 1000} kSa/s，预计 ${stage.estimated_rate_Sa_s / 1000} kSa/s`);
  return [success, ...stages].join("；");
}
/** 任务是否已结束（完成/失败/取消）；运行中与排队不算结束。 */
export function jobTerminal(job?: { status?: string } | null): boolean {
  return Boolean(job && ["completed", "failed", "cancelled"].includes(job.status ?? ""));
}
