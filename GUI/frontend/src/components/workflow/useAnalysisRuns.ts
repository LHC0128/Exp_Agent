import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api";
import type { components } from "../../types/openapi";

export type AnalysisRunItem = components["schemas"]["WorkflowRunListEntry"];

/**
 * 分析操作对象候选（历史运行）的按需加载。
 *
 * 首次打开分析对象下拉时读取一次；运行/分析状态或历史刷新键变化后标脏，下次打开再读。
 * 候选读取失败不阻塞页面初始化，错误交由调用方的错误条显示。
 */
export function useAnalysisRuns({ experimentId, enabled, refreshKey, setError }: {
  experimentId: string;
  /** 实验是否有离线分析；无分析时不读取候选。 */
  enabled: boolean;
  /** 触发候选重新读取的外部状态串，如 `JSON.stringify([history.refreshKey, job?.status])`。 */
  refreshKey: string;
  setError: (message: string) => void;
}) {
  const BASE = `/api/experiments/${experimentId}`;
  const [runs, setRuns] = useState<AnalysisRunItem[]>([]);
  const loaded = useRef(false);
  const request = useRef<Promise<void> | undefined>(undefined);
  const version = useRef(0);
  const lastRefreshKey = useRef(refreshKey);

  useEffect(() => {
    if (lastRefreshKey.current === refreshKey) return;
    lastRefreshKey.current = refreshKey;
    loaded.current = false;
    version.current += 1;
  }, [refreshKey]);

  const load = useCallback(() => {
    if (!enabled || loaded.current) return;
    if (!request.current) {
      const requestVersion = version.current;
      request.current = api<{ runs: AnalysisRunItem[]; total: number }>(`${BASE}/runs?limit=500&offset=0`).then(data => {
        if (requestVersion === version.current) {
          setRuns(data.runs);
          loaded.current = true;
        }
      }).catch(reason => { setError(String(reason)); }).finally(() => { request.current = undefined; });
    }
  }, [BASE, enabled, setError]);

  return { analysisRuns: runs, loadAnalysisRuns: load };
}
