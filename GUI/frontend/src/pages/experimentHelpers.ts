import type { ParameterLayout, ParameterValues, SchemaField } from "../types/api";

export { defaultParameterLayout } from "../components/workflow/parameterLayout";
export { loadLocalParameterLayout, parseArrayValue, validatedParameterLayout } from "../components/workflow/parameterLayout";

/** 按当前可见字段选取历史参数；旧字段迁移由后端历史摘要完成。 */
export function historyParameterValues(fields: SchemaField[], values: ParameterValues): ParameterValues {
  return Object.fromEntries(fields.filter(field => field.name in values).map(field => [field.name, values[field.name]]));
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
  warnings?: string[];
  acquisition?: { stage: string; acquisition_module: string; requested_rate_Sa_s: number; estimated_rate_Sa_s: number }[];
};

export function preflightMessage(result: PreflightResult, success: string): string {
  if (!result.ok) return result.errors.join("；");
  const stages = (result.acquisition ?? []).map(stage =>
    `${stage.stage}：${stage.acquisition_module.toUpperCase()}，请求 ${stage.requested_rate_Sa_s / 1000} kSa/s，预计 ${stage.estimated_rate_Sa_s / 1000} kSa/s`);
  const warnings = (result.warnings ?? []).map(text => `提醒：${text}`);
  return [success, ...stages, ...warnings].join("；");
}
/** 任务是否已结束（完成/失败/取消）；运行中与排队不算结束。 */
export function jobTerminal(job?: { status?: string } | null): boolean {
  return Boolean(job && ["completed", "failed", "cancelled"].includes(job.status ?? ""));
}
