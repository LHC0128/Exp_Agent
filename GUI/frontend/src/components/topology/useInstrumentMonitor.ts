import { useEffect, useRef, useState } from "react";

import { api } from "../../api";
import type { MonitorResponse } from "./types";

const POLL_MS = 1500;
const HISTORY_POINTS = 120;

/** 轮询仪器监控记录，并留下页面打开期间实验上报值的走势。只读后端汇总的程序记录，不连接仪器。 */
export function useInstrumentMonitor() {
  const [data, setData] = useState<MonitorResponse>();
  const [error, setError] = useState<string>();
  const [now, setNow] = useState(() => Date.now() / 1000);
  const history = useRef(new Map<string, { job: string; points: number[]; last: number }>());

  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    const refresh = async () => {
      if (pending) return;
      pending = true;
      try {
        const body = await api<MonitorResponse>("/api/instrument-monitor", { signal: controller.signal });
        if (controller.signal.aborted) return;
        const job = body.job?.id ?? "";
        for (const value of body.values) {
          if (typeof value.value !== "number") continue;
          const record = history.current.get(value.key);
          if (!record || record.job !== job) history.current.set(value.key, { job, points: [value.value], last: value.timestamp });
          else if (value.timestamp !== record.last) {
            record.points = [...record.points, value.value].slice(-HISTORY_POINTS);
            record.last = value.timestamp;
          }
        }
        setData(body);
        setError(undefined);
      } catch (reason) {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : String(reason));
      } finally {
        pending = false;
        if (!controller.signal.aborted) setNow(Date.now() / 1000);
      }
    };
    void refresh();
    const timer = window.setInterval(() => void refresh(), POLL_MS);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);

  return { data, error, now, pointsOf: (key: string) => history.current.get(key)?.points ?? [] };
}
