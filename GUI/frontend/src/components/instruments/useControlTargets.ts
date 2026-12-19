import { useCallback, useEffect, useRef, useState } from "react";

import { api, type ApiError } from "../../api";
import type { ControlRoute, ControlTarget, ControlTargetBulkResponse, ControlTargetCatalog, ControlTargetResponse, DeviceSnapshot } from "../../types/api";
import { errorText } from "../units";

/** 控制目标目录和各路的仪器回读；仪器控制页与装置拓扑页共用。 */
export function useControlTargets() {
  const [catalog, setCatalog] = useState<ControlTargetCatalog>();
  const [snapshots, setSnapshots] = useState<Record<string, DeviceSnapshot>>({});
  const [readAt, setReadAt] = useState<Record<string, string>>({});
  const [targetErrors, setTargetErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [busyKey, setBusyKey] = useState("");
  const [readingAll, setReadingAll] = useState(false);
  const reading = useRef(false);

  const clear = useCallback(() => { setSnapshots({}); setReadAt({}); setTargetErrors({}); setError(""); }, []);
  const load = useCallback(async () => {
    try {
      setCatalog(await api<ControlTargetCatalog>("/api/control-targets"));
    } catch (reason) { setError(errorText(reason)); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const accept = (value: ControlTargetResponse) => {
    const key = value.target.mapping_key;
    setSnapshots(current => {
      const next = { ...current };
      // 同一台锁相的解调卡与信号输出卡共用输出节点，任一张回读后其余卡片需重读。
      if (value.snapshot.type === "HF2" || value.snapshot.type === "MFLI" || value.snapshot.type === "LOCKIN_SIGNAL_OUTPUT") {
        catalog?.targets.filter(target => target.device_id === value.target.device_id).forEach(target => delete next[target.mapping_key]);
      }
      return { ...next, [key]: value.snapshot };
    });
    setReadAt(current => ({ ...current, [key]: value.read_at }));
    setTargetErrors(current => ({ ...current, [key]: "" }));
  };
  /** 修订过期时清掉全部回读并重新取目录。写入失败后后端可能已把输出关掉，重读这一路再显示。 */
  const fail = (reason: unknown, written?: ControlTarget) => {
    const { code } = reason as ApiError;
    if (code === "revision_conflict") {
      clear(); void load();
      if (written) setTargetErrors({ [written.mapping_key]: errorText(reason) });
    } else if (written && code !== "hardware_busy") void read(written);
    setError(errorText(reason));
  };
  const revisions = () => JSON.stringify({
    device_library_revision: catalog?.device_library_revision, physical_mapping_revision: catalog?.physical_mapping_revision,
  });
  const read = async (target: ControlTarget) => {
    if (!catalog || reading.current) return;
    reading.current = true;
    setBusyKey(target.mapping_key);
    try {
      accept(await api<ControlTargetResponse>(
        `/api/control-targets/${encodeURIComponent(target.mapping_key)}/refresh`, { method: "POST", body: revisions() },
      ));
    } catch (reason) {
      fail(reason);
      setSnapshots(({ [target.mapping_key]: _stale, ...rest }) => rest);
      setTargetErrors(current => ({ ...current, [target.mapping_key]: errorText(reason) }));
    } finally { reading.current = false; setBusyKey(""); }
  };
  const readAll = async () => {
    if (!catalog || reading.current) return;
    reading.current = true;
    setReadingAll(true); setError(""); setTargetErrors({});
    try {
      const { results } = await api<ControlTargetBulkResponse>("/api/control-targets/refresh-all", { method: "POST", body: revisions() });
      const done = results.filter(item => item.snapshot && item.read_at);
      setSnapshots(Object.fromEntries(done.map(item => [item.target.mapping_key, item.snapshot!])));
      setReadAt(Object.fromEntries(done.map(item => [item.target.mapping_key, item.read_at!])));
      setTargetErrors(Object.fromEntries(results.filter(item => !item.snapshot && item.error).map(item => [item.target.mapping_key, item.error!])));
    } catch (reason) { fail(reason); } finally { reading.current = false; setReadingAll(false); }
  };
  const routeFor = (target: ControlTarget): ControlRoute => ({
    mappingKey: target.mapping_key, deviceLibraryRevision: catalog!.device_library_revision, physicalMappingRevision: catalog!.physical_mapping_revision,
  });

  return { catalog, snapshots, readAt, targetErrors, error, busyKey, readingAll, load, clear, read, readAll, accept, fail, routeFor, dismissError: () => setError("") };
}

export type ControlTargets = ReturnType<typeof useControlTargets>;
