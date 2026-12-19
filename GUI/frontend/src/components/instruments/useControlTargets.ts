import { useCallback, useEffect, useRef, useState, type SetStateAction } from "react";

import { api, type ApiError } from "../../api";
import type { ControlTarget, ControlTargetBulkResponse, ControlTargetCatalog, ControlTargetResponse, DeviceSnapshot, Job } from "../../types/api";
import { errorText } from "../units";

type Texts = Record<string, string>;
type Revisions = Pick<ControlTargetCatalog, "device_library_revision" | "physical_mapping_revision">;

const without = <T,>(values: Record<string, T>, key: string) => Object.fromEntries(Object.entries(values).filter(([name]) => name !== key));
/** 读到的和原来一样时沿用原对象，编辑器里还没应用的改动不会被冲掉。 */
const keepSame = (old: DeviceSnapshot | undefined, next: DeviceSnapshot) => old && JSON.stringify(old) === JSON.stringify(next) ? old : next;

/** 控制目标目录、各路的仪器回读和读写状态。 */
export function useControlTargets() {
  const [catalog, setCatalog] = useState<ControlTargetCatalog>();
  const [snapshots, setSnapshots] = useState<Record<string, DeviceSnapshot>>({});
  const [readAt, setReadAt] = useState<Texts>({});
  /** 各路没读到的原因。 */
  const [targetErrors, setTargetErrors] = useState<Texts>({});
  /** 各路写入失败的原因，可能写着「输出可能仍开启」：重读和作废都不清，只在这一路写成功或用户点掉时清。 */
  const [writeErrors, setWriteErrors] = useState<Texts>({});
  /** 取目录或「读取全部」整体失败的原因。 */
  const [error, setError] = useState("");
  const [busyKey, setBusyKey] = useState("");
  const [readingAll, setReadingAll] = useState(false);
  const [loading, setLoading] = useState(false);
  const [writing, setWriting] = useState(0);
  /** 各路最近一次锁相采集；存在这里，切到别的一路再回来，进度和曲线还在。 */
  const [captures, setCaptures] = useState<Record<string, Job | undefined>>({});
  const reading = useRef(false);
  const writes = useRef(0);
  const revisions = useRef<Revisions>(undefined);
  /** 读数每作废一次加一；作废之前发出的读写，回来后不再采用它的读数。 */
  const epoch = useRef(0);

  const clear = useCallback(() => { epoch.current += 1; setSnapshots({}); setReadAt({}); setTargetErrors({}); }, []);
  /** 重取目录；修订号变了说明端口可能换过，旧读数一律作废。note 是重取的原因，取到后仍显示。 */
  const load = useCallback(async (note = "") => {
    setLoading(true);
    try {
      const next = await api<ControlTargetCatalog>("/api/control-targets");
      const { device_library_revision, physical_mapping_revision } = next;
      if (revisions.current?.device_library_revision !== device_library_revision || revisions.current.physical_mapping_revision !== physical_mapping_revision) clear();
      revisions.current = { device_library_revision, physical_mapping_revision };
      setCatalog(next); setError(note);
    } catch (reason) { setError(errorText(reason)); } finally { setLoading(false); }
  }, [clear]);
  useEffect(() => { void load(); }, [load]);

  const forget = (key: string) => { setSnapshots(current => without(current, key)); setReadAt(current => without(current, key)); };
  const accept = (value: ControlTargetResponse, since: number, reread = false) => {
    if (since !== epoch.current) return;
    const key = value.target.mapping_key;
    setSnapshots(current => {
      const next = { ...current };
      // 同一台锁相的解调卡与信号输出卡共用输出节点，任一张回读后其余卡片需重读。
      if (value.snapshot.type === "HF2" || value.snapshot.type === "MFLI" || value.snapshot.type === "LOCKIN_SIGNAL_OUTPUT") {
        catalog?.targets.filter(target => target.device_id === value.target.device_id).forEach(target => delete next[target.mapping_key]);
      }
      return { ...next, [key]: reread ? keepSame(current[key], value.snapshot) : value.snapshot };
    });
    setReadAt(current => ({ ...current, [key]: value.read_at }));
    setTargetErrors(current => without(current, key));
    setError("");
  };
  /** stale 表示先前的读数已经不可信（刚写入失败过）。 */
  const read = async (target: ControlTarget, stale = false) => {
    if (!revisions.current || reading.current || writes.current) return;
    const key = target.mapping_key, since = epoch.current;
    reading.current = true;
    setBusyKey(key); setError("");
    try {
      accept(await api<ControlTargetResponse>(
        `/api/control-targets/${encodeURIComponent(key)}/refresh`, { method: "POST", body: JSON.stringify(revisions.current) },
      ), since, true);
    } catch (reason) {
      const { code } = reason as ApiError;
      if (since === epoch.current) {
        // 被别的硬件任务挡住时没有碰仪器，先前的读数照样有效，编辑器和采集结果留着。
        if (stale || code !== "hardware_busy") forget(key);
        setTargetErrors(current => ({ ...current, [key]: errorText(reason) }));
      }
      if (code === "revision_conflict") void load(errorText(reason));
    } finally { reading.current = false; setBusyKey(""); }
  };
  const readAll = async () => {
    if (!revisions.current || reading.current || writes.current) return;
    const since = epoch.current;
    reading.current = true;
    setReadingAll(true); setError(""); setTargetErrors({});
    try {
      const { results } = await api<ControlTargetBulkResponse>("/api/control-targets/refresh-all", { method: "POST", body: JSON.stringify(revisions.current) });
      if (since !== epoch.current) return;
      const done = results.filter(item => item.snapshot && item.read_at);
      setSnapshots(current => Object.fromEntries(done.map(item => [item.target.mapping_key, keepSame(current[item.target.mapping_key], item.snapshot!)])));
      setReadAt(Object.fromEntries(done.map(item => [item.target.mapping_key, item.read_at!])));
      setTargetErrors(Object.fromEntries(results.filter(item => !item.snapshot && item.error).map(item => [item.target.mapping_key, item.error!])));
    } catch (reason) {
      setError(errorText(reason));
      if ((reason as ApiError).code === "revision_conflict") void load(errorText(reason));
    } finally { reading.current = false; setReadingAll(false); }
  };

  const dismiss = (key: string) => setWriteErrors(current => without(current, key));
  const setCapture = useCallback((key: string, update: SetStateAction<Job | undefined>) =>
    setCaptures(current => ({ ...current, [key]: typeof update === "function" ? update(current[key]) : update })), []);
  const countWrites = (step: 1 | -1) => { writes.current += step; setWriting(writes.current); };
  /** 编辑器的写入回调：每次写入先 onStart，再以 onSaved 或 onError 结束。 */
  const editorProps = (target: ControlTarget) => {
    const key = target.mapping_key, since = epoch.current;
    return {
      route: { mappingKey: key, deviceLibraryRevision: catalog!.device_library_revision, physicalMappingRevision: catalog!.physical_mapping_revision },
      onStart: () => countWrites(1),
      onSaved: (value: ControlTargetResponse) => { countWrites(-1); dismiss(key); accept(value, since); },
      onError: (reason: unknown) => {
        const { code } = reason as ApiError;
        countWrites(-1);
        setWriteErrors(current => ({ ...current, [key]: errorText(reason) }));
        if (code === "revision_conflict") { clear(); void load(); return; }
        if (code === "hardware_busy") return;
        // 后端写入失败时可能已把输出关掉，按仪器现在的状态显示。
        if (reading.current) forget(key); else void read(target, true);
      },
    };
  };

  return { catalog, snapshots, readAt, targetErrors, writeErrors, error, busyKey, readingAll, busy: Boolean(busyKey) || readingAll || loading || writing > 0,
    captures, setCapture, load, clear, read, readAll, dismiss, editorProps };
}

export type ControlTargets = ReturnType<typeof useControlTargets>;
