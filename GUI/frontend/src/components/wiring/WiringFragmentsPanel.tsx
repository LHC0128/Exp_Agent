import { Link as RouterLink } from "react-router-dom";

import type { Plan, TargetPlan } from "./wiringTypes";

/** 目标使用哪些片段；来自片段的连线与设置在目标视图里只读，修改去片段视图。 */
export function WiringFragmentsPanel({ fragments, target, disabled, showGlobalLink, onToggle }: {
  fragments: Record<string, Plan>;
  target: TargetPlan;
  disabled: boolean;
  showGlobalLink: boolean;
  onToggle: (name: string, on: boolean) => void;
}) {
  const names = Object.keys(fragments);
  const missing = target.use.filter(name => !fragments[name]);
  return <fieldset className="wiring-panel wiring-fragments" disabled={disabled} aria-label="使用的片段">
    <h3>使用的片段 <small>{target.use.length}</small></h3>
    {names.length === 0 && <p className="wiring-help">清单里还没有片段。</p>}
    <div className="wiring-fragment-options">
      {names.map(name => <label key={name} className="wiring-check">
        <input type="checkbox" checked={target.use.includes(name)} onChange={event => onToggle(name, event.target.checked)} />
        {name}<small>{fragments[name].links.length} 条连线</small>
      </label>)}
    </div>
    {missing.length > 0 && <p className="alert error" role="alert">使用的片段不存在：{missing.join("、")}</p>}
    <p className="wiring-help">来自片段的连线与设置在这里只读；新建的连线记在本实验独有部分。
      {showGlobalLink && <> 修改片段请到<RouterLink to="/instruments/wiring">全局接线清单</RouterLink>的「片段」视图。</>}
    </p>
  </fieldset>;
}
