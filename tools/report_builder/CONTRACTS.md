# HTML 工作总结构建器接口契约（v1）

本文件为 `feat/html-report-system` 分支的**冻结接口契约**。所有并行开发任务（T1–T4）与总指挥集成任务（C1–C4）必须严格遵守本契约中的数据结构、DOM 协议、公开函数签名与文件独占边界。

---

## 0. Worktree 与 Python 环境规范

- 任何子任务禁止直接修改主仓库 `D:/Code/exp_agent`（该目录有在研实验分支 `exp/20261209-y1500-validation` 的未提交改动与实验代理）。
- 每个并行任务从 `feat/html-report-system` 开出独立 Git worktree，并通过 NTFS 目录联接共享 `agent_exp_env`：
  ```powershell
  git worktree add -b feat/html-tX D:\Code\exp_agent_wt_tX feat/html-report-system
  cmd /c mklink /J D:\Code\exp_agent_wt_tX\agent_exp_env D:\Code\exp_agent\agent_exp_env
  ```
- **运行 Python / Pytest 时必须切换到本 worktree 根目录**并显式设置 `PYTHONPATH`（`agent_exp_env` 的可编辑查找器优先当前工作目录；从主仓库目录运行会误导入主仓库源码）：
  ```powershell
  Set-Location D:\Code\exp_agent_wt_tX
  $env:PYTHONPATH = "D:\Code\exp_agent_wt_tX"
  .\agent_exp_env\Scripts\python.exe -c "import lab_workflows, tools; print(lab_workflows.__file__); print(tools.__file__)"
  ```
- 清理 worktree 前，必须先拆除联接点并确认主环境完好，禁止对含联接点的目录直接递归删除：
  ```powershell
  cmd /c rmdir D:\Code\exp_agent_wt_tX\agent_exp_env
  git worktree remove D:\Code\exp_agent_wt_tX
  ```

---

## 1. 契约一：Sidecar 交互图 JSON Schema v1

### 1.1 文件命名与自动发现

- 支持的交互图扩展名：`*.plotly.json`（首选）与 `*.echarts.json`（预留扩展）。
- **Sidecar 自动升级规则**：当 Markdown 引用图片 `<dir>/<stem>.png`（或 `.jpg`/`.svg`）时，构建器按顺序探测同目录下是否存在：
  1. `<dir>/<stem>.plotly.json`
  2. `<dir>/<stem>.echarts.json`
  若存在，HTML 构建产物将该图升级为可交互图表，同时保留原静态图路径作为备用切换视图（`data-has-static="true"`）；若不存在，原样渲染静态 `<img>`。
- Markdown 亦可直接写 `![标题](D:/Code/.../fig.plotly.json)`（此时 `data-has-static="false"`）。

### 1.2 标准 JSON 封装结构

```json
{
  "schema_version": 1,
  "engine": "plotly",
  "title": "Optimal Y bias vs RF amplitude",
  "subtitle": "2026-12-08/09 merged validation",
  "source_script": "scripts/rf_phase_sensitivity/20261208_y_bias_k0/plot_y_optimum.py",
  "data_sources": [
    "scripts/rf_phase_sensitivity/20261208_y_bias_k0/figures/current_runs.csv"
  ],
  "plotly": {
    "data": [],
    "layout": {},
    "config": {
      "responsive": true,
      "displaylogo": false
    }
  }
}
```

- 当 `engine == "echarts"` 时，载荷键为 `"echarts": {"option": {...}}`。
- **兼容兜底**：前端与校验器同时容忍无外层封装的原始 Plotly dict（顶层直接含 `data` 列表与 `layout` 字典），但所有新产出的 Sidecar 文件必须使用上述 `schema_version: 1` 标准封装。
- **体积红线**：单个交互 JSON 建议 `<= 300 KB`；超过 `1_000_000` 字节触发 warning；研究目录非代码文件总体积必须遵守 `scripts/README.md` 的 `3 MB` 约束（高频频谱与时域长波形导出前必须降采样）。

---

## 2. 契约二：HTML 图表挂载 DOM 协议

所有可交互图表（无论阅读版 `report.html` 还是演示版 `slides.html`）默认采用**纯净数据展示**（无卡片顶部按钮栏，仅保留容器、静态兜底与 JSON 载荷；Plotly 原生轻量工具栏仅在鼠标悬停图表时按需出现）：

```html
<figure class="chart-card"
        data-chart-id="chart-001"
        data-chart-engine="plotly"
        data-has-static="true">
  <div class="chart-stage" id="chart-001"></div>
  <div class="chart-static-view" hidden>
    <img src="..." alt="图标题">
  </div>
  <script type="application/json" class="chart-payload" data-for="chart-001">
    { ... 契约一 JSON ... }
  </script>
  <figcaption>图 1：一句话图注。</figcaption>
</figure>
```

- 当 `data-has-static="false"` 时，可省略 `.chart-static-view`；当 `data-has-static="true"` 且交互渲染失败时，前端自动回退显示 `.chart-static-view`。
- `chart_runtime.js` 仍可选兼容带 `.chart-toolbar` 的自定义页面/fixture，但标准构建产物默认不生成 `.chart-toolbar` 按钮栏。
- `chart_runtime.js` 必须暴露全局接口：
  ```js
  window.ReportCharts = {
    initAll(root = document),
    resizeIn(container),
  };
  ```
- 运行时必须使用 `ResizeObserver` 监听 `.chart-stage` 尺寸变化并调用 `Plotly.Plots.resize(stage)`（或对应 ECharts 实例 `resize()`）。
- **严禁使用外层 CSS `transform: scale()` 缩放图表容器**，以免破坏 Plotly/ECharts 鼠标悬停与框选坐标映射。

---

## 3. 契约三：模块公开接口签名

### 3.1 T1：`lab_workflows/plotting/interactive.py`

- **复用现有规范**：配色常量直接导入 `lab_workflows.plotting.poster_style` 的 `COLOR_OPTIMAL`、`COLOR_TRAD`、`COLOR_GREEN`、`COLOR_ORANGE`、`COLOR_PURPLE`、`COLOR_CYAN`、`COLOR_GRAY`、`COLOR_BROWN`。
- **懒导入要求**：模块顶层不得硬导入 `plotly`，未安装 `plotly` 时允许正常 `import lab_workflows.plotting.interactive`；仅在调用依赖 Plotly 对象的构建/序列化函数时导入，缺失时抛出带安装提示的 `ImportError`。
- **公开符号**：
  - `SCHEMA_VERSION: int = 1`
  - `WONG_PALETTE: tuple[str, ...]`
  - `downsample_lttb(x, y, max_points: int = 2000) -> tuple[np.ndarray, np.ndarray]`
  - `downsample_log_spectrum(freq, psd, *, bins_per_decade: int = 200, keep_peaks: bool = True) -> tuple[np.ndarray, np.ndarray]`
  - `apply_scientific_layout(fig, *, title: str = "", xaxis_title: str = "", yaxis_title: str = "", height: int = 440)`
  - `save_interactive_plotly(fig, target_path: str | Path, *, title: str = "", subtitle: str = "", source_script: str = "", data_sources: Sequence[str] = (), max_bytes_warn: int = 1_000_000) -> Path`
    - 传入 `.../fig.png`（或其他非 `.plotly.json` 图片路径）时，自动写入同目录 `.../fig.plotly.json`；传入 `.../fig.plotly.json` 时直接写入。
  - `build_xy_errorbar_figure(series: Sequence[dict[str, Any]], *, title: str = "", xaxis_title: str = "", yaxis_title: str = "", x_log: bool = False, y_log: bool = False) -> Any`
  - `build_psd_figure(spectra: Sequence[dict[str, Any]], *, title: str = "", xaxis_title: str = "Frequency (Hz)", yaxis_title: str = "Phase noise (urad/sqrtHz)", bins_per_decade: int = 200) -> Any`
  - `build_phasor_figure(traces: Sequence[dict[str, Any]], *, title: str = "", equal_aspect: bool = True) -> Any`

### 3.2 T2：`tools/report_builder/assets.py` 与 `tools/report_builder/vendor/katex/`

- **离线 KaTeX 资产目录**：`tools/report_builder/vendor/katex/` 至少包含 `katex.min.js`、`katex.min.css`、`LICENSE` 及 `fonts/*.woff2`（精简离线子集，严禁依赖外部 CDN，不得改动 `GUI/frontend/`）。
- **公开符号**：
  - `get_plotly_js() -> str`（调用 `plotly.offline.get_plotlyjs()` 获取本地 JS 字符串）
  - `get_katex_assets(*, bundle: bool = False) -> dict[str, str]`
    - 返回 `{"js": str, "css": str, "fonts_dir": str}`；当 `bundle=True` 时，把 CSS 中的 `url(fonts/xxx.woff2)` 替换为内联 `data:font/woff2;base64,...`，确保单文件 HTML 无外部网络或文件请求。
  - `inline_image_data_uri(image_path: Path) -> str`
  - `resolve_asset_href(path: Path, *, mode: Literal["serve", "bundle"], mount_prefix: str = "/_local") -> str`
    - `bundle` 模式对图片返回 `data:...;base64,...`；`serve` 模式对本地绝对路径映射为安全路由或相对路径。

### 3.3 T3：`tools/report_builder/static/` 主题与前端运行时

- 文件：`theme_ustc.css`、`report.css`、`chart_runtime.js`、`tools/report_builder/fixture_report_demo.html`。
- 配色变量沿用 `工作总结/2026-12-02/工作总结_20261202.tex`：
  - 主题蓝 `--accent-primary: #004C97`
  - 重点暗红 `--accent-focus: #B5382A`
  - 正文深炭黑 `--ink-dark: #1E242B`
- 校徽/Logo 仅在 CSS/HTML 中预留可选插槽，不把本地私有 PDF/校徽原图复制进 Git 仓库。
- `chart_runtime.js` 严格实现契约二全部工具栏动作（`reset`、`toggle-static`、`fullscreen`、`download-svg`）及 `window.ReportCharts` 接口。

### 3.4 T4：`tools/report_builder/checker.py`

- **公开符号**：
  - `@dataclass(frozen=True) class CheckIssue`: `level: Literal["error", "warning"]`, `code: str`, `message: str`, `path: str | None = None`, `line: int | None = None`
  - `@dataclass class CheckReport`: `ok: bool`, `issues: list[CheckIssue]`, `stats: dict[str, int]`
  - `check_markdown_sources(md_path: Path) -> CheckReport`：校验 `[[#标题|短名]]` 内部锚点是否存在、本地图片/数据链接路径是否存在、同名 Sidecar JSON 是否符合契约一 Schema v1 且未超过体积阈值（`1 MB` warning）。
  - `check_bundled_html(html_path: Path) -> CheckReport`：校验单文件离线 HTML 不包含 `http://`/`https://` 外部 `<script>`/`<link>` 资产引用、所有 `<script type="application/json" class="chart-payload">` 可被合法解析、不存在未渲染的 Jinja 占位符（`{{` / `{%`）。

---

## 4. 文件独占归属矩阵（并行写零冲突）

| 任务 ID | 负责人 | 独占可写文件范围 | 严禁修改 |
| :--- | :--- | :--- | :--- |
| **T1** | 并行 Agent | `lab_workflows/plotting/interactive.py`<br>`lab_workflows/plotting/test_interactive.py` | `poster_style.py`、`__init__.py`、`CONTRACTS.md`、`tools/` |
| **T2** | 并行 Agent | `tools/report_builder/assets.py`<br>`tools/report_builder/vendor/katex/**`<br>`tools/report_builder/test_assets.py` | `GUI/frontend/**`、`CONTRACTS.md`、`lab_workflows/` |
| **T3** | 并行 Agent | `tools/report_builder/static/theme_ustc.css`<br>`tools/report_builder/static/report.css`<br>`tools/report_builder/static/chart_runtime.js`<br>`tools/report_builder/fixture_report_demo.html` | `CONTRACTS.md`、`assets.py`、`lab_workflows/` |
| **T4** | 并行 Agent | `tools/report_builder/checker.py`<br>`tools/report_builder/test_checker.py` | `CONTRACTS.md`、`tools/check.py`、`lab_workflows/` |
| **C1–C4** | 总指挥 / 子代理 | `obsidian_md.py`、`slides.*`、`builder.py`、`server.py`、`cli.py`、`templates/*`、试点对接 | 在研分支 `exp/20261209-y1500-validation` |

---

## 5. 现行运行契约（P0/P1）

### 5.1 来源清单

每份构建产物在 `<head>` 内嵌 `<meta name="dsh-report-manifest" content="base64(JSON)">`。清单包含：

- `schema_version: 1`、`mode`、`source`、`source_sha256`、`built_at`；
- `dependencies`：Markdown、本地图片、Sidecar、Sidecar 来源脚本与数据、证据模型及其证据文件；
- 每个依赖记录 `path`、`sha256`、`size`。

`check_bundled_html(..., require_manifest=True)` 必须重新计算依赖哈希；源文件缺失或变化分别返回 `manifest_*_missing` / `manifest_*_stale`。

### 5.2 构建即质检

`builder.build_and_check()` 是 CLI 与预览导出的统一入口：

1. `check_markdown_sources()` 检查锚点、资源、Sidecar 与证据模型；
2. 构建到同目录临时 HTML；
3. `check_bundled_html(..., require_manifest=True)` 检查产物；
4. 仅在全部通过后 `os.replace()` 替换目标文件。

失败时抛出 `BuildQualityError`，CLI 返回 1，旧产物保持不变。

### 5.3 Claim–Evidence 模型

Markdown Frontmatter 用 `evidence_model: <path>` 声明模型。JSON 模型包含：

- `evidence[]`：`id`、`path`、`sha256`、`description`；
- `claims[]`：`id`、`statement`、`evidence[]`、`metrics[]`；
- `metrics[]`：`id`、`value`、`display`、`unit`、`evidence`、`selector`。

正文与演示稿用 `<!-- claim:ID -->` 标记结论覆盖。主文必须包含每个 Metric 的 `display`；证据文件缺失或哈希变化直接失败。

### 5.4 Sidecar 来源哈希

`save_interactive_plotly()` 在来源文件存在时自动写 `source_sha256`。校验器同时检查 `source_script` / `data_sources` 的存在性与哈希；不接受只有来源声明、没有真实来源文件的 Sidecar。

---

## 6. P2：ChartSpec 深模块与 lite 离线 profile

### 6.1 ChartSpec

`lab_workflows.plotting.write_chart(ChartSpec) -> ChartArtifacts` 是静态图与 Sidecar 的统一入口：

- `ChartSpec`：`output`、`panels`、`rows`、`cols`、`title`、`height`、`source_script`、`data_sources`；
- `PanelSpec`：标题、轴标题、对数轴、`series[]`、`markers[]`；
- `ChartSeries`：`x/y`、名称、颜色、模式、线型、误差棒、`customdata`、`hovertemplate`；
- `MarkerSpec`：`vline` / `vspan`；
- `ChartArtifacts`：`static_path`、`sidecar_path`、`points`。

实现负责数据长度与有限值校验、对数轴正数检查、Matplotlib 与 Plotly 同源构建、来源哈希和临时文件原子替换。旧低阶绘图函数保留兼容。

### 6.2 lite profile

`--profile lite` 输出 `build/lite/report.html` / `build/lite/slides.html`，并共享 `assets/plotly.min.js`：

- HTML 内联样式、KaTeX、图片与图表 payload；
- Plotly 运行时只写一次，报告与演示共用；
- 来源清单包含共享运行时哈希；
- `check_bundled_html(..., check_local_assets=True)` 验证本地资产存在且未被修改；
- 外发必须复制整个 `lite/` 目录。
