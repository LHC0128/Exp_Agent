import { lazy, Suspense, useState, type KeyboardEvent, type ReactNode } from "react";

const ExperimentWiringChecklist = lazy(() => import("./wiring/ExperimentWiringChecklist")
  .then(module => ({ default: module.ExperimentWiringChecklist })));

export type ExperimentView = "run" | "history" | "wiring";
const labels: Record<ExperimentView, string> = { run: "运行", history: "历史", wiring: "接线清单" };

/** 首次访问才挂载，之后只隐藏；切换实验视图不丢草稿或中断任务监听。 */
export function ExperimentViewPanel({ active, id, labelledBy, children }: {
  active: boolean; id: string; labelledBy: string; children: ReactNode;
}) {
  const [visited, setVisited] = useState(active);
  if (active && !visited) setVisited(true);
  return <section role="tabpanel" id={id} aria-labelledby={labelledBy} hidden={!active}>
    {(active || visited) && children}
  </section>;
}

/** 各实验共享视图导航；实验定义声明了目标接线（`wiring_target`）时附「接线清单」。 */
export function ExperimentViewTabs({ experimentId, wiringTarget, value, onChange, idPrefix = experimentId, label = "实验视图", pages = ["run", "history"] }: {
  experimentId: string; wiringTarget?: string | null; value: ExperimentView; onChange: (view: ExperimentView) => void;
  idPrefix?: string; label?: string; pages?: readonly ExperimentView[];
}) {
  const views: readonly ExperimentView[] = wiringTarget ? [...pages, "wiring"] : pages;
  function navigate(event: KeyboardEvent<HTMLDivElement>) {
    const origin = event.target instanceof Element ? event.target.closest<HTMLButtonElement>('[role="tab"]') : null;
    const index = origin ? Array.from(event.currentTarget.querySelectorAll('[role="tab"]')).indexOf(origin) : views.indexOf(value);
    let next: ExperimentView | undefined;
    if (event.key === "ArrowRight") next = views[(index + 1) % views.length];
    if (event.key === "ArrowLeft") next = views[(index - 1 + views.length) % views.length];
    if (event.key === "Home") next = views[0];
    if (event.key === "End") next = views.at(-1);
    if (!next) return;
    event.preventDefault(); onChange(next);
    const buttons = event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]');
    buttons?.[views.indexOf(next)]?.focus();
  }
  return <>
    <div className="tab-strip" role="tablist" aria-label={label} onKeyDown={navigate}>
      {views.map(view => <button key={view} id={`${idPrefix}-tab-${view}`} role="tab" type="button"
        aria-selected={value === view} aria-controls={`${idPrefix}-panel-${view}`} tabIndex={value === view ? 0 : -1}
        onClick={() => onChange(view)}>{labels[view]}</button>)}
    </div>
    {wiringTarget && <ExperimentViewPanel active={value === "wiring"} id={`${idPrefix}-panel-wiring`} labelledBy={`${idPrefix}-tab-wiring`}>
      <Suspense fallback={<p className="alert" role="status">正在载入接线清单…</p>}>
        <ExperimentWiringChecklist key={experimentId} experimentId={experimentId} />
      </Suspense>
    </ExperimentViewPanel>}
  </>;
}
