import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { api, type ApiError } from "../../api";
import type { components } from "../../types/openapi";
import { applyChecklistItems, checklistSections, internalLinkText, loadTicked, saveTicked } from "./wiringChecklist";
import "./wiringChecklist.css";

type WiringResponse = components["schemas"]["WiringResponse"];
type WiringBody = components["schemas"]["WiringBody"];
type ExperimentWiringDiff = components["schemas"]["ExperimentWiringDiff"];
type Loaded = { wiring: WiringResponse; comparison: ExperimentWiringDiff };

const message = (error: unknown) => error instanceof Error ? error.message : String(error);

/** 实验页「接线清单」：列出从当前接线改到本实验目标接线要拆、要接、要设置的步骤，勾选后写入当前接线。 */
export function ExperimentWiringChecklist({ experimentId }: { experimentId: string }) {
  const [loaded, setLoaded] = useState<Loaded>();
  const [ticked, setTicked] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [saveError, setSaveError] = useState("");
  const [notice, setNotice] = useState("");
  const loadToken = useRef(0);

  const load = useCallback(async () => {
    const token = ++loadToken.current;
    setLoading(true); setLoadError("");
    try {
      // 先取当前接线再取差异：两次读取之间清单若被改动，写入时修订已过期，服务端会拒绝。
      const wiring = await api<WiringResponse>("/api/wiring");
      const comparison = await api<ExperimentWiringDiff>(`/api/experiments/${encodeURIComponent(experimentId)}/wiring-diff`);
      if (token !== loadToken.current) return;
      setLoaded({ wiring, comparison });
      setTicked(comparison.target_id ? loadTicked(comparison.target_id) : []);
    } catch (reason) {
      if (token !== loadToken.current) return;
      setLoaded(undefined);
      setLoadError(message(reason));
    } finally {
      if (token === loadToken.current) setLoading(false);
    }
  }, [experimentId]);

  useEffect(() => {
    void load();
    return () => { loadToken.current += 1; };
  }, [load]);

  const reload = () => { setSaveError(""); setNotice(""); void load(); };

  const comparison = loaded?.comparison;
  const targetId = comparison?.target_id ?? "";
  const diff = comparison?.available ? comparison.diff : undefined;
  const sections = comparison?.available && comparison.checklist ? checklistSections(comparison.checklist) : [];
  const tickedItems = sections.flatMap(section => section.steps.map(step => step.item)).filter(item => ticked.includes(item.id));
  const internal = [
    ...(diff?.internal_remove ?? []).map(link => `移除 ${internalLinkText(link)}`),
    ...(diff?.internal_add ?? []).map(link => `新增 ${internalLinkText(link)}`),
  ];
  const locked = loading || saving;

  const remember = (ids: string[]) => { setTicked(ids); saveTicked(targetId, ids); };
  const toggle = (id: string, checked: boolean) => remember(checked ? [...ticked, id] : ticked.filter(item => item !== id));

  const applyTicked = async () => {
    if (!loaded || !window.confirm(`把已勾选的 ${tickedItems.length} 项写入当前接线并保存？未勾选的项保持原样。`)) return;
    setSaving(true); setSaveError(""); setNotice("");
    const { wiring } = loaded;
    const body: WiringBody = {
      schema_version: 4, base_revision: wiring.revision, objects: wiring.objects, fragments: wiring.fragments,
      current: applyChecklistItems(wiring.current, tickedItems), targets: wiring.targets,
    };
    try {
      await api<WiringResponse>("/api/wiring", { method: "PUT", body: JSON.stringify(body) });
      const applied = new Set(tickedItems.map(item => item.id));
      remember(ticked.filter(id => !applied.has(id)));
      setNotice(`已把 ${tickedItems.length} 项写入当前接线。`);
      await load();
    } catch (reason) {
      const { status } = reason as ApiError;
      const prefix = status === 409 ? "写入失败（修订已过期）："
        : status === 422 ? "写入失败（接线记录里有无法解析的器件、端口或设置）："
          : "写入失败：";
      setSaveError(`${prefix}${message(reason)}`);
    } finally {
      setSaving(false);
    }
  };

  return <section className="wiring-checklist" aria-label="接线清单">
    <header className="wiring-checklist-head">
      <div>
        <h2>接线清单</h2>
        <p>从当前接线改到本实验目标接线的步骤。照单改线，改完勾选并写入当前接线。</p>
      </div>
      <div className="wiring-checklist-actions">
        <Link to="/topology">装置拓扑</Link>
        <button type="button" className="secondary" onClick={reload} disabled={locked}>重新读取</button>
      </div>
    </header>
    {loading && !loaded && <p className="alert" role="status">正在读取接线清单…</p>}
    {loadError && <div className="alert error" role="alert">接线清单读取失败：{loadError}</div>}
    {saveError && <div className="alert error" role="alert">{saveError}</div>}
    {notice && <p className="alert success" role="status">{notice}</p>}
    {loaded && (loaded.wiring.issues ?? []).length > 0 && <div className="alert error" role="alert">
      接线记录有未解决的问题，修正前不能写入：{loaded.wiring.issues!.join("；")}
    </div>}
    {comparison && !comparison.available && <p className="alert" role="status">{comparison.reason}</p>}
    {diff && <>
      <p className="wiring-checklist-summary">
        {sections.length
          ? <><strong>{sections.map(section => `${section.title} ${section.steps.length}`).join(" · ")}</strong>；保持不变 {(diff.keep ?? []).length} 条连线</>
          : "当前接线已满足目标，无需改动。"}
      </p>
      {sections.map(section => <section key={section.action} className={`wiring-checklist-section ${section.action}`} aria-label={section.title}>
        <h3>{section.title}</h3>
        <ul>{section.steps.map(({ device, item }) => <li key={item.id}>
          <label>
            <input type="checkbox" checked={ticked.includes(item.id)} disabled={locked}
              onChange={event => toggle(item.id, event.target.checked)} />
            <span><strong>{device}</strong>：{item.text}</span>
          </label>
        </li>)}</ul>
      </section>)}
      {internal.length > 0 && <section className="wiring-checklist-section" aria-label="内部信号变化">
        <h3>内部信号变化 <small>不涉及插拔</small></h3>
        <ul>{internal.map(text => <li key={text}>{text}</li>)}</ul>
      </section>}
      {sections.length > 0 && <div className="wiring-checklist-apply">
        <button type="button" onClick={() => void applyTicked()} disabled={locked || tickedItems.length === 0}>
          {saving ? "写入中…" : `把已勾选的 ${tickedItems.length} 项写入当前接线`}
        </button>
        <span>只更新接线记录，不操作仪器。</span>
      </div>}
    </>}
  </section>;
}
