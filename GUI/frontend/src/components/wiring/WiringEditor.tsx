import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link as RouterLink } from "react-router-dom";

import { api, type ApiError } from "../../api";
import { useUnsavedChanges } from "../NavigationGuard";
import { PageHead } from "../PageHead";
import type { ExperimentDefinition } from "../../types/api";
import { WiringCanvas } from "./WiringCanvas";
import { WiringDiffPanel } from "./WiringDiffPanel";
import { WiringSettingsPanel } from "./WiringSettingsPanel";
import { buildCatalog, portDirection, resolvePort, settingItems, settingOptions } from "./wiringCatalog";
import { describeChain } from "./wiringChain";
import { applyChecklistItems, checklistItems, loadTicked, saveTicked } from "./wiringChecklist";
import { expandTarget, fragmentUsers, toggleFragment } from "./wiringFragments";
import { WiringFragmentsPanel } from "./WiringFragmentsPanel";
import { layoutPlan } from "./wiringLayout";
import {
  emptyPlan, emptyTarget, linkKey, linkText, normalizeDraft, optionalText, sameEndpoint, settingText,
  type DevicePortsResponse, type Draft, type ExperimentWiringDiff, type Link, type LinkKind, type Plan,
  type WiringBody, type WiringComparison, type WiringEndpoint, type WiringObject, type WiringResponse, type WiringSetting,
} from "./wiringTypes";
import "../../pages/wiring.css";

const message = (error: unknown) => error instanceof Error ? error.message : String(error);
const EMPTY_DRAFT: Draft = { current: emptyPlan(), fragments: {}, targets: {} };

type ExperimentDiffState =
  | { state: "idle" }
  | { state: "error"; message: string }
  | { state: "ready"; data: ExperimentWiringDiff };

/** 全局接线页与实验内嵌目标接线共用同一编辑器；实验模式固定显示该实验的目标接线。 */
export function WiringEditor({ experimentId, experimentTitle, active: visible = true }: {
  experimentId?: string; experimentTitle?: string; active?: boolean;
}) {
  const [saved, setSaved] = useState<WiringResponse | null>(null);
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [objects, setObjects] = useState<WiringObject[]>([]);
  const [revision, setRevision] = useState("");
  const [issues, setIssues] = useState<string[]>([]);
  const [profiles, setProfiles] = useState<DevicePortsResponse["devices"]>([]);
  const [profilesError, setProfilesError] = useState("");
  const [experiments, setExperiments] = useState<ExperimentDefinition[]>([]);
  const [experimentsError, setExperimentsError] = useState("");
  const [experimentDiff, setExperimentDiff] = useState<ExperimentDiffState>({ state: "idle" });
  const [view, setView] = useState<"current" | "fragment" | "target">(experimentId ? "target" : "current");
  const [targetId, setTargetId] = useState(experimentId ?? "");
  const [fragmentId, setFragmentId] = useState("");
  const [newFragment, setNewFragment] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [saveError, setSaveError] = useState("");
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState<WiringEndpoint | null>(null);
  const [focusDevice, setFocusDevice] = useState<string | null>(null);
  const [focusEndpoint, setFocusEndpoint] = useState<WiringEndpoint | null>(null);
  const [pairLabel, setPairLabel] = useState("");
  const [pairError, setPairError] = useState("");
  const [selectedLink, setSelectedLink] = useState<number | null>(null);
  const [addedDevices, setAddedDevices] = useState<string[]>([]);
  const [deviceToAdd, setDeviceToAdd] = useState("");
  const [showAllPorts, setShowAllPorts] = useState(false);
  const [fitWidth, setFitWidth] = useState(false);
  const [showDetails, setShowDetails] = useState(false);
  const [draftDiff, setDraftDiff] = useState<WiringComparison | null>(null);
  const [ticked, setTicked] = useState<string[]>([]);
  const [diffError, setDiffError] = useState("");
  const [diffLoading, setDiffLoading] = useState(false);
  const [serverDiffStale, setServerDiffStale] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);
  const loadToken = useRef(0);
  const diffToken = useRef(0);

  const applyDocument = useCallback((document: WiringResponse) => {
    setSaved(document);
    setDraft(normalizeDraft(document));
    setObjects(document.objects ?? []);
    setRevision(document.revision);
    setIssues(document.issues ?? []);
  }, []);

  const load = useCallback(async () => {
    const token = ++loadToken.current;
    setLoading(true); setLoadError(""); setSaveError(""); setNotice("");
    const [document, ports, list, diff] = await Promise.allSettled([
      api<WiringResponse>("/api/wiring"),
      api<DevicePortsResponse>("/api/device-ports"),
      experimentId ? Promise.resolve(null) : api<ExperimentDefinition[]>("/api/experiments"),
      experimentId ? api<ExperimentWiringDiff>(`/api/experiments/${encodeURIComponent(experimentId)}/wiring-diff`) : Promise.resolve(null),
    ]);
    if (token !== loadToken.current) return;
    setLoading(false);
    if (document.status === "fulfilled") {
      const next = normalizeDraft(document.value);
      applyDocument(document.value);
      setTargetId(current => experimentId ?? (current || Object.keys(next.targets)[0] || ""));
      setFragmentId(current => next.fragments[current] ? current : Object.keys(next.fragments)[0] ?? "");
    } else {
      setSaved(null);
      setDraft(EMPTY_DRAFT);
      setLoadError(message(document.reason));
    }
    if (ports.status === "fulfilled") { setProfiles(ports.value.devices ?? []); setProfilesError(""); }
    else { setProfiles([]); setProfilesError(message(ports.reason)); }
    if (list.status === "fulfilled") {
      const value = list.value ?? [];
      setExperiments(value); setExperimentsError("");
      setTargetId(current => current || value[0]?.id || "");
    } else if (!experimentId) {
      setExperiments([]); setExperimentsError(message(list.reason));
    }
    if (experimentId) {
      setExperimentDiff(diff.status === "fulfilled" && diff.value
        ? { state: "ready", data: diff.value }
        : { state: "error", message: diff.status === "rejected" ? message(diff.reason) : "实验接线差异不可用" });
      setServerDiffStale(false);
    }
  }, [applyDocument, experimentId]);

  useEffect(() => { void load(); }, [load, reloadToken]);

  // 保存后实验差异以服务端为准；刷新失败时保留目标身份，改用草稿比较。
  const refreshExperimentDiff = useCallback(async () => {
    if (!experimentId) return;
    try {
      const data = await api<ExperimentWiringDiff>(`/api/experiments/${encodeURIComponent(experimentId)}/wiring-diff`);
      setExperimentDiff({ state: "ready", data });
      setServerDiffStale(false);
    } catch {
      setServerDiffStale(true);
    }
  }, [experimentId]);

  const targetKey = experimentId
    ? experimentDiff.state === "ready" ? experimentDiff.data.target_id ?? null : experimentId
    : targetId;
  const targetMissingReason = experimentId && experimentDiff.state === "ready" && !experimentDiff.data.available
    ? experimentDiff.data.reason ?? "该实验没有可用的目标接线"
    : "";
  const targetEntry = targetKey ? draft.targets[targetKey] ?? null : null;
  const expanded = useMemo(() => targetEntry ? expandTarget(draft.fragments, targetEntry) : null, [draft.fragments, targetEntry]);
  const targetPlan = expanded?.plan ?? null;
  const fragmentPlan = fragmentId ? draft.fragments[fragmentId] ?? null : null;
  const plan = view === "current" ? draft.current
    : view === "fragment" ? fragmentPlan ?? emptyPlan()
      : targetPlan ?? emptyPlan();
  // 目标视图里片段在前、独有部分在后；编辑只作用于独有部分。
  const ownLinkOffset = view === "target" ? expanded?.ownLinkOffset ?? 0 : 0;
  const ownSettingOffset = view === "target" ? expanded?.ownSettingOffset ?? 0 : 0;
  const linkOrigin = (index: number) => view === "target" ? expanded?.linkOrigins[index] ?? null : null;
  const savedDraft = useMemo(() => saved ? normalizeDraft(saved) : null, [saved]);
  const dirty = savedDraft !== null && JSON.stringify(savedDraft) !== JSON.stringify(draft);
  const locked = loading || saving || saved === null;
  useUnsavedChanges(dirty);

  useEffect(() => {
    setSelectedLink(null); setPending(null); setPairError(""); setAddedDevices([]); setDeviceToAdd(""); setFocusDevice(null); setFocusEndpoint(null);
  }, [view, targetKey, fragmentId]);

  const catalog = useMemo(() => buildCatalog(profiles, objects), [profiles, objects]);

  const layoutDevices = useMemo(() => {
    const order: string[] = [];
    const used = new Map<string, string[]>();
    const touch = (device: string, port?: string) => {
      if (!order.includes(device)) { order.push(device); used.set(device, []); }
      if (port !== undefined && !used.get(device)!.includes(port)) used.get(device)!.push(port);
    };
    for (const link of plan.links) { touch(link.a.device, link.a.port); touch(link.b.device, link.b.port); }
    for (const setting of plan.settings) touch(setting.device, resolvePort(catalog, setting.device, setting.item));
    for (const name of addedDevices) touch(name);
    return order.map(name => {
      const linked = used.get(name) ?? [];
      const known = catalog.devices[name]?.ports ?? [];
      const all = [...known, ...linked.filter(port => !known.includes(port))];
      return { name, ports: showAllPorts || addedDevices.includes(name) ? all : linked };
    });
  }, [plan, catalog, addedDevices, showAllPorts]);

  // 分层靠端口方向：方案里选定的端口模式优先，其次是端口档案记录。
  const directionOf = useCallback(
    (device: string, port: string) => portDirection(catalog.devices[device], port, plan.settings),
    [catalog, plan.settings],
  );
  const layout = useMemo(() => layoutPlan(layoutDevices, plan.links, directionOf), [layoutDevices, plan.links, directionOf]);

  /** 修改当前视图里可编辑的那份接线：当前接线、所选片段，或目标的独有部分。 */
  const updatePlan = useCallback((updater: (current: Plan) => Plan) => {
    setDraft(current => {
      if (view === "current") return { ...current, current: updater(current.current) };
      if (view === "fragment") {
        if (!fragmentId) return current;
        return { ...current, fragments: { ...current.fragments, [fragmentId]: updater(current.fragments[fragmentId] ?? emptyPlan()) } };
      }
      if (!targetKey) return current;
      const entry = current.targets[targetKey] ?? emptyTarget();
      const own = updater({ links: entry.links, settings: entry.settings });
      return { ...current, targets: { ...current.targets, [targetKey]: { ...entry, links: own.links, settings: own.settings } } };
    });
  }, [view, targetKey, fragmentId]);

  const handlePortClick = (endpoint: WiringEndpoint) => {
    if (locked) return;
    setPairError("");
    if (!pending) { setPending(endpoint); return; }
    if (sameEndpoint(pending, endpoint)) { setPending(null); return; }
    const link: Link = { a: pending, b: endpoint, kind: "cable", label: pairLabel.trim(), cable: null, note: null };
    if (plan.links.some(existing => linkKey(existing) === linkKey(link))) {
      setPairError(`这条连线已存在：${linkText(link)}`);
      setPending(null);
      return;
    }
    setSelectedLink(plan.links.length);
    updatePlan(current => ({ ...current, links: [...current.links, link] }));
    setPending(null);
    setPairLabel("");
  };

  const activeLink = selectedLink === null ? null : plan.links[selectedLink] ?? null;
  const activeOrigin = selectedLink === null ? null : linkOrigin(selectedLink);
  const ownIndex = selectedLink === null || activeOrigin !== null ? null : selectedLink - ownLinkOffset;
  const updateLink = (patch: Partial<Link>) => {
    if (ownIndex === null) return;
    updatePlan(current => ({ ...current, links: current.links.map((link, index) => index === ownIndex ? { ...link, ...patch } : link) }));
  };
  const changeKind = (kind: LinkKind) => {
    if (!activeLink) return;
    if (kind === "internal" && activeLink.a.device !== activeLink.b.device) {
      setPairError("内部信号必须连接同一器件的两个端口。");
      return;
    }
    setPairError("");
    updateLink(kind === "internal" ? { kind, cable: null } : { kind });
  };
  const removeLink = () => {
    if (ownIndex === null) return;
    updatePlan(current => ({ ...current, links: current.links.filter((_, index) => index !== ownIndex) }));
    setSelectedLink(null);
  };

  const editableSettings = plan.settings.slice(ownSettingOffset);
  const fragmentSettings = view === "target" && expanded
    ? plan.settings.slice(0, ownSettingOffset).map((setting, index) => ({ setting, origin: expanded.settingOrigins[index] }))
    : [];
  const toggleUse = (name: string, on: boolean) => {
    if (!targetKey) return;
    setSelectedLink(null);
    setDraft(current => ({ ...current, targets: {
      ...current.targets,
      [targetKey]: toggleFragment(current.fragments, current.targets[targetKey] ?? emptyTarget(), name, on),
    } }));
  };
  const addFragment = () => {
    const name = newFragment.trim();
    if (!name || draft.fragments[name]) return;
    setDraft(current => ({ ...current, fragments: { ...current.fragments, [name]: emptyPlan() } }));
    setFragmentId(name); setNewFragment("");
  };
  const fragmentUsedBy = fragmentId ? fragmentUsers(draft.targets, fragmentId) : [];
  const removeFragment = () => {
    if (!fragmentId || fragmentUsedBy.length) return;
    if (!window.confirm(`从草稿删除片段「${fragmentId}」？保存清单后生效。`)) return;
    const rest = Object.keys(draft.fragments).filter(name => name !== fragmentId);
    setDraft(current => {
      const fragments = { ...current.fragments };
      delete fragments[fragmentId];
      return { ...current, fragments };
    });
    setFragmentId(rest[0] ?? "");
  };

  // 设置面板只列可编辑部分，下标即独有部分的下标。
  const updateSetting = (index: number, next: WiringSetting) => {
    const device = catalog.devices[next.device];
    const item = next.item || settingItems(device)[0] || "";
    const value = next.value || settingOptions(device, item)[0] || "";
    updatePlan(current => ({ ...current, settings: current.settings.map((setting, position) => position === index ? { device: next.device, item, value } : setting) }));
  };
  const addSetting = () => {
    const device = catalog.devices[deviceToAdd] ? deviceToAdd : catalog.order[0];
    if (!device) return;
    const item = settingItems(catalog.devices[device])[0] ?? "";
    updatePlan(current => ({ ...current, settings: [...current.settings, { device, item, value: settingOptions(catalog.devices[device], item)[0] ?? "" }] }));
  };
  const removeSetting = (index: number) => {
    updatePlan(current => ({ ...current, settings: current.settings.filter((_, position) => position !== index) }));
  };

  const persist = async (next: Draft, success: string): Promise<boolean> => {
    setSaving(true); setSaveError(""); setNotice("");
    const body: WiringBody = {
      schema_version: 4, base_revision: revision, objects,
      fragments: next.fragments, current: next.current, targets: next.targets,
    };
    try {
      applyDocument(await api<WiringResponse>("/api/wiring", { method: "PUT", body: JSON.stringify(body) }));
      setNotice(success);
      setServerDiffStale(true);
      void refreshExperimentDiff();
      return true;
    } catch (reason) {
      const failure = reason as ApiError;
      const prefix = failure.status === 409 ? "保存失败（修订已过期）："
        : failure.status === 422 ? "保存失败（清单存在无法解析的器件、端口或设置）："
          : "保存失败：";
      setSaveError(`${prefix}${message(reason)}`);
      return false;
    } finally {
      setSaving(false);
    }
  };

  const save = async () => {
    if (locked || !dirty) return;
    await persist(draft, "接线清单已保存。");
  };

  const discard = () => { if (savedDraft) setDraft(savedDraft); setSelectedLink(null); setPending(null); setPairError(""); };
  const reload = () => {
    if (dirty && !window.confirm("重新载入会丢弃未保存的接线修改，确定继续？")) return;
    setReloadToken(value => value + 1);
  };

  const serverDiff = useMemo<WiringComparison | null>(() => {
    if (!experimentId || serverDiffStale || experimentDiff.state !== "ready") return null;
    const { data } = experimentDiff;
    if (!data.available || data.target_id !== targetKey || !data.diff || !data.checklist) return null;
    return { diff: data.diff, checklist: data.checklist };
  }, [experimentId, serverDiffStale, experimentDiff, targetKey]);
  const showDiff = targetKey !== null && targetPlan !== null;
  useEffect(() => {
    if (!showDiff || !visible) { setDraftDiff(null); setDiffError(""); setDiffLoading(false); return; }
    if (serverDiff && !dirty) { setDraftDiff(serverDiff); setDiffError(""); setDiffLoading(false); return; }
    const token = ++diffToken.current;
    setDiffLoading(true);
    const timer = setTimeout(() => {
      api<WiringComparison>("/api/wiring/diff", {
        method: "POST",
        // 只比较目标涉及的端口，与服务端实验差异同一口径；片段用来识别同一分配的其他支路。
        body: JSON.stringify({
          current: draft.current, target: targetPlan ?? emptyPlan(), objects, scope: "target", fragments: draft.fragments,
        }),
      }).then(value => {
        if (token !== diffToken.current) return;
        setDraftDiff(value); setDiffError("");
      }).catch(reason => {
        if (token !== diffToken.current) return;
        setDraftDiff(null); setDiffError(message(reason));
      }).finally(() => { if (token === diffToken.current) setDiffLoading(false); });
    }, 200);
    return () => clearTimeout(timer);
  }, [showDiff, visible, dirty, serverDiff, draft.current, draft.fragments, targetPlan, objects]);

  useEffect(() => { setTicked(targetKey ? loadTicked(targetKey) : []); }, [targetKey]);
  const visibleItems = useMemo(() => draftDiff ? checklistItems(draftDiff.checklist) : [], [draftDiff]);
  const tickedSet = useMemo(() => new Set(ticked), [ticked]);
  const tickedItems = visibleItems.filter(item => tickedSet.has(item.id));
  const toggleTicked = (id: string, checked: boolean) => {
    if (!targetKey) return;
    const next = checked ? [...ticked.filter(item => item !== id), id] : ticked.filter(item => item !== id);
    setTicked(next);
    saveTicked(targetKey, next);
  };
  // 只在没有未保存修改时写入，避免把画布草稿一并保存。
  const applyTicked = async () => {
    if (locked || dirty || !targetKey || tickedItems.length === 0) return;
    const count = tickedItems.length;
    if (!window.confirm(`把已勾选的 ${count} 项写入当前接线并保存？未勾选的项保持原样。`)) return;
    const next = { ...draft, current: applyChecklistItems(draft.current, tickedItems) };
    if (!await persist(next, `已把 ${count} 项写入当前接线。`)) return;
    const applied = new Set(tickedItems.map(item => item.id));
    const remaining = ticked.filter(item => !applied.has(item));
    setTicked(remaining);
    saveTicked(targetKey, remaining);
  };

  const targetOptions = useMemo(() => {
    const names = new Map<string, string>();
    for (const experiment of experiments) names.set(experiment.id, experiment.title || experiment.id);
    for (const id of Object.keys(draft.targets)) if (!names.has(id)) names.set(id, `${id}（清单内目标）`);
    return [...names.entries()];
  }, [experiments, draft.targets]);
  const addableDevices = catalog.order.filter(name => !layoutDevices.some(device => device.name === name));
  const targetName = (id: string) => experiments.find(item => item.id === id)?.title || id;
  const chainTitle = view === "current" ? "当前接线" : view === "fragment" ? `片段 ${fragmentId}` : `目标 ${targetKey ?? ""}`;

  return <div className="wiring-page">
    {experimentId
      ? <header className="wiring-embedded-head"><h2>目标接线图</h2>
        <p>当前实验：{experimentTitle || experimentId}。</p>
        <div className="wiring-head-links"><RouterLink to="/instruments/wiring">全局接线清单</RouterLink><RouterLink to="/instruments/ports">设备端口建档</RouterLink></div>
      </header>
      : <PageHead eyebrow="WIRING" title="实验接线图" description="手工维护当前接线与各实验目标接线；两者差异给出拆 / 接 / 设清单。" />}

    <div className="wiring-toolbar">
      <div className="wiring-view-buttons" role="group" aria-label="接线视图">
        {!experimentId && <button type="button" className={view === "current" ? "" : "secondary"} aria-pressed={view === "current"}
          onClick={() => setView("current")}>当前接线</button>}
        {!experimentId && <button type="button" className={view === "fragment" ? "" : "secondary"} aria-pressed={view === "fragment"}
          onClick={() => setView("fragment")}>片段</button>}
        {!experimentId && <button type="button" className={view === "target" ? "" : "secondary"} aria-pressed={view === "target"}
          onClick={() => setView("target")}>实验目标接线</button>}
        {!experimentId && view === "fragment" && <>
          <label><span>片段</span>
            <select aria-label="片段" value={fragmentId} onChange={event => setFragmentId(event.target.value)}>
              {Object.keys(draft.fragments).length === 0 && <option value="">没有片段</option>}
              {Object.keys(draft.fragments).map(name => <option key={name} value={name}>{name}</option>)}
            </select></label>
          <label><span>新片段名称</span>
            <input aria-label="新片段名称" value={newFragment} disabled={locked} onChange={event => setNewFragment(event.target.value)} /></label>
          <button type="button" className="secondary" onClick={addFragment}
            disabled={locked || !newFragment.trim() || Boolean(draft.fragments[newFragment.trim()])}>新建片段</button>
          <button type="button" className="secondary wiring-danger" onClick={removeFragment}
            disabled={locked || !fragmentId || fragmentUsedBy.length > 0}
            title={fragmentUsedBy.length ? `被 ${fragmentUsedBy.join("、")} 使用，先在这些目标里取消勾选` : undefined}>删除片段</button>
        </>}
        {!experimentId && view === "target" && <label><span>目标实验</span>
          <select aria-label="目标实验" value={targetId} onChange={event => setTargetId(event.target.value)}>
            {targetOptions.length === 0 && <option value="">没有可选目标</option>}
            {targetOptions.map(([id, title]) => <option key={id} value={id}>{title}</option>)}
          </select></label>}
        {experimentId && <span className="wiring-view-note">目标：{targetKey ? targetName(targetKey) : "未声明"}</span>}
      </div>
      <div className="wiring-target-actions">
        <button type="button" className="secondary" onClick={reload} disabled={loading || saving}>重新载入</button>
        <button type="button" className="secondary" onClick={discard} disabled={locked || !dirty}>放弃未保存修改</button>
        <button type="button" onClick={() => void save()} disabled={locked || !dirty}
          aria-label={saving ? "正在保存接线清单…" : "保存接线清单"}>{saving ? "保存中…" : "保存接线清单"}</button>
      </div>
    </div>

    {loading && <p className="alert" role="status">正在读取接线清单…</p>}
    {loadError && <div className="alert error" role="alert">接线清单读取失败：{loadError}</div>}
    {saveError && <div className="alert error" role="alert">{saveError}</div>}
    {notice && <p className="alert" role="status">{notice}</p>}
    {profilesError && <div className="alert error" role="alert">端口档案不可用，未核对仪器端口：{profilesError}</div>}
    {experimentsError && <div className="alert error" role="alert">实验列表不可用：{experimentsError}</div>}
    {experimentId && experimentDiff.state === "error" && <div className="alert error" role="alert">实验接线差异读取失败：{experimentDiff.message}</div>}
    {targetMissingReason && <p className="alert" role="status">{targetMissingReason}</p>}
    {issues.length > 0 && <section className="wiring-panel wiring-issues" aria-label="服务端提示">
      <h3>服务端提示 <small>{issues.length}</small></h3>
      <ul>{issues.map((issue, index) => <li key={`${index}-${issue}`}>{issue}</li>)}</ul>
    </section>}

    {view === "fragment" && fragmentId && <p className="wiring-help">
      使用者：{fragmentUsedBy.length ? fragmentUsedBy.map(targetName).join("、") : "暂无目标使用"}。</p>}
    {view === "fragment" && !fragmentId
      ? <p className="alert" role="status">清单里还没有片段；输入名称后新建。</p>
      : targetKey === null && view === "target"
      ? <p className="alert" role="status">该实验没有声明目标接线，无法显示目标接线图。</p>
      : <div className="wiring-workspace">
        <div className="wiring-canvas-column">
          <div className="wiring-canvas-toolbar">
            <label className="wiring-check"><input type="checkbox" checked={showAllPorts} onChange={event => setShowAllPorts(event.target.checked)} />显示全部端口</label>
            <label className="wiring-check"><input type="checkbox" checked={fitWidth} onChange={event => setFitWidth(event.target.checked)} />适应宽度</label>
            <label className="wiring-check"><input type="checkbox" checked={showDetails} onChange={event => setShowDetails(event.target.checked)} />显示详情</label>
            <label><span>加入器件</span>
              <select aria-label="加入器件" value={deviceToAdd} disabled={locked || addableDevices.length === 0}
                onChange={event => setDeviceToAdd(event.target.value)}>
                <option value="">选择器件</option>
                {addableDevices.map(name => <option key={name} value={name}>{name}</option>)}
              </select></label>
            <button type="button" className="secondary" disabled={locked || !deviceToAdd}
              onClick={() => { setAddedDevices(current => [...current, deviceToAdd]); setDeviceToAdd(""); }}>加入画布</button>
            {addedDevices.length > 0 && <div className="wiring-added-devices" aria-label="已加入的器件">
              {addedDevices.map(name => <button key={name} type="button" className="secondary" aria-label={`移出画布：${name}`}
                onClick={() => setAddedDevices(current => current.filter(item => item !== name))}>{name} ×</button>)}
            </div>}
          </div>
          {view === "target" && targetEntry === null && <p className="alert" role="status">这份目标接线尚未建立；加入器件并建立连线后保存即写入清单。</p>}
          {view === "target" && targetKey !== null && <WiringFragmentsPanel fragments={draft.fragments}
            target={targetEntry ?? emptyTarget()} disabled={locked} showGlobalLink={Boolean(experimentId)} onToggle={toggleUse} />}
          <WiringCanvas layout={layout} selectedLink={selectedLink} pending={pending} focusDevice={focusDevice} focusEndpoint={focusEndpoint}
            fitWidth={fitWidth} disabled={locked}
            onPortClick={handlePortClick} onFocusDevice={setFocusDevice} onFocusEndpoint={setFocusEndpoint}
            onLinkClick={index => { setPending(null); setPairError(""); setSelectedLink(index); }} />
          {showDetails && <section className="wiring-panel wiring-chain" aria-label="链路文本">
            <h3>链路文本</h3>
            <pre>{describeChain(plan, chainTitle)}</pre>
          </section>}
        </div>

        <aside className="wiring-side">
          {showDetails && <>
          <fieldset className="wiring-panel wiring-pair" disabled={locked} aria-label="新建连线">
            <h3>新建连线</h3>
            <p className="wiring-help">点击画布上一个端口，再点击另一个端口建立连线；再次点击同一端口取消。</p>
            <label><span>新连线标签</span><input value={pairLabel} onChange={event => setPairLabel(event.target.value)} /></label>
            {pending && <p className="wiring-connect-status">已选端口：{pending.device} / {pending.port}</p>}
            {pairError && <p className="alert error" role="alert">{pairError}</p>}
          </fieldset>

          <fieldset className="wiring-panel wiring-edge-editor" disabled={locked} aria-label="连线列表与编辑">
            <h3>连线 <small>{plan.links.length}</small></h3>
            <div className="wiring-edge-list">
              {plan.links.map((link, index) => <button key={`${linkKey(link)}#${index}`} type="button"
                className={index === selectedLink ? "active" : "secondary"} aria-pressed={index === selectedLink}
                aria-label={`选择连线记录：${linkText(link)}`}
                onClick={() => { setPending(null); setPairError(""); setSelectedLink(index); }}>
                {linkOrigin(index) !== null && <small className="wiring-origin">片段 {linkOrigin(index)}</small>}
                <span>{linkText(link)}</span>
              </button>)}
            </div>
            {!plan.links.length && <p className="wiring-help">暂无连线。</p>}
            {activeLink && activeOrigin !== null && <p className="wiring-help">这条连线来自片段「{activeOrigin}」，在目标视图里只读。</p>}
            {activeLink && activeOrigin === null && <div className="wiring-fields">
              <label><span>连线标签</span><input value={activeLink.label} onChange={event => updateLink({ label: event.target.value })} /></label>
              <label><span>类型</span>
                <select value={activeLink.kind} onChange={event => changeKind(event.target.value as LinkKind)}>
                  <option value="cable">线缆</option>
                  <option value="internal" disabled={activeLink.a.device !== activeLink.b.device}>内部信号</option>
                </select></label>
              <label><span>线缆</span><input value={activeLink.cable ?? ""} disabled={activeLink.kind === "internal"}
                onChange={event => updateLink({ cable: optionalText(event.target.value) })} /></label>
              <label><span>备注</span><input value={activeLink.note ?? ""}
                onChange={event => updateLink({ note: optionalText(event.target.value) })} /></label>
              <button type="button" className="secondary wiring-danger" onClick={removeLink}>删除所选连线</button>
            </div>}
          </fieldset>

          {fragmentSettings.length > 0 && <section className="wiring-panel" aria-label="来自片段的设置">
            <h3>来自片段的设置 <small>{fragmentSettings.length}</small></h3>
            <ul className="wiring-readonly-list">{fragmentSettings.map(({ setting, origin }, index) =>
              <li key={`${origin}-${index}`}><small className="wiring-origin">片段 {origin}</small>{settingText(setting)}</li>)}</ul>
          </section>}
          <WiringSettingsPanel settings={editableSettings} catalog={catalog} disabled={locked}
            onChange={updateSetting} onAdd={addSetting} onRemove={removeSetting} />
          </>}

          <section className="wiring-panel wiring-compare" aria-label="当前接线与目标接线的差异">
            <h3>当前接线与目标接线的差异</h3>
            {targetKey === null && <p className="wiring-help">没有目标接线，无法比较。</p>}
            {targetKey !== null && targetPlan === null && <p className="wiring-help">该目标尚未建立，无法比较。</p>}
            {showDiff && diffLoading && <p className="wiring-help" role="status">正在比较…</p>}
            {showDiff && diffError && <p className="alert error" role="alert">差异计算失败：{diffError}</p>}
            {showDiff && draftDiff && <>
              <WiringDiffPanel comparison={draftDiff} ticked={tickedSet} onToggle={toggleTicked}
                source={serverDiff && !dirty ? "实验目标与当前接线的差异（服务端）" : "当前接线与目标接线的草稿差异"} />
              {visibleItems.length > 0 && <div className="wiring-checklist-apply">
                <button type="button" onClick={() => void applyTicked()} disabled={locked || dirty || tickedItems.length === 0}>
                  把已勾选的 {tickedItems.length} 项写入当前接线
                </button>
                {dirty && <p className="wiring-help">有未保存的修改，先保存或放弃后再写入当前接线。</p>}
              </div>}
            </>}
          </section>
        </aside>
      </div>}
  </div>;
}
