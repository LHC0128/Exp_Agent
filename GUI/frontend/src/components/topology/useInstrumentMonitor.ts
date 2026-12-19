import { useEffect, useState } from "react";

import { api } from "../../api";
import type { MonitorResponse } from "./types";

const POLL_MS = 1500;

/** 轮询仪器监控记录。只读后端汇总的程序记录，不连接仪器。 */
export function useInstrumentMonitor() {
  const [data, setData] = useState<MonitorResponse>();
  const [error, setError] = useState<string>();
  const [now, setNow] = useState(() => Date.now() / 1000);

  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    const refresh = async () => {
      if (pending) return;
      pending = true;
      try {
        const body = await api<MonitorResponse>("/api/instrument-monitor", { signal: controller.signal });
        if (controller.signal.aborted) return;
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

  return { data, error, now };
}
